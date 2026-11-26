"""Offline tests for the /forexfactory/* request schemas and the reference
resolvers.

    python -m pytest forexfactory/test_schemas.py -q
"""
import os
import sys
from datetime import date, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from forexfactory import refs, schemas  # noqa: E402
from schema_fields import load_query  # noqa: E402

SITE = "https://www.forexfactory.com"


def ok(schema, **params):
    data, error = load_query(schema, {k: str(v) for k, v in params.items()})
    assert error is None, error
    return data


def bad(schema, field, **params):
    data, error = load_query(schema, {k: str(v) for k, v in params.items()})
    assert data is None and field in error["errors"], error
    return " ".join(error["errors"][field])


# ---- refs ------------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("150011", "150011"), (" 150011 ", "150011"), ("00150011", "150011"),
    (SITE + "/calendar?day=nov23.2026#detail=150011", "150011"),
    (SITE + "/calendar?day=nov26.2026&event=150483#event=150483", "150483"),
    (SITE + "/calendar?findevent=150009", "150009"),
    ("forexfactory.com/calendar?day=aug23.2026#graph=150009", "150009"),
    ("/calendar?day=nov23.2026#detail=150011", "150011"),
    (SITE + "/calendar/511-nz-core-retail-sales-qq", "series:511"),
    ("//www.forexfactory.com/calendar/11-us-unemployment-claims?x=1", "series:11"),
    (SITE + "/calendar/11", "series:11"),
])
def test_resolve_event(value, expected):
    assert refs.resolve_event(value) == expected


@pytest.mark.parametrize("value", [
    "", "0", "abc", "150011x", "-5", SITE + "/calendar", SITE + "/calendar?week=this", SITE + "/news/1438260-x",
    "https://www.investing.com/economic-calendar/cpi-733", "https://example.com/calendar?day=x#detail=1",
])
def test_resolve_event_rejects(value):
    with pytest.raises(ValueError) as e:
        refs.resolve_event(value)
    assert "calendar" in str(e.value)


@pytest.mark.parametrize("value, expected", [
    ("1438260", "1438260"),
    (SITE + "/news/1438260-eu-proposes-sweeping-new-russia-sanctions-targeting-banks", "1438260"),
    (SITE + "/news/1438260-eu-proposes/comment/16018234#post16018234", "1438260"),
    ("www.forexfactory.com/news/1438260", "1438260"), ("/news/1438745-boj/hit", "1438745"),
])
def test_resolve_story(value, expected):
    assert refs.resolve_story(value) == expected


@pytest.mark.parametrize("value", ["", "story", SITE + "/news", SITE + "/thread/1392238-x", "https://www.cnbc.com/news/1438260-x"])
def test_resolve_story_rejects(value):
    with pytest.raises(ValueError):
        refs.resolve_story(value)


@pytest.mark.parametrize("value, expected", [
    ("11", "11"), ("trading-discussion", "11"), ("Trading Discussion", "11"), ("trading discussion", "11"),
    (SITE + "/forum/71-trading-systems", "71"), (SITE + "/forum/71-trading-systems?sort=lastpost&order=desc&page=2", "71"),
    ("/forum/206", "206"), ("999999", "999999"),
])
def test_resolve_forum(value, expected):
    assert refs.resolve_forum(value) == expected


def test_resolve_forum_rejects_and_the_search_list():
    for value in ("", "no such forum", SITE + "/forums", SITE + "/thread/1392238-x", "https://example.com/forum/11-x"):
        with pytest.raises(ValueError):
            refs.resolve_forum(value)
    assert refs.resolve_forums("11, trading-systems ,11,") == ["11", "71"]
    with pytest.raises(ValueError) as e:
        refs.resolve_forums("158")                  # Commercial Content: not in the site's search form
    assert "trading-discussion" in str(e.value)
    with pytest.raises(ValueError):
        refs.resolve_forums(" , ")


@pytest.mark.parametrize("value, expected", [
    ("1392238", "1392238"), (SITE + "/thread/1392238-4-hour-timeframe-100-pip-trader", "1392238"),
    (SITE + "/thread/1392238-4-hour-timeframe-100-pip-trader?page=2", "1392238"),
    (SITE + "/thread/post/15645497#post15645497", "post/15645497"), ("/thread/post/15645497", "post/15645497"),
    ("//www.forexfactory.com/thread/1434041-elliott-wave-prediction-101?", "1434041"),
])
def test_resolve_thread(value, expected):
    assert refs.resolve_thread(value) == expected


