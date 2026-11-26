"""Offline tests for forexfactory/api.py: which upstream each endpoint
asks, how a page is cut out of what the site serves, and what happens
past the end of a list. The fetch functions are replaced by ones that
answer the fixtures and the cache by a pass-through.

    python -m pytest forexfactory/test_api.py -q
"""
import gzip
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from forexfactory import api, schemas  # noqa: E402
from forexfactory.fetch import ForexFactoryBadRequest, ForexFactoryNotFound, ForexFactoryUpstreamError  # noqa: E402
from schema_fields import load_query  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def raw(name):
    path = os.path.join(FIXTURES, name)
    if not os.path.exists(path):
        path += ".gz"
    with open(path, "rb") as f:
        body = f.read()
    return (gzip.decompress(body) if path.endswith(".gz") else body).decode("cp1252", "replace")


def load(name):
    return json.loads(raw(name))


def block(name):
    return re.search(r"<flex><!\[CDATA\[(.*)\]\]></flex>", raw(name), re.S).group(1)


def query(schema, **params):
    data, error = load_query(schema, {k: str(v) for k, v in params.items()})
    assert error is None, error
    return data


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    """Every cached piece is computed on each call."""
    monkeypatch.setattr(api, "cached_call", lambda namespace, data, fn, ttl, **kw: fn(**data))


@pytest.fixture
def calls(monkeypatch):
    """calls.answer(name, value) replaces api.<name>: it records its
    arguments and answers `value` (called when callable, raised when an
    exception)."""
    class Calls(dict):
        def answer(self, name, value):
            self[name] = []

            def fake(*args, **kwargs):
                self[name].append(args if not kwargs else (args, kwargs))
                if isinstance(value, Exception):
                    raise value
                return value(*args, **kwargs) if callable(value) else value
            monkeypatch.setattr(api, name, fake)
    return Calls()


# ---- events ----------------------------------------------------------------------------

def test_events_list_names_every_filter_to_the_site(calls):
    calls.answer("fetch_calendar", load("calendar_three_days_utc.json"))
    answer = api.events_list(**query(schemas.EventsListSchema, date_from="2026-11-22", date_to="2026-11-24"))
    args, kwargs = calls["fetch_calendar"][0]
    assert args == ("2026-11-22", "2026-11-24", [1, 2, 3, 4, 5, 6, 7, 8, 9], [3, 2, 1, 0], [1, 2, 3, 4, 5, 7, 8, 9, 10, 11])
    assert kwargs == {"zone": "Etc/UTC"}
    assert (answer["date_from"], answer["date_to"], answer["timezone"], answer["count"]) == ("2026-11-22", "2026-11-24", "UTC", 32)
    assert answer["currencies"] is None and answer["events"][0]["id"] == 150011
    api.events_list(**query(schemas.EventsListSchema, date_from="2026-11-23", currencies="usd,eur", impacts="high", event_types="speeches"))
    args, _ = calls["fetch_calendar"][1]
    assert args == ("2026-11-23", "2026-11-23", [9, 5], [3], [10])       # one date alone is that single day


def test_events_list_refuses_a_zone_the_site_did_not_use(calls):
    calls.answer("fetch_calendar", load("calendar_three_days_new_york.json"))
    answer = api.events_list(**query(schemas.EventsListSchema, timezone="America/New_York"))
    assert answer["timezone"] == "America/New_York" and answer["events"][0]["time"] == "16:45"
    with pytest.raises(ForexFactoryBadRequest):
        api.events_list(**query(schemas.EventsListSchema, timezone="Asia/Tokyo"))      # the days do not start at Tokyo's midnight


def test_calendar_cache_time_follows_the_range():
    assert api._calendar_ttl({}, {"date_to": "2020-01-10"}) == api.ttl.CALENDAR_PAST_CACHE
    assert api._calendar_ttl({}, {"date_to": "2099-01-10"}) == api.ttl.CALENDAR_LIVE_CACHE
    assert api._calendar_ttl({}, {"date_to": None}) == api.ttl.CALENDAR_LIVE_CACHE


