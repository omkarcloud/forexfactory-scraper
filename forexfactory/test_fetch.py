"""Offline tests for forexfactory/fetch.py: what each request carries and
how the site's answers, captured in fixtures/, are read into the scraper
error taxonomy. No network: the thread's session is replaced by one that
answers a fixture.

    python -m pytest forexfactory/test_fetch.py -q
"""
import gzip
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from forexfactory import fetch  # noqa: E402
from scraper_errors import BadRequest, Blocked, NotFound, UpstreamError  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
SITE = "https://www.forexfactory.com"


def body(name):
    path = os.path.join(FIXTURES, name)
    if not os.path.exists(path):
        path += ".gz"
    with open(path, "rb") as f:
        data = f.read()
    return gzip.decompress(data) if path.endswith(".gz") else data


class Answer:
    def __init__(self, status, content, url=SITE + "/", headers=None):
        self.status_code = status
        self.content = content if isinstance(content, bytes) else content.encode("cp1252")
        self.url = url
        self.headers = headers or {}


class Jar:
    def __init__(self):
        self.cleared = 0

    def clear(self):
        self.cleared += 1


class Session:
    """Answers the queued answers in order (the last one again after that) and records each request."""

    def __init__(self, *answers):
        self.answers, self.calls, self.cookies = list(answers), [], Jar()

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def site(monkeypatch):
    """site(answer, ...) installs a session that gives those answers."""
    monkeypatch.setattr(config, "RETRY_BACKOFF", 0)
    monkeypatch.setattr(fetch, "_drop_session", lambda: None)

    def install(*answers):
        session = Session(*answers)
        monkeypatch.setattr(fetch, "_session", lambda: session)
        return session
    return install


def ok(name, url=SITE + "/"):
    return Answer(200, body(name), url)


CHALLENGE = Answer(403, "<html><head><title>Just a moment...</title></head><body>cf-chl</body></html>",
                   headers={"cf-mitigated": "challenge"})


# ---- what a request carries ------------------------------------------------------------

def test_every_request_sets_the_clock_and_sends_no_site_cookie(site):
    session = site(ok("calendar_three_days_utc.json"))
    fetch.fetch_calendar("2026-11-22", "2026-11-24", [9], [3, 2], [1, 2], zone="America/New_York")
    method, url, sent = session.calls[0]
    assert (method, url) == ("POST", SITE + "/calendar/apply-settings/1") and sent["params"] == {"navigation": 0}
    assert sent["headers"]["cookie"] == "fftimezone=America%2FNew_York"
    assert sent["headers"]["content-type"] == "application/json" and sent["headers"]["origin"] == SITE
    assert sent["headers"]["referer"] == SITE + "/calendar" and sent["headers"]["sec-fetch-site"] == "same-origin"
    assert "x-csrf-token" not in sent["headers"]
    assert json.loads(sent["data"]) == {"default_view": "this_week", "impacts": [3, 2], "event_types": [1, 2],
                                        "currencies": [9], "begin_date": "2026-11-22", "end_date": "2026-11-24"}
    assert session.cookies.cleared == 1                 # the filters would stick to the session's cookie


def test_pages_are_asked_as_a_navigation_in_utc(site):
    session = site(ok("forum_206_one_page.html"))
    page = fetch.fetch_forum("206", "lastpost", "desc", 3)
    assert "threadlist__row" in page
    _, url, sent = session.calls[0]
    assert url == SITE + "/forum/206" and sent["params"] == {"sort": "lastpost", "order": "desc", "page": 3}
    assert sent["headers"]["sec-fetch-mode"] == "navigate" and sent["headers"]["cookie"] == "fftimezone=Etc%2FUTC"
    fetch.fetch_forum("206", "lastpost", "desc", 1)
    assert "page" not in session.calls[1][2]["params"]


def test_pages_are_decoded_as_windows_1252(site):
    site(Answer(200, b"<html><head><title>x</title></head><body>Orb\xe1n \x93quoted\x94</body></html>"))
    assert "Orbán “quoted”" in fetch.fetch_forums()