@pytest.mark.parametrize("value", ["", "thread", SITE + "/thread", SITE + "/forum/11-x", "https://example.com/thread/1-x"])
def test_resolve_thread_rejects(value):
    with pytest.raises(ValueError):
        refs.resolve_thread(value)


@pytest.mark.parametrize("value, expected", [
    ("yolanosv", "yolanosv"), ("TudorIoan", "tudorioan"), ("@yolanosv", "yolanosv"), (SITE + "/yolanosv", "yolanosv"),
    (SITE + "/yolanosv#acct.61", "yolanosv"), ("www.forexfactory.com/M.Alam", "m.alam"), ("yhqtv.com", "yhqtv.com"),
])
def test_resolve_trader(value, expected):
    assert refs.resolve_trader(value) == expected


@pytest.mark.parametrize("value", ["", "two words", "calendar", SITE + "/news", SITE + "/news/1438260-x",
                                   SITE + "/brokers/profile/oanda-corporation", "https://x.com/FirstSquawk", "x" * 41])
def test_resolve_trader_rejects(value):
    with pytest.raises(ValueError):
        refs.resolve_trader(value)


@pytest.mark.parametrize("value, expected", [
    ("EUR/USD", "EURUSD"), ("eur/usd", "EURUSD"), ("EURUSD", "EURUSD"), ("Gold/USD", "GOLDUSD"), ("goldusd", "GOLDUSD"),
    ("Nikkei225/USD", "NIKKEI225USD"), (SITE + "/market/eurusd", "EURUSD"), ("/market/usdjpy", "USDJPY"),
])
def test_resolve_instrument(value, expected):
    assert refs.resolve_instrument(value) == expected


def test_resolve_instruments():
    assert refs.resolve_instruments("EUR/USD, gold/usd ,EURUSD,") == ["EURUSD", "GOLDUSD"]
    for value in ("", "EUR USD", "EUR/USD/JPY", SITE + "/calendar", "https://www.tradingview.com/symbols/EURUSD/"):
        with pytest.raises(ValueError):
            refs.resolve_instruments(value)
    assert len(refs.resolve_instruments(",".join(f"AA{n:02d}/USD" for n in range(32)))) == 32
    with pytest.raises(ValueError) as e:
        refs.resolve_instruments(",".join(f"AA{n:02d}/USD" for n in range(33)))
    assert "32" in str(e.value)


@pytest.mark.parametrize("value, expected", [
    ("GB", "united-kingdom"), ("gb", "united-kingdom"), ("United Kingdom", "united-kingdom"), ("united-kingdom", "united-kingdom"),
    ("US", "united-states"), ("north korea", "north-korea"), ("CI", "ivory-coast"),
    (SITE + "/brokers/india", "india"), (SITE + "/brokers/united-states/spreads", "united-states"),
])
def test_resolve_country(value, expected):
    assert refs.resolve_country(value) == expected


@pytest.mark.parametrize("value", ["", "atlantis", "XX", SITE + "/brokers", SITE + "/brokers/profile/oanda-corporation",
                                   SITE + "/brokers/spreads", "https://example.com/brokers/india"])
def test_resolve_country_rejects(value):
    with pytest.raises(ValueError):
        refs.resolve_country(value)


def test_resolve_broker():
    assert refs.resolve_broker("gain-capital-group-llc") == "gain-capital-group-llc"
    assert refs.resolve_broker("OANDA-Corporation") == "oanda-corporation"
    assert refs.resolve_broker(SITE + "/brokers/profile/gain-capital-group-llc") == "gain-capital-group-llc"
    for value in ("", "two words", SITE + "/brokers/india", SITE + "/brokers/brand/forexcom", "https://www.oanda.com/"):
        with pytest.raises(ValueError):
            refs.resolve_broker(value)