def test_events_details_joins_the_row_and_the_notes(calls):
    calls.answer("fetch_event_details", load("event_details_150011.json")["data"])
    calls.answer("fetch_event_page", raw("event_page_150011.html"))
    answer = api.events_details(event="150011")
    assert calls["fetch_event_details"] == [(150011,)] and calls["fetch_event_page"] == [(150011,)]
    assert list(answer)[:2] == ["event", "source"] and answer["event"]["id"] == 150011 and answer["event"]["actual"] == "1.4%"
    assert answer["source"]["name"] == "Statistics New Zealand" and len(answer["recent_releases"]) == 5


def test_events_details_of_a_recurring_events_link_takes_its_latest_release(calls):
    calls.answer("fetch_event_series", raw("event_series_11.html"))
    calls.answer("fetch_event_details", load("event_details_150011.json")["data"])
    calls.answer("fetch_event_page", "<html></html>")            # the day's page without the row
    answer = api.events_details(event="series:11")
    assert calls["fetch_event_series"] == [("11",)] and calls["fetch_event_details"] == [(147025,)]
    assert answer["event"]["id"] == 147025 and answer["event"]["name"] is None
    assert answer["event"]["link"] == "https://www.forexfactory.com/calendar?findevent=147025#detail=147025"


def test_events_history_and_search(calls):
    calls.answer("fetch_event_history", load("event_history_147025_limit_5.json"))
    answer = api.events_history(event="147025", limit=5)
    assert calls["fetch_event_history"] == [(147025, 5)]
    assert (answer["event_id"], answer["count"], answer["has_more"], answer["interval"]) == (147025, 5, True, "W1")
    assert answer["series"] == {"id": 11, "link": "https://www.forexfactory.com/calendar/11"}
    calls.answer("fetch_event_search", load("event_search_no_result.json"))
    assert api.events_search(query="zzqqxx") == {"query": "zzqqxx", "count": 0, "results": []}


# ---- news ------------------------------------------------------------------------------

def stories(count, more=True):
    return {"items": [{"id": n, "title": f"story {n}", "url": f"/news/{n}-x", "dateline": 1795685000 - n} for n in range(count)],
            "more": more}


@pytest.mark.parametrize("page, more, held, first, rows, has_next", [
    (1, 0, 30, 0, 30, True), (2, 1, 90, 30, 30, True), (3, 1, 90, 60, 30, True), (4, 2, 270, 90, 30, True),
    (9, 2, 270, 240, 30, True), (10, 3, 500, 270, 30, True), (16, 3, 500, 450, 30, True), (17, 3, 500, 480, 20, False),
])
def test_news_list_cuts_a_page_out_of_the_cumulative_block(calls, page, more, held, first, rows, has_next):
    calls.answer("fetch_news_block", lambda settings, more: stories(api.NEWS_BLOCK_SIZES[more]))
    answer = api.news_list(**query(schemas.NewsListSchema, page=page))
    settings, asked_more = calls["fetch_news_block"][0]
    assert asked_more == more and settings["category"] == 0 and settings["sort_by"] == "latest" and settings["display_items"] == 30
    assert [s["id"] for s in answer["stories"]] == list(range(first, first + rows))
    assert answer["pagination"] == {"page": page, "items_per_page": 30, "total_pages": None, "total_count": None, "has_next": has_next}


def test_news_list_ends_where_the_site_has_no_more(calls):
    calls.answer("fetch_news_block", stories(21, more=False))           # most viewed in 12 hours: 21 stories
    first = api.news_list(**query(schemas.NewsListSchema, sort="most_viewed"))
    assert len(first["stories"]) == 21 and first["pagination"]["has_next"] is False
    second = api.news_list(**query(schemas.NewsListSchema, sort="most_viewed", page=2))
    assert second["stories"] == [] and second["pagination"]["has_next"] is False