def test_market_data_calls_go_to_their_own_host(site):
    session = site(ok("bars_eurusd_h1.json"))
    fetch.fetch_bars("EUR/USD", "H1", None, None, 5)
    _, url, sent = session.calls[0]
    assert url == "https://mds-api.forexfactory.com/bars"
    assert sent["params"] == {"instrument": "EUR/USD", "interval": "H1", "per_page": 5, "extra_fields": "", "to": 0}
    assert sent["headers"]["origin"] == SITE and sent["headers"]["sec-fetch-site"] == "same-site"
    fetch.fetch_bars("EUR/USD", "H1", 100, 200, 5)
    assert (session.calls[1][2]["params"]["from"], session.calls[1][2]["params"]["to"]) == (100, 200)


def test_flex_block_form_and_answer(site):
    session = site(ok("trades_positions.xml"))
    block = fetch.fetch_flex("Trades/Activity_tradesActivity", [("trades/tradetype", "all"), ("trades/instruments", ["EURUSD", "GBPUSD"])],
                             1, "/trades")
    assert block.lstrip().startswith("<div") and "trades_positions" in block and "CDATA" not in block
    method, url, sent = session.calls[0]
    assert (method, url, sent["params"]) == ("POST", SITE + "/flex.php", {"more": 1})
    assert sent["data"] == [
        ("do", "saveoptions"), ("setdefault", "no"), ("ignoreinput", "no"),
        ("flex[Trades/Activity_tradesActivity][idSuffix]", ""), ("flex[Trades/Activity_tradesActivity][_flexForm_]", "flexForm"),
        ("flex[Trades/Activity_tradesActivity][trades/tradetype]", "all"),
        ("flex[Trades/Activity_tradesActivity][trades/instruments][]", "EURUSD"),
        ("flex[Trades/Activity_tradesActivity][trades/instruments][]", "GBPUSD")]
    assert sent["headers"]["referer"] == SITE + "/trades"
    site(Answer(200, "<html><body>maintenance</body></html>"))
    with pytest.raises(UpstreamError):
        fetch.fetch_flex("Trades/Positions_tradesPositions", [], 1, "/trades")


# ---- not found, in the site's five ways ------------------------------------------------

def test_unknown_event_is_http_400_json(site):
    site(Answer(400, body("event_details_not_found.json")))
    with pytest.raises(NotFound):
        fetch.fetch_event_details(999999999)
    site(Answer(400, body("event_history_not_found.json")))
    with pytest.raises(NotFound):
        fetch.fetch_event_history(999999999, 5)
    site(Answer(400, body("explorer_overview_not_found.json")))
    with pytest.raises(NotFound):
        fetch.fetch_explorer_overview(999999999)
    site(Answer(404, body("news_comments_not_found.json")))
    with pytest.raises(NotFound):
        fetch.fetch_news_comments(999999999)


@pytest.mark.parametrize("status, fixture, call", [
    (400, "news_story_not_found.html", lambda: fetch.fetch_news_story(999999999)),
    (403, "forum_not_found.html", lambda: fetch.fetch_forum("999999", "lastpost", "desc", 1)),
    (403, "thread_not_found.html", lambda: fetch.fetch_thread("999999999", 1)),
    (403, "event_series_not_found.html", lambda: fetch.fetch_event_series("999999")),
    (404, "trader_not_found.html", lambda: fetch.fetch_member("zzqqxxnobody123")),
])
def test_unknown_page_is_the_sites_notice_page_whatever_its_status(site, status, fixture, call):
    session = site(Answer(status, body(fixture)))
    with pytest.raises(NotFound):
        call()
    assert len(session.calls) == 1                      # never retried


def test_unknown_event_page_is_this_week_without_a_redirect(site):
    site(ok("event_page_150011.html", SITE + "/calendar?day=nov22.2026&event=150011"))
    assert "calendarComponentStates" in fetch.fetch_event_page(150011)
    site(ok("event_page_150011.html", SITE + "/calendar?findevent=999999999"))
    with pytest.raises(NotFound):
        fetch.fetch_event_page(999999999)


def test_unknown_country_or_broker_is_a_redirect_to_the_visitors_country(site):
    site(ok("brokers_united_states.html", SITE + "/brokers/united-states"))
    assert "<broker-guide" in fetch.fetch_brokers("united-states")
    site(ok("brokers_united_states.html", SITE + "/brokers/united-states"))
    with pytest.raises(NotFound):
        fetch.fetch_brokers("atlantis")
    site(ok("broker_gain_capital_group_llc.html", SITE + "/brokers/profile/gain-capital-group-llc"))
    assert "data-profile-listing" in fetch.fetch_broker("gain-capital-group-llc")
    site(ok("brokers_united_states.html", SITE + "/brokers/united-states"))
    with pytest.raises(NotFound):
        fetch.fetch_broker("nothing-here")