def test_time_zones():
    assert refs.resolve_time_zone("UTC") == "Etc/UTC" and refs.resolve_time_zone("etc/utc") == "Etc/UTC"
    assert refs.resolve_time_zone("america/new_york") == "America/New_York"
    assert refs.time_zone_cookie("Etc/UTC") == "fftimezone=Etc%2FUTC"
    assert refs.time_zone_cookie(None) == "fftimezone=Etc%2FUTC"
    assert refs.time_zone_cookie("America/Argentina/Buenos_Aires") == "fftimezone=America%2FArgentina%2FBuenos_Aires"
    for value in ("", "Mars/Olympus", "EST5EDT", "+05:30"):
        with pytest.raises(ValueError):
            refs.resolve_time_zone(value)
    assert len(refs.TIME_ZONES) == 136 and len(refs.COUNTRIES) == 250


def test_links():
    assert refs.absolute("/news/1-x") == SITE + "/news/1-x" and refs.absolute("tudorioan") == SITE + "/tudorioan"
    assert refs.absolute("//www.forexfactory.com/news/1-x?") == "https://www.forexfactory.com/news/1-x?"
    assert refs.absolute("javascript:void(0);") is None and refs.absolute("") is None and refs.absolute(None) is None
    assert refs.member_link("/nattsir#acct.64-tab.list-ticket.1") == SITE + "/nattsir#acct.64-tab.list-ticket.1"
    assert refs.market_link("Gold/USD") == SITE + "/market/goldusd" and refs.market_link(None) is None
    assert refs.series_id("/calendar/511-nz-core-retail-sales-qq") == 511 and refs.series_id("/calendar?day=x") is None


# ---- events ----------------------------------------------------------------------------

def test_events_list_defaults_and_filters():
    assert ok(schemas.EventsListSchema) == {"date_from": None, "date_to": None, "currencies": None, "impacts": None,
                                           "event_types": None, "timezone": "Etc/UTC"}
    data = ok(schemas.EventsListSchema, date_from="2026-11-22", date_to="2026-11-28", currencies="usd, EUR,usd",
              impacts="High,medium", event_types="inflation,central_bank", timezone="america/new_york")
    assert data == {"date_from": "2026-11-22", "date_to": "2026-11-28", "currencies": ["USD", "EUR"],
                    "impacts": ["high", "medium"], "event_types": ["inflation", "central_bank"],
                    "timezone": "America/New_York"}
    assert ok(schemas.EventsListSchema, timezone="")["timezone"] == "Etc/UTC"
    assert ok(schemas.EventsListSchema, date_from="2026-01-01", date_to="2026-03-03")["date_to"] == "2026-03-03"     # 62 days


def test_events_list_rejects():
    assert "AUD" in bad(schemas.EventsListSchema, "currencies", currencies="USD,INR")
    assert "holiday" in bad(schemas.EventsListSchema, "impacts", impacts="severe")
    assert "speeches" in bad(schemas.EventsListSchema, "event_types", event_types="earnings")
    assert "IANA" in bad(schemas.EventsListSchema, "timezone", timezone="Mars/Olympus")
    assert "YYYY-MM-DD" in bad(schemas.EventsListSchema, "date_from", date_from="22/11/2026")
    assert "62 days" in bad(schemas.EventsListSchema, "date_to", date_from="2026-01-01", date_to="2026-03-04")
    assert "before" in bad(schemas.EventsListSchema, "date_to", date_from="2026-11-28", date_to="2026-11-22")
    assert "2007-01-01" in bad(schemas.EventsListSchema, "date_from", date_from="2006-06-01")
    assert "2027-12-31" in bad(schemas.EventsListSchema, "date_to", date_to="2028-01-02")
    data, error = load_query(schemas.EventsListSchema, {"country": "US"})
    assert data is None and "country" in error["errors"]          # an unknown param is refused, not ignored


def test_event_schemas():
    assert ok(schemas.EventSchema, event="150011") == {"event": "150011"}
    assert ok(schemas.EventSchema, event=SITE + "/calendar/11-us-unemployment-claims") == {"event": "series:11"}
    assert "calendar event id" in bad(schemas.EventSchema, "event", event="cpi")
    bad(schemas.EventSchema, "event")
    assert ok(schemas.EventsHistorySchema, event="147025") == {"event": "147025", "limit": 100}
    assert ok(schemas.EventsHistorySchema, event="147025", limit=5000)["limit"] == 5000
    bad(schemas.EventsHistorySchema, "limit", event="147025", limit=5001)
    bad(schemas.EventsHistorySchema, "limit", event="147025", limit=0)
    assert ok(schemas.EventsSearchSchema, query="  non-farm  ") == {"query": "non-farm"}
    bad(schemas.EventsSearchSchema, "query", query="")
    bad(schemas.EventsSearchSchema, "query", query="x" * 101)