def test_news_list_filters(calls):
    calls.answer("fetch_instrument_list", load("instrument_list.json")["data"])
    calls.answer("fetch_news_block", stories(5, more=False))
    answer = api.news_list(**query(schemas.NewsListSchema, category="technical", sort="most_commented", period="7d", instrument="eurusd",
                                   event="150011"))
    settings, _ = calls["fetch_news_block"][0]
    assert (settings["category"], settings["sort_by"], settings["sort_period"]) == (89, "most_commented", "7d")
    assert (settings["instrument"], settings["calendar_event"], settings["ebase_event"]) == ("EUR/USD", 150011, 0)
    assert answer["instrument"] == "EUR/USD" and answer["category"] == "technical"
    api.news_list(**query(schemas.NewsListSchema, event="https://www.forexfactory.com/calendar/11-us-unemployment-claims"))
    settings, _ = calls["fetch_news_block"][1]
    assert (settings["calendar_event"], settings["ebase_event"], settings["sort_period"]) == (0, 11, "12h")
    with pytest.raises(ValueError) as e:
        api.news_list(**query(schemas.NewsListSchema, instrument="ZZZ/QQQ"))        # the site would list everything
    assert "ZZZQQQ" in str(e.value)


def test_news_details_and_comments(calls):
    calls.answer("fetch_news_story", raw("news_story_1438260.html"))
    assert api.news_details(story="1438260")["views_count"] == 3011
    calls.answer("fetch_news_comments", load("news_comments_none_1438116.json")["comments"])
    assert api.news_comments(story="1438116") == {
        "story_id": 1438116, "story_link": "https://www.forexfactory.com/news/1438116-nz-retail-trade-survey-september-2026-quarter",
        "count": 0, "comments": []}


# ---- search ----------------------------------------------------------------------------

def test_news_search_first_page_is_one_call(calls):
    calls.answer("fetch_search", (raw("search_news_payrolls.html"), "89903340"))
    calls.answer("fetch_search_results", ForexFactoryUpstreamError("not expected"))
    answer = api.news_search(**query(schemas.NewsSearchSchema, query="nonfarm payrolls"))
    provider, text, options = calls["fetch_search"][0]
    assert (provider, text) == ("News", "nonfarm payrolls")
    assert options == [("advanced", 1), ("search[News][Categories][8]", 1), ("search[News][Categories][107]", 1),
                       ("search[News][Categories][89]", 1), ("search[News][Categories][106]", 1),
                       ("search[News][Categories][108]", 1), ("search[News][Categories][174]", 1),
                       ("search[News][SearchIn]", "both"), ("search[News][SortBy]", "lastpostdate")]
    assert (answer["stories_count"], answer["comments_count"]) == (1313, 35) and len(answer["results"]) == 20
    assert answer["pagination"] == {"page": 1, "items_per_page": 20, "total_pages": 68, "total_count": 1348}


def test_search_later_page_reuses_the_search_id(calls):
    calls.answer("fetch_search", (raw("search_news_payrolls.html"), "89903340"))
    calls.answer("fetch_search_results", (raw("search_news_stories_only.html"), "89903340"))
    answer = api.news_search(**query(schemas.NewsSearchSchema, query="nonfarm payrolls", categories="technical",
                                     search_in="stories", sort="relevance", page=7))
    assert calls["fetch_search_results"] == [("89903340", 7)]
    assert calls["fetch_search"][0][2] == [("advanced", 1), ("search[News][Categories][89]", 1),
                                           ("search[News][SearchIn]", "threads"), ("search[News][SortBy]", "relevancy")]
    assert answer["pagination"]["page"] == 7 and len(answer["results"]) == 20 and answer["categories"] == ["technical"]