def test_market_data_errors(site):
    site(Answer(404, body("quotes_not_found.json")))
    with pytest.raises(NotFound):
        fetch.fetch_quotes(["ZZZ/QQQ"])
    site(Answer(400, body("bars_unknown_instrument.json")))
    with pytest.raises(BadRequest) as e:
        fetch.fetch_bars("ZZZ/QQQ", "H1", None, None, 5)
    assert "Invalid instrument" in str(e.value)
    site(Answer(422, '{"data":{"error":"The instruments may not have more than 32 items.","code":422}}'))
    with pytest.raises(BadRequest) as e:
        fetch.fetch_quotes(["EUR/USD"] * 33)
    assert "32 items" in str(e.value)


# ---- blocks and failures ---------------------------------------------------------------

def test_a_403_that_is_not_the_notice_page_is_a_block(site):
    session = site(CHALLENGE)
    with pytest.raises(Blocked):
        fetch.fetch_forums()
    assert len(session.calls) == config.MAX_RETRIES      # retried on a fresh session each time
    site(Answer(403, "<html><head><title>Access denied</title></head><body>forbidden</body></html>"))
    with pytest.raises(Blocked):
        fetch.fetch_news_story(1438260)
    site(Answer(429, "slow down"))
    with pytest.raises(Blocked):
        fetch.fetch_event_details(150011)


def test_a_block_then_an_answer_is_served(site):
    session = site(CHALLENGE, ok("event_details_150011.json"))
    assert fetch.fetch_event_details(150011)["event_id"] == 150011
    assert len(session.calls) == 2


def test_upstream_failures(site):
    site(Answer(502, "bad gateway"))
    with pytest.raises(UpstreamError) as e:
        fetch.fetch_event_search("cpi")
    assert not isinstance(e.value, Blocked)
    site(RuntimeError("connection reset"))
    with pytest.raises(UpstreamError):
        fetch.fetch_instrument_list()
    site(Answer(200, "<html>not json</html>"))
    with pytest.raises(UpstreamError):
        fetch.fetch_event_details(150011)
    site(Answer(200, '{"data": {}}'))
    with pytest.raises(UpstreamError):
        fetch.fetch_event_details(150011)                 # JSON, but not the details
    site(Answer(200, '{"days": null}'))
    with pytest.raises(UpstreamError):
        fetch.fetch_calendar("2026-11-22", "2026-11-22", [9], [3], [1])


# ---- search ----------------------------------------------------------------------------

def test_search_returns_the_id_the_site_redirected_to(site):
    session = site(ok("search_news_payrolls.html", SITE + "/search?searchid=89903340"))
    page, search_id = fetch.fetch_search("News", "nonfarm payrolls", [("advanced", 1), ("search[News][SearchIn]", "both")])
    assert search_id == "89903340" and "searchresults__container" in page
    assert session.calls[0][2]["params"] == [("do", "process"), ("provider", "News"), ("searchquery", "nonfarm payrolls"),
                                             ("advanced", 1), ("search[News][SearchIn]", "both")]
    session = site(ok("search_news_payrolls.html", SITE + "/search?searchid=89903340&page=2"))
    assert fetch.fetch_search_results("89903340", 2)[1] == "89903340"
    assert session.calls[0][2]["params"] == {"searchid": "89903340", "page": 2}


def test_search_with_no_result_has_no_id_and_a_flooded_search_is_a_block(site):
    site(ok("search_no_result.html", SITE + "/search?do=process&provider=News&searchquery=zzqqxxyy"))
    assert fetch.fetch_search("News", "zzqqxxyy", [])[1] is None
    session = site(Answer(200, "<html><head><title>Search | Forex Factory</title></head><body>Search flooded. "
                               "Please try your search again in a few moments.</body></html>", SITE + "/search"))
    with pytest.raises(Blocked):
        fetch.fetch_search("News", "gold", [])
    assert len(session.calls) == config.MAX_RETRIES