# ---- news ------------------------------------------------------------------------------

def test_news_list():
    assert ok(schemas.NewsListSchema) == {"category": "all", "sort": "latest", "period": None, "instrument": None,
                                         "event": None, "page": 1}
    data = ok(schemas.NewsListSchema, category="Technical", sort="most_viewed", period="7d", instrument="eur/usd",
              event="150011", page=17)
    assert data == {"category": "technical", "sort": "most_viewed", "period": "7d", "instrument": "EURUSD",
                    "event": "150011", "page": 17}
    assert ok(schemas.NewsListSchema, sort="", category="")["sort"] == "latest"
    assert ok(schemas.NewsListSchema, event=SITE + "/calendar/11-us-unemployment-claims")["event"] == "series:11"
    assert "breaking" in bad(schemas.NewsListSchema, "category", category="crypto")
    assert "most_viewed" in bad(schemas.NewsListSchema, "sort", sort="newest")
    assert "30d" in bad(schemas.NewsListSchema, "period", sort="most_commented", period="1y")
    assert "no window" in bad(schemas.NewsListSchema, "period", period="7d")                   # the site would ignore it
    for sort in ("hot", "last_commented"):                                                     # every period answered the same rows
        assert "most_commented, most_viewed" in bad(schemas.NewsListSchema, "period", sort=sort, period="7d")
    bad(schemas.NewsListSchema, "page", page=18)
    bad(schemas.NewsListSchema, "page", page=0)
    bad(schemas.NewsListSchema, "instrument", instrument="EUR USD")


def test_news_search_and_story():
    assert ok(schemas.NewsSearchSchema, query="nonfarm payrolls") == {
        "query": "nonfarm payrolls", "categories": None, "search_in": "all", "sort": "date", "page": 1}
    data = ok(schemas.NewsSearchSchema, query="gold", categories="Technical, breaking", search_in="stories", sort="relevance", page=1500)
    assert data["categories"] == ["technical", "breaking"] and data["search_in"] == "stories" and data["sort"] == "relevance"
    assert "breaking, fundamental" in bad(schemas.NewsSearchSchema, "categories", query="gold", categories="all")
    assert "comments" in bad(schemas.NewsSearchSchema, "search_in", query="gold", search_in="replies")
    bad(schemas.NewsSearchSchema, "sort", query="gold", sort="newest")
    bad(schemas.NewsSearchSchema, "page", query="gold", page=1501)
    bad(schemas.NewsSearchSchema, "query")
    assert ok(schemas.StorySchema, story=SITE + "/news/1438260-eu-proposes") == {"story": "1438260"}
    assert "news story id" in bad(schemas.StorySchema, "story", story="eu-proposes")


# ---- forums ----------------------------------------------------------------------------

def test_forum_schemas():
    assert ok(schemas.ForumsListSchema) == {}
    assert ok(schemas.ForumsThreadsSchema, forum="trading-discussion") == {"forum": "11", "sort": "last_reply", "order": "desc", "page": 1}
    data = ok(schemas.ForumsThreadsSchema, forum=SITE + "/forum/71-trading-systems", sort="Replies", order="ASC", page=3)
    assert data == {"forum": "71", "sort": "replies", "order": "asc", "page": 3}
    assert "last_reply" in bad(schemas.ForumsThreadsSchema, "sort", forum="11", sort="views")       # the site ignores sort=views
    bad(schemas.ForumsThreadsSchema, "order", forum="11", order="up")
    bad(schemas.ForumsThreadsSchema, "forum", forum="no such forum")
    bad(schemas.ForumsThreadsSchema, "forum")