def test_search_past_the_end_and_without_a_result_is_an_empty_page(calls):
    calls.answer("fetch_search", (raw("search_news_payrolls.html"), "89903340"))
    calls.answer("fetch_search_results", ForexFactoryUpstreamError("not expected"))
    past = api.news_search(**query(schemas.NewsSearchSchema, query="nonfarm payrolls", page=69))
    assert past["results"] == [] and past["pagination"]["total_pages"] == 68 and calls["fetch_search_results"] == []
    calls.answer("fetch_search", (raw("search_no_result.html"), None))
    nothing = api.news_search(**query(schemas.NewsSearchSchema, query="zzqqxxyy", page=2))
    assert nothing["results"] == [] and nothing["pagination"] == {"page": 2, "items_per_page": 20, "total_pages": 0, "total_count": 0}
    assert (nothing["stories_count"], nothing["comments_count"]) == (None, None)


def test_search_id_the_site_dropped_is_asked_again_once(calls):
    calls.answer("fetch_search", (raw("search_news_payrolls.html"), "89903340"))
    pages = iter([(raw("search_no_result.html"), "89903340"), (raw("search_news_stories_only.html"), "89903341")])
    calls.answer("fetch_search_results", lambda search_id, page: next(pages))
    answer = api.news_search(**query(schemas.NewsSearchSchema, query="nonfarm payrolls", page=3))
    assert len(calls["fetch_search"]) == 2 and len(calls["fetch_search_results"]) == 2 and len(answer["results"]) == 20


def test_threads_search_options(calls):
    calls.answer("fetch_search", (raw("search_forum_fibonacci.html"), "89903308"))
    calls.answer("fetch_thread", raw("thread_1392238_page_2.html"))
    answer = api.threads_search(**query(schemas.ThreadsSearchSchema, query="fibonacci", forums="71,11", search_in="replies",
                                        date_from="2024-01-01", date_to="2024-12-31",
                                        thread="https://www.forexfactory.com/thread/post/15645497"))
    provider, _, options = calls["fetch_search"][0]
    assert provider == "Forum" and options == [
        ("advanced", 1), ("search[Forum][Forums][71]", 1), ("search[Forum][Forums][11]", 1),
        ("search[Forum][SearchIn]", "replies"), ("search[Forum][SortBy]", "lastpostdate"),
        ("search[Forum][DateRange][from]", "2024-01-01"), ("search[Forum][DateRange][to]", "2024-12-31"),
        ("search[Forum][ThreadSearch]", 1392238)]
    assert calls["fetch_thread"] == [("post/15645497", 1)]                # the post's link was turned into its thread
    assert answer["thread_id"] == 1392238 and answer["forums"] == [{"id": 71, "name": "Trading Systems"}, {"id": 11, "name": "Trading Discussion"}]
    assert (answer["threads_count"], answer["replies_count"]) == (814, 20001)
    api.threads_search(**query(schemas.ThreadsSearchSchema, query="fibonacci"))
    assert [name for name, _ in calls["fetch_search"][1][2] if "Forums" in name] == [
        f"search[Forum][Forums][{f}]" for f in (137, 71, 11, 69, 74, 206, 49, 56)]


# ---- forums ----------------------------------------------------------------------------

def test_forums_threads(calls):
    calls.answer("fetch_forum", raw("forum_11_page_2.html"))
    answer = api.forums_threads(**query(schemas.ForumsThreadsSchema, forum="trading-discussion", sort="replies", order="asc", page=2))
    assert calls["fetch_forum"] == [("11", "replycount", "asc", 2)]
    assert answer["pagination"] == {"page": 2, "items_per_page": 40, "total_pages": 376, "total_count": None}
    assert len(answer["threads"]) == 40 and answer["forum"]["name"] == "Trading Discussion"
    calls.answer("fetch_forum", raw("forum_11_past_end.html"))
    past = api.forums_threads(**query(schemas.ForumsThreadsSchema, forum="11", page=4000))
    assert past["threads"] == [] and past["pagination"] == {"page": 4000, "items_per_page": 40, "total_pages": None,
                                                           "total_count": None, "has_next": False}