def test_threads_list():
    assert ok(schemas.ThreadsListSchema) == {"sort": "latest", "period": None, "forum": None, "format": "threads"}
    data = ok(schemas.ThreadsListSchema, sort="most_replied", period="7d", forum="trading-systems", format="posts")
    assert data == {"sort": "most_replied", "period": "7d", "forum": "71", "format": "posts"}
    assert "most_viewed" in bad(schemas.ThreadsListSchema, "period", period="7d")                  # latest has no window
    assert "3d" in bad(schemas.ThreadsListSchema, "period", sort="most_viewed", period="48h")
    for sort in ("latest_liked", "most_liked"):                 # the site answers them with other rows than they name
        assert "most_viewed" in bad(schemas.ThreadsListSchema, "sort", sort=sort)
    assert "trading-systems" in bad(schemas.ThreadsListSchema, "forum", forum="158")               # the block would list every forum
    bad(schemas.ThreadsListSchema, "format", format="replies")
    bad(schemas.ThreadsListSchema, "sort", sort="newest")


def test_threads_search_and_posts():
    assert ok(schemas.ThreadsSearchSchema, query="fibonacci") == {
        "query": "fibonacci", "forums": None, "search_in": "all", "sort": "date", "date_from": None, "date_to": None,
        "thread": None, "page": 1}
    data = ok(schemas.ThreadsSearchSchema, query="pivot", forums="71, trading-discussion", search_in="replies", sort="relevance",
              date_from="2024-01-01", date_to="2024-12-31", thread=SITE + "/thread/10378-cable-update-gbpusd", page=2)
    assert data["forums"] == ["71", "11"] and data["thread"] == "10378" and data["date_from"] == "2024-01-01"
    assert "before" in bad(schemas.ThreadsSearchSchema, "date_to", query="x", date_from="2024-12-31", date_to="2024-01-01")
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    bad(schemas.ThreadsSearchSchema, "date_from", query="x", date_from=tomorrow)
    assert "stories" not in bad(schemas.ThreadsSearchSchema, "search_in", query="x", search_in="stories")
    bad(schemas.ThreadsSearchSchema, "forums", query="x", forums="158")
    assert ok(schemas.ThreadsPostsSchema, thread="1392238") == {"thread": "1392238", "page": 1}
    assert ok(schemas.ThreadsPostsSchema, thread=SITE + "/thread/post/15645497#post15645497", page=43000) == {
        "thread": "post/15645497", "page": 43000}
    bad(schemas.ThreadsPostsSchema, "thread", thread="cable update")
    bad(schemas.ThreadsPostsSchema, "page", thread="1", page=100001)


# ---- trades ----------------------------------------------------------------------------

def test_trades_schemas():
    assert ok(schemas.TradesListSchema) == {"trade_type": "all", "account_type": "live", "instruments": None}
    data = ok(schemas.TradesListSchema, trade_type="Winners", account_type="demo", instruments="eurusd, GBPUSD,Stocks")
    assert data == {"trade_type": "winners", "account_type": "demo", "instruments": ["EURUSD", "GBPUSD", "stocks"]}
    assert "EURUSD" in bad(schemas.TradesListSchema, "instruments", instruments="XAUUSD")           # not in the feed's own filter
    bad(schemas.TradesListSchema, "trade_type", trade_type="open")
    bad(schemas.TradesListSchema, "account_type", account_type="real")
    assert ok(schemas.TradesPositionsSchema) == {}
    assert ok(schemas.TradesLeaderboardSchema) == {"period": "month", "account_type": "live"}
    assert ok(schemas.TradesLeaderboardSchema, period="YEAR", account_type="demo") == {"period": "year", "account_type": "demo"}
    assert "week" in bad(schemas.TradesLeaderboardSchema, "period", period="day")
    assert ok(schemas.TraderSchema, trader=SITE + "/yolanosv#acct.61") == {"trader": "yolanosv"}
    assert "username" in bad(schemas.TraderSchema, "trader", trader="two words")


# ---- market data -----------------------------------------------------------------------