def test_threads_list(calls):
    calls.answer("fetch_flex", block("threads_block_hot.xml"))
    answer = api.threads_list(**query(schemas.ThreadsListSchema, sort="most_replied", period="7d", forum="trading-systems"))
    name, options, more, referer = calls["fetch_flex"][0]
    assert (name, more, referer) == ("Forum_forumsLeft1", 1, "/forums")
    assert options == [("forum", "71"), ("format", "threads"), ("items", ""), ("sort", "mostreplied"), ("period", "last7d")]
    assert answer["forum"] == {"id": 71, "name": "Trading Systems", "link": "https://www.forexfactory.com/forum/71-trading-systems"}
    assert answer["count"] == 24 and answer["results"][0]["type"] == "thread"
    api.threads_list(**query(schemas.ThreadsListSchema))
    assert calls["fetch_flex"][1][1] == [("forum", "all"), ("format", "threads"), ("items", ""), ("sort", "latest"), ("period", "last24h")]


def test_threads_posts_past_the_end_is_an_empty_page(calls):
    calls.answer("fetch_thread", raw("thread_1392238_page_2.html"))
    last = api.threads_posts(thread="1392238", page=2)
    assert calls["fetch_thread"] == [("1392238", 2)]
    assert [p["number"] for p in last["posts"]] == [21, 22, 23, 24]
    assert last["pagination"] == {"page": 2, "items_per_page": 20, "total_pages": 2, "total_count": None}
    calls.answer("fetch_thread", raw("thread_1392238_past_end.html"))        # the site served page 2 for page 99
    past = api.threads_posts(thread="1392238", page=99)
    assert past["posts"] == [] and past["pagination"]["total_pages"] == 2 and past["thread"]["id"] == 1392238


# ---- trades ----------------------------------------------------------------------------

def test_trades_blocks(calls):
    calls.answer("fetch_flex", block("trades_feed_all.xml"))
    answer = api.trades_list(**query(schemas.TradesListSchema, trade_type="exits", instruments="eurusd,stocks"))
    name, options, more, referer = calls["fetch_flex"][0]
    assert (name, more, referer) == ("Trades/Activity_tradesActivity", 1, "/trades")
    assert options == [("trades/tradetype", "exits"), ("trades/accounttype", "live"), ("mirs", "0"), ("buddies", "off"),
                       ("trades/instruments", ["EURUSD", "stocks"])]
    assert answer["count"] == 120 and answer["instruments"] == ["EURUSD", "stocks"]
    api.trades_list(**query(schemas.TradesListSchema))
    assert all(name != "trades/instruments" for name, _ in calls["fetch_flex"][1][1])       # no filter = everything
    calls.answer("fetch_flex", block("trades_leaderboard_month_live.xml"))
    board = api.trades_leaderboard(**query(schemas.TradesLeaderboardSchema, period="year", account_type="demo"))
    assert calls["fetch_flex"][0][1] == [("trades/period", "thisyear"), ("trades/accounttype", "demo")]
    assert (board["period"], board["count"], board["results"][0]["rank"]) == ("year", 99, 1)
    calls.answer("fetch_flex", block("trades_positions.xml"))
    assert api.trades_positions()["count"] == 8
    calls.answer("fetch_flex", "<div></div>")
    with pytest.raises(ForexFactoryUpstreamError):
        api.trades_positions()


def test_traders_details_joins_the_profile_and_each_account(calls):
    calls.answer("fetch_member", raw("trader_yolanosv.html"))
    calls.answer("fetch_explorer_overview", load("explorer_overview_273724.json")["html"])
    answer = api.traders_details(trader="yolanosv")
    assert calls["fetch_explorer_overview"] == [(273724,)]
    assert answer["username"] == "yolanosv" and answer["accounts_count"] == 1
    account = answer["accounts"][0]
    assert (account["id"], account["name"], account["account_type"]) == (273724, "Principal", "live")
    assert account["broker"] == {"name": "Hantec", "link": "https://www.hantecmarkets.com/"}
    assert account["performance"][2] == {"period": "this_month", "return_percent": 6004.1, "profit": None, "pips": 0,
                                         "equity": None, "unrealized": None, "entries_count": 235, "exits_count": 235,
                                         "lots": None}
    assert len(account["latest_closed_trades"]) == 5