def test_instrument_schemas():
    assert ok(schemas.InstrumentsListSchema) == {"asset_class": None}
    assert ok(schemas.InstrumentsListSchema, asset_class="Metal") == {"asset_class": "metal"}
    bad(schemas.InstrumentsListSchema, "asset_class", asset_class="bonds")
    assert ok(schemas.InstrumentsQuoteSchema, instruments="EUR/USD, gold/usd") == {"instruments": ["EURUSD", "GOLDUSD"]}
    assert "32" in bad(schemas.InstrumentsQuoteSchema, "instruments", instruments=",".join(f"AA{n:02d}/USD" for n in range(33)))
    bad(schemas.InstrumentsQuoteSchema, "instruments")
    assert ok(schemas.InstrumentsHistorySchema, instrument="eurusd") == {
        "instrument": "EURUSD", "interval": "D1", "date_from": None, "date_to": None, "limit": 200}
    data = ok(schemas.InstrumentsHistorySchema, instrument=SITE + "/market/eurusd", interval="H4", date_from="2026-11-01",
              date_to="2026-11-02", limit=9999)
    # a day is its first second as a start and its last as an end
    assert (data["interval"], data["date_from"], data["date_to"], data["limit"]) == ("h4", 1793491200, 1793663999, 9999)
    assert ok(schemas.InstrumentsHistorySchema, instrument="eurusd", date_to="2026-11-26T09:30Z")["date_to"] == 1795685400
    assert ok(schemas.InstrumentsHistorySchema, instrument="eurusd", date_from="2026-11-26 09:30:15")["date_from"] == 1795685415
    assert "MN1" in bad(schemas.InstrumentsHistorySchema, "interval", instrument="eurusd", interval="M2").upper()
    bad(schemas.InstrumentsHistorySchema, "limit", instrument="eurusd", limit=10000)          # the site answers 422
    assert "day" in bad(schemas.InstrumentsHistorySchema, "date_from", instrument="eurusd", date_from="last week")
    assert "before" in bad(schemas.InstrumentsHistorySchema, "date_to", instrument="eurusd", date_from="2026-11-02", date_to="2026-11-01")
    assert "future" in bad(schemas.InstrumentsHistorySchema, "date_from", instrument="eurusd", date_from="2099-01-01")


# ---- brokers ---------------------------------------------------------------------------

def test_broker_schemas():
    assert ok(schemas.BrokersListSchema) == {"country": None}
    assert ok(schemas.BrokersListSchema, country="gb") == {"country": "united-kingdom"}
    assert ok(schemas.BrokersListSchema, country=SITE + "/brokers/india") == {"country": "india"}
    assert "ISO code" in bad(schemas.BrokersListSchema, "country", country="atlantis")
    assert ok(schemas.BrokerSchema, broker=SITE + "/brokers/profile/gain-capital-group-llc") == {"broker": "gain-capital-group-llc"}
    bad(schemas.BrokerSchema, "broker", broker="gain capital")
    bad(schemas.BrokerSchema, "broker")


_VALID = {"event": "150011", "story": "1438260", "forum": "11", "thread": "1392238", "trader": "yolanosv",
          "instrument": "EUR/USD", "instruments": "EUR/USD", "broker": "gain-capital-group-llc", "query": "cpi"}
_SCHEMAS = [schema for schema in vars(schemas).values()
            if isinstance(schema, type) and issubclass(schema, schemas.BaseSchema) and schema is not schemas.BaseSchema]


@pytest.mark.parametrize("schema", _SCHEMAS, ids=lambda schema: schema.__name__)
def test_an_optional_param_sent_empty_is_the_absent_param(schema):
    """A form or an automation that sends every field: `page=`, `limit=` and `date_from=` were a 400."""
    fields = {field.data_key or name: field for name, field in schema().fields.items()}
    base = {key: _VALID[key] for key, field in fields.items() if field.required}
    expected = ok(schema, **base)
    for key, field in fields.items():
        if field.required:
            bad(schema, key, **{**base, key: ""})                    # a required one is still refused
        else:
            assert ok(schema, **{**base, key: ""}) == expected, key
    assert ok(schema, **{**base, **{key: "  " for key in fields if key not in base}}) == expected


def test_every_field_has_a_description():
    for name in dir(schemas):
        schema = getattr(schemas, name)
        if isinstance(schema, type) and issubclass(schema, schemas.BaseSchema) and schema is not schemas.BaseSchema:
            for field_name, field in schema().fields.items():
                assert field.metadata.get("description"), f"{name}.{field_name} has no description"