def test_traders_details_survives_an_account_that_does_not_answer(calls):
    calls.answer("fetch_member", raw("trader_yolanosv.html"))
    calls.answer("fetch_explorer_overview", ForexFactoryUpstreamError("HTTP 502"))
    account = api.traders_details(trader="yolanosv")["accounts"][0]
    assert account["broker"] is None and account["latest_closed_trades"] == []
    assert [row["period"] for row in account["performance"]] == ["today", "this_week", "this_month", "this_year", "all_time"]
    calls.answer("fetch_member", raw("trader_tudorioan.html"))
    assert api.traders_details(trader="tudorioan")["accounts"] == []
    calls.answer("fetch_member", raw("trader_not_found.html"))
    with pytest.raises(ForexFactoryNotFound):
        api.traders_details(trader="zzqqxxnobody123")


# ---- market data -----------------------------------------------------------------------

def test_instruments(calls):
    calls.answer("fetch_instrument_list", load("instrument_list.json")["data"])
    assert api.instruments_list()["count"] == 95
    metals = api.instruments_list(asset_class="metal")
    assert metals["count"] == 5 and {i["asset_class"] for i in metals["instruments"]} == {"metal"}
    calls.answer("fetch_quotes", lambda names: list(reversed(load("quotes_eurusd_gold.json")["data"])))
    answer = api.instruments_quote(instruments=["GOLDUSD", "EURUSD"])
    assert calls["fetch_quotes"] == [(["Gold/USD", "EUR/USD"],)]            # asked by the site's own names
    assert [q["name"] for q in answer["quotes"]] == ["Gold/USD", "EUR/USD"]  # answered in the order asked
    with pytest.raises(ForexFactoryNotFound) as e:
        api.instruments_quote(instruments=["EURUSD", "ZZZQQQ"])
    assert "ZZZQQQ" in str(e.value)


def test_instruments_history(calls):
    calls.answer("fetch_instrument_list", load("instrument_list.json")["data"])
    calls.answer("fetch_bars", load("bars_eurusd_h1.json"))
    answer = api.instruments_history(**query(schemas.InstrumentsHistorySchema, instrument="eurusd", interval="h1",
                                             date_from="2026-11-26", limit=5))
    assert calls["fetch_bars"] == [("EUR/USD", "H1", 1795651200, None, 5)]
    assert answer["instrument"] == {"name": "EUR/USD", "symbol": "EURUSD", "link": "https://www.forexfactory.com/market/eurusd"}
    assert (answer["interval"], answer["date_from"], answer["date_to"], answer["count"]) == ("H1", "2026-11-26T00:00:00Z", None, 5)
    with pytest.raises(ForexFactoryNotFound):
        api.instruments_history(**query(schemas.InstrumentsHistorySchema, instrument="zzz/qqq"))


# ---- brokers ---------------------------------------------------------------------------

def test_brokers(calls, monkeypatch):
    calls.answer("fetch_brokers", raw("brokers_united_states.html"))
    monkeypatch.setattr(config, "FOREXFACTORY_DEFAULT_BROKERS_COUNTRY", "united-states")
    answer = api.brokers_list()
    assert calls["fetch_brokers"] == [("united-states",)]
    assert answer["country"]["code"] == "US" and answer["count"] == 3 and answer["brokers"][0]["website"] == "https://www.oanda.com/us-en/"
    with pytest.raises(ForexFactoryNotFound):
        api.brokers_list(country="india")                 # the page that came back is another country's
    calls.answer("fetch_broker", raw("broker_gain_capital_group_llc.html"))
    broker = api.brokers_details(broker="gain-capital-group-llc")
    assert broker["name"] == "FOREX.com" and "placement" not in broker and "is_licensed_in_country" not in broker
    calls.answer("fetch_broker", raw("brokers_united_states.html"))
    with pytest.raises(ForexFactoryNotFound):
        api.brokers_details(broker="nothing-here")
