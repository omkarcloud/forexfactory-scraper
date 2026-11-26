"""Offline tests for forexfactory/parsers.py against the raw captures in
fixtures/ (taken 2026-11-26 through fetch.py, untrimmed; the large ones
are kept packed).

    python -m pytest forexfactory/test_parsers.py -q
"""
import gzip
import json
import os
import re
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from forexfactory import parsers  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
NOW = datetime(2026, 11, 26, 9, 40, tzinfo=timezone.utc)      # when the fixtures were captured


def raw(name):
    """A fixture's text, as fetch.py decodes the site's bytes (windows-1252)."""
    path = os.path.join(FIXTURES, name)
    if not os.path.exists(path):
        path += ".gz"
    with open(path, "rb") as f:
        body = f.read()
    return (gzip.decompress(body) if path.endswith(".gz") else body).decode("cp1252", "replace")


def load(name):
    return json.loads(raw(name))


def block(name):
    """The HTML block inside a flex.php answer, as fetch_flex cuts it out."""
    return re.search(r"<flex><!\[CDATA\[(.*)\]\]></flex>", raw(name), re.S).group(1)


def walk(comments, depth=1):
    for comment in comments:
        yield comment, depth
        yield from walk(comment["replies"], depth + 1)


# ---- values ----------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("1.4%", 1.4), ("-0.5%", -0.5), ("189K", 189000), ("21.0K", 21000), ("-12.5B", -12500000000), ("1.2T", 1200000000000),
    ("54.5", 54.5), ("3", 3), ("<0.10%", 0.1), ("1,234", 1234), ("5|4", None), ("1-0-8", None), ("", None), (None, None),
    ("0.25%|0-2", None),
])
def test_value_number(text, expected):
    assert parsers.value_number(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("6,004.1%", 6004.1), ("-0.1%", -0.1), ("0.0% MTM", 0), ("na", None), ("", None), (None, None),
])
def test_percent(text, expected):
    assert parsers.percent(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("Apr 6, 2026 7:52pm", "2026-04-06T19:52:00Z"),
    ("Nov 25, 9:01am (20 hr ago)", "2026-11-25T09:01:00Z"),
    ("Nov 24, 2026 12:04am", "2026-11-24T00:04:00Z"),
    ("Edited Dec 4, 2007 12:04pm", "2007-12-04T12:04:00Z"),
    ("Dec 30, 11:15pm (2 days ago)", "2025-12-30T23:15:00Z"),      # no year: not in the future
    ("37 hr ago", None), ("", None), (None, None),
])
def test_stamp(text, expected):
    assert parsers._stamp(text, NOW) == expected


def test_when_reads_dates_and_relative_times():
    assert parsers._when("jvivi Nov 4 , 2026", NOW) == ("2026-11-04", None)        # the year sits in its own <span>
    assert parsers._when("Gelubrin replied < 1 min ago", NOW) == (None, "< 1 min ago")
    assert parsers._when("Devihaan 1 hr 47 min ago", NOW) == (None, "1 hr 47 min ago")
    assert parsers._when("Nov 24, 4:35pm (42 hr ago)", NOW) == ("2026-11-24T16:35:00Z", "42 hr ago")
    assert parsers._when("Submitted Nov 9, 2026", NOW) == ("2026-11-09", None)


def test_windows_1252_references_become_characters():
    # the site writes an apostrophe as &#x92;, which an HTML parser reads as a control character
    assert parsers._plain("It&#x92;s &#x93;fine&#x94; &#x97; ok &lt;b&gt;") == "It’s “fine” — ok <b>"
    assert parsers._plain("<b>US CPI &amp; PPI</b>") == "US CPI & PPI"
    assert parsers._note("Released Quarterly;") == "Released Quarterly"


# ---- the calendar ----------------------------------------------------------------------

def test_calendar():
    calendar = parsers.parse_calendar(load("calendar_three_days_utc.json"), "Etc/UTC")
    assert (calendar["date_from"], calendar["date_to"]) == ("2026-11-22", "2026-11-24")
    events = calendar["events"]
    assert len(events) == 32 and [e["id"] for e in events][:3] == [150011, 150010, 150917]
    first = events[0]
    assert first == {
        "id": 150011, "name": "Core Retail Sales q/q", "full_name": "NZ Core Retail Sales q/q",
        "link": "https://www.forexfactory.com/calendar?day=nov22.2026#detail=150011",
        "currency": "NZD", "country": "NZ", "impact": "low",
        "date": "2026-11-22", "time": "21:45", "datetime": "2026-11-22T21:45:00Z", "time_label": None,
        "is_all_day": False, "is_tentative": False,
        "actual": "1.4%", "actual_value": 1.4, "forecast": "0.8%", "forecast_value": 0.8,
        "previous": "0.7%", "previous_value": 0.7, "revised_previous": "0.8%", "revised_previous_value": 0.8,
        "actual_vs_forecast": "better", "revision_vs_previous": None,
        "has_history": True, "has_linked_threads": True, "notice": None,
        "series": {"id": 511, "link": "https://www.forexfactory.com/calendar/511-nz-core-retail-sales-qq"},
    }
    assert {e["impact"] for e in events} == {"low", "medium", "holiday"}
    assert all(set(e) == set(first) for e in events)


def test_calendar_all_day_event_keeps_its_own_date_in_any_zone():
    utc = parsers.parse_calendar(load("calendar_three_days_utc.json"), "Etc/UTC")["events"]
    holiday = next(e for e in utc if e["id"] == 147468)
    assert (holiday["date"], holiday["time"], holiday["datetime"], holiday["time_label"]) == ("2026-11-23", None, None, "All Day")
    assert holiday["is_all_day"] is True and holiday["impact"] == "holiday" and holiday["actual"] is None
    # asked in New York the site lists the Japanese holiday under Nov 22; its date is still Nov 23
    new_york = parsers.parse_calendar(load("calendar_three_days_new_york.json"), "America/New_York")["events"]
    holiday = next(e for e in new_york if e["id"] == 147468)
    assert holiday["date"] == "2026-11-23" and holiday["time"] is None
    release = next(e for e in new_york if e["id"] == 150011)
    assert (release["date"], release["time"], release["datetime"]) == ("2026-11-22", "16:45", "2026-11-22T21:45:00Z")


def test_calendar_zone_check():
    new_york = load("calendar_three_days_new_york.json")
    assert parsers.calendar_zone_matches(new_york, "America/New_York") is True
    assert parsers.calendar_zone_matches(new_york, "Etc/UTC") is False      # the site ignored the zone asked
    assert parsers.calendar_zone_matches(load("calendar_three_days_utc.json"), "Etc/UTC") is True
    assert parsers.calendar_zone_matches(load("calendar_past_the_calendar.json"), "Etc/UTC") is True
    # the day a zone's clocks skip midnight starts at 01:00: Chile's summer time begins Sunday 2026-09-06 at 00:00
    skipped = {"days": [{"dateline": 1788667200}]}                          # 2026-09-06T04:00:00Z = 01:00 in Santiago
    assert parsers.calendar_zone_matches(skipped, "America/Santiago") is True
    assert parsers.calendar_zone_matches(skipped, "Etc/UTC") is False
    assert parsers.calendar_zone_matches({"days": [{"dateline": 1788667200 + 3600}]}, "America/Santiago") is False
    # a range that starts on the day the clocks go back: the site stamps that day 23:00 (2026-11-26)
    for zone, stamp in (("America/New_York", 1793592000),      # 2026-11-01 23:00 EST
                        ("Europe/London", 1792969200),         # 2026-10-25 23:00 GMT
                        ("Australia/Sydney", 1775394000)):     # 2026-04-05 23:00 AEST
        assert parsers.calendar_zone_matches({"days": [{"dateline": stamp}]}, zone) is True, zone
        assert parsers.calendar_zone_matches({"days": [{"dateline": stamp}]}, "Etc/UTC") is False, zone
    assert parsers.calendar_zone_matches({"days": [{"dateline": 1793592000 - 3600}]}, "America/New_York") is False


def test_calendar_sparse_and_empty():
    holidays = parsers.parse_calendar(load("calendar_holidays_only.json"))["events"]
    assert [(e["id"], e["currency"], e["date"], e["time_label"], e["impact"]) for e in holidays] == [
        (147468, "JPY", "2026-11-23", "All Day", "holiday"), (146480, "USD", "2026-11-26", "All Day", "holiday")]
    assert parsers.parse_calendar(load("calendar_past_the_calendar.json"))["events"] == []
    assert parsers.parse_calendar({}) == {"date_from": None, "date_to": None, "events": []}


def test_event_row_from_its_calendar_page():
    page = raw("event_page_150011.html")
    row = parsers.parse_event_row(page, 150011)
    assert row["full_name"] == "NZ Core Retail Sales q/q" and row["datetime"] == "2026-11-22T21:45:00Z"
    assert row["actual_value"] == 1.4 and row["series"]["id"] == 511
    assert parsers.parse_event_row(page, 999999999) is None
    assert parsers.parse_event_row("<html></html>", 150011) is None


def test_event_details():
    details = parsers.parse_event_details(load("event_details_150011.json")["data"])
    assert details["source"] == {"name": "Statistics New Zealand", "link": "https://www.stats.govt.nz/",
                                 "latest_release_link": "https://www.stats.govt.nz/insights?filters=Retail%20trade%20survey%2CInformation%20releases"}
    assert details["measures"].startswith("Change in the total volume of inflation-adjusted sales")
    assert details["usual_effect"] == "'Actual' greater than 'Forecast' is good for currency"
    assert details["frequency"] == "Released Quarterly, about 55 days after the quarter ends"
    assert details["also_called"] == "Retail Sales Ex Autos" and details["other_details"] == []
    assert details["has_more_releases"] is True and len(details["recent_releases"]) == 5
    assert details["recent_releases"][0] == {
        "id": 150009, "date": "2026-08-23", "link": "https://www.forexfactory.com/calendar?day=aug23.2026#detail=150009",
        "impact": "low", "actual": "0.7%", "actual_value": 0.7, "forecast": "0.3%", "forecast_value": 0.3,
        "previous": "1.0%", "previous_value": 1, "revised_previous": "1.1%", "revised_previous_value": 1.1,
        "actual_vs_forecast": "better", "revision_vs_previous": None, "description": None}
    assert [s["id"] for s in details["related_stories"]] == [1438119, 1438116]
    assert details["linked_threads"] == []


def test_event_details_of_other_kinds():
    holiday = parsers.parse_event_details(load("event_details_holiday_140562.json")["data"])
    assert holiday["notice"] == "French banks will be closed in observance of New Year's Day"
    assert holiday["why_traders_care"].startswith("Banks facilitate the majority of foreign exchange volume")
    assert holiday["next_release"] == {"date": "2025-04-21", "event_id": 140571,
                                       "link": "https://www.forexfactory.com/calendar?day=apr21.2025#detail=140571"}
    assert holiday["source"] is None and holiday["linked_threads"] == []        # here the site sends a list, not {threads}
    assert holiday["recent_releases"][0]["description"] == "French banks will be closed in observance of Christmas Day"
    speech = parsers.parse_event_details(load("event_details_speech_157090.json")["data"])
    assert speech["speaker"] == "BOE Chief Economist Huw Pill"
    assert speech["acronyms"] == "Bank of England (BOE), Monetary Policy Committee (MPC)"
    assert speech["description"].startswith("Due to participate in a fireside chat")
    summit = parsers.parse_event_details(load("event_details_all_currencies_141715.json")["data"])
    assert summit["frequency"] == "Annually" and summit["source"]["name"] == "World Economic Forum"
    assert summit["related_stories"][0]["preview"].startswith("It’s that time of year")
    assert parsers.parse_event_details({})["recent_releases"] == []


def test_event_history():
    history = parsers.parse_event_history(load("event_history_150011.json"))
    assert (history["series_id"], history["interval"], history["decimals"], history["has_more"]) == (511, "MN3", 1, False)
    assert len(history["releases"]) == 80
    assert history["releases"][0] == {"id": 150011, "date": "2026-11-22", "datetime": "2026-11-22T21:45:00Z",
                                      "actual": "1.4%", "actual_value": 1.4, "forecast": "0.8%", "forecast_value": 0.8,
                                      "revised_actual": None, "revised_actual_value": None, "is_latest": True}
    assert history["releases"][1]["revised_actual"] == "0.8%"       # what the release's own number was revised to
    oldest = history["releases"][-1]
    assert (oldest["id"], oldest["date"], oldest["forecast"]) == (37727, "2007-02-14", None)
    weekly = parsers.parse_event_history(load("event_history_147025_limit_5.json"))
    assert (len(weekly["releases"]), weekly["has_more"], weekly["interval"]) == (5, True, "W1")
    assert weekly["releases"][0]["actual"] == "189K" and weekly["releases"][0]["actual_value"] == 189000
    holiday = parsers.parse_event_history(load("event_history_holiday_140562.json"))
    assert len(holiday["releases"]) == 1 and holiday["releases"][0]["actual"] is None
    assert parsers.parse_event_history({})["releases"] == []


def test_event_series_page():
    series = parsers.parse_event_series(raw("event_series_11.html"))
    assert (series["id"], series["name"]) == (11, "US Unemployment Claims")
    assert series["link"] == "https://www.forexfactory.com/calendar/11-us-unemployment-claims"
    assert series["why_traders_care"].startswith("Although it's generally viewed as a lagging indicator")
    assert series["latest_release"]["id"] == 147025 and series["latest_release"]["actual_value"] == 189000
    assert series["next_release"]["id"] == 147026 and series["next_release"]["datetime"] == "2026-12-03T13:30:00Z"
    quarterly = parsers.parse_event_series(raw("event_series_511.html"))
    assert quarterly["latest_release"]["id"] == 150011 and quarterly["next_release"] is None      # `upcoming` is [] here
    assert parsers.parse_event_series(raw("event_series_not_found.html"))["latest_release"] is None


def test_event_search():
    results = parsers.parse_event_search(load("event_search_cpi.json"))
    assert len(results) == 15
    assert results[0] == {"id": 79, "name": "US Core CPI m/m", "link": "https://www.forexfactory.com/calendar/79-us-core-cpi-mm",
                          "impact": "high"}
    assert results[-1]["impact"] == "medium"
    assert parsers.parse_event_search(load("event_search_no_result.json")) == []


# ---- news ------------------------------------------------------------------------------

def test_news_list():
    stories, has_more = parsers.parse_news_list(load("news_list_latest.json"))
    assert len(stories) == 30 and has_more is True
    first = stories[0]
    assert first == {
        "id": 1438779, "title": "Germany's Merz Says We're Only At The Beginning In EU Budget Talks",
        "link": "https://www.forexfactory.com/news/1438779-germanys-merz-says-were-only-at-the-beginning",
        "source": "@FirstSquawk", "preview": "Germany's Merz Says We're Only At The Beginning In Eu Budget Talks",
        "image": "https://assets.faireconomy.media/nfs/npd/2025/02/26/npd_09_35_54.v2.png", "impact": "low",
        "published_at": "2026-11-26T09:24:29Z", "comments_count": 0, "updates_count": 0, "is_video": False,
        "is_volatility_now": False, "is_linked_to_calendar": True}
    assert all("<" not in (s["preview"] or "") and "&#" not in (s["title"] or "") for s in stories)
    updated = next(s for s in stories if s["id"] == 1438745)
    assert updated["updates_count"] == 4 and updated["comments_count"] == 1
    linked, more = parsers.parse_news_list(load("news_list_for_event_150011.json"))
    assert [(s["id"], s["published_at"]) for s in linked] == [(1438119, "2026-11-23T00:00:16Z"), (1438116, "2026-11-22T21:47:27Z")]
    assert more is False and parsers.parse_news_list({}) == ([], False)


def test_news_story():
    story = parsers.parse_news_story(raw("news_story_1438260.html"), NOW)
    assert story["id"] == 1438260
    assert story["title"] == "EU proposes sweeping new Russia sanctions targeting banks, crypto and sports events"
    assert story["link"] == "https://www.forexfactory.com/news/1438260-eu-proposes-sweeping-new-russia-sanctions-targeting-banks"
    assert story["source"] == "msn.com" and story["source_link"].startswith("https://www.msn.com/en-us/news/other/eu-proposes")
    assert story["text"].startswith("The European Commission on Monday proposed to target dozens of Russia’s banks")
    assert "full story" not in story["text"]
    assert story["image"].startswith("https://assets.faireconomy.media/nfs/public/")
    assert (story["category"], story["impact"], story["instruments"]) == ("Fundamental Analysis", None, [])
    assert (story["posted_at"], story["comments_count"], story["views_count"]) == ("2026-11-24T03:19:00Z", 23, 3011)
    assert story["posted_by"]["username"] == "Newsstand" and story["posted_by"]["link"] == "https://www.forexfactory.com/newsstand"
    assert story["post"] is None and story["updates"] == [] and len(story["related_stories"]) == 3


def test_news_story_from_a_post_with_updates():
    story = parsers.parse_news_story(raw("news_story_tweet_1438745.html"), NOW)
    assert story["source"] == "@FirstSquawk" and story["source_link"] == "https://x.com/FirstSquawk/status/2125820034299912541"
    assert story["post"] == {"author": "First Squawk", "username": "@FirstSquawk",
                             "text": "BOJ Board Member Tamura Signals Potential for 25-BPS Rate Hikes at Intervals of Several Months",
                             "link": "https://x.com/FirstSquawk/status/2125820034299912541", "posted_at": "2026-11-26T05:12:00Z"}
    assert (story["category"], story["impact"], story["instruments"]) == ("Breaking", "low", ["USD/JPY"])
    assert story["posted_at"] == "2026-11-26T05:14:00Z"         # "Nov 26, 5:14am", no year on the page
    assert len(story["updates"]) == 4
    assert story["updates"][0]["added_time"] == "05:14" and story["updates"][0]["source"] == "@RedboxWire"
    assert story["updates"][0]["post"]["posted_at"] == "2026-11-26T05:14:00Z" and story["updates"][0]["image"] is None


def test_news_story_not_found_page_has_no_story():
    assert parsers.parse_news_story(raw("news_story_not_found.html"), NOW)["id"] is None


def test_news_comments():
    parsed = parsers.parse_news_comments(load("news_comments_1438260.json")["comments"], NOW)
    assert parsed["story_id"] == 1438260 and parsed["comments_count"] == 23 and len(parsed["comments"]) == 6
    everything = list(walk(parsed["comments"]))
    assert len(everything) == 23 and max(depth for _, depth in everything) == 5
    first = parsed["comments"][0]
    assert first["id"] == 16018234 and first["author"] == {
        "username": "TudorIoan", "link": "https://www.forexfactory.com/tudorioan",
        "avatar": "https://assets.faireconomy.media/nfs/customavatars/thumbs/medium/avatar438701_6.gif",
        "rank": "High Impact Member (top 1%)"}
    assert first["link"].endswith("/comment/16018234#post16018234")
    assert (first["posted_at"], first["posted_ago"]) == ("2026-11-24T11:05:00Z", "46 hr ago")
    assert first["text"].startswith("You, Anti-EU people") and "\U0001f923" in first["text"] and "\n" in first["text"]
    assert [r["id"] for r in first["replies"]] == [16018250, 16018253, 16018307, 16018311]
    assert first["replies"][0]["text"] == "Keep writing - the more the better"      # the reply's text, not its parent's
    assert first["replies"][0]["author"]["username"] == "Trader#442D" and first["replies"][0]["author"]["link"] is None
    liked = {c["id"]: (c["likes_count"], c["dislikes_count"]) for c, _ in everything if c["likes_count"] or c["dislikes_count"]}
    assert liked[16017955] == (1, 1) and liked[16017997] == (1, 0)
    assert parsers.parse_news_comments(load("news_comments_none_1438116.json")["comments"], NOW) == {
        "story_id": 1438116, "story_link": "https://www.forexfactory.com/news/1438116-nz-retail-trade-survey-september-2026-quarter",
        "comments_count": 0, "comments": []}


# ---- search ----------------------------------------------------------------------------

def test_news_search_page():
    found = parsers.parse_search(raw("search_news_payrolls.html"), NOW)
    assert (found["total_count"], found["counts"], found["total_pages"]) == (1348, {"stories": 1313, "comments": 35}, 68)
    rows = found["results"]
    assert len(rows) == 20 and [r["type"] for r in rows].count("comment") == 2
    story = rows[0]
    assert story == {
        "type": "story", "id": 1435515, "title": "USD/CAD Outlook: Loonie left behind as US CPI looms",
        "link": "https://www.forexfactory.com/news/1435515-usdcad-outlook-loonie-left-behind-as-us-cpi",
        "preview": ("... To recap, US nonfarm payrolls surged by 165,000 last month, nearly three times expectations, while "
                    "unemployment ticked down to 4.1%. Average hourly earnings, which have ..."),
        "source": "forex.com", "impact": None, "author": "FOREX.com", "author_rank": story["author_rank"],
        "posted_at": "2026-11-09T22:57:01Z", "posted_ago": None, "comments_count": 4,
        "story_link": "https://www.forexfactory.com/news/1435515-usdcad-outlook-loonie-left-behind-as-us-cpi"}
    comment = next(r for r in rows if r["type"] == "comment")
    assert set(comment) == set(story)
    assert (comment["id"], comment["author"], comment["posted_at"]) == (15940389, "Guest", "2026-10-02")
    assert comment["story_link"] == "https://www.forexfactory.com/news/1429668-us-employment-data-what-to-expect-from-septembers"
    assert comment["link"].endswith("/comment/15940389#post15940389")
    high = next(r for r in rows if r["id"] == 1435201)
    assert high["impact"] == "high" and high["comments_count"] == 110
    assert "<" not in high["preview"] and "searchHighlight" not in high["preview"]     # its preview carries escaped markup


def test_search_of_one_kind_and_no_result():
    stories = parsers.parse_search(raw("search_news_stories_only.html"), NOW)
    assert (stories["total_count"], stories["counts"], stories["total_pages"]) == (1313, None, 66)
    assert {r["type"] for r in stories["results"]} == {"story"}
    comments = parsers.parse_search(raw("search_news_comments_only.html"), NOW)
    assert (comments["total_count"], comments["total_pages"], len(comments["results"])) == (35, 2, 20)
    assert parsers.parse_search(raw("search_no_result.html"), NOW) == {"total_count": 0, "counts": None, "total_pages": 0, "results": []}


def test_forum_search_pages():
    found = parsers.parse_search(raw("search_forum_fibonacci.html"), NOW)
    assert (found["total_count"], found["counts"], found["total_pages"]) == (20815, {"threads": 814, "replies": 20001}, 1041)
    post = found["results"][0]
    assert post == {"type": "post", "id": 16017145, "title": "I will code your EAs and Indicators for no charge",
                    "link": "https://www.forexfactory.com/thread/post/16017145#post16017145",
                    "preview": ("ZigZag Depth 120??? Why don't you use my ZigZagPlotPath_New_BTEv and you will see when the ZZ Flip "
                                "first occurs. So, that arrow on your chart is late, very late!"),
                    "forum": None, "author": "BestTraderEv", "author_rank": "High Impact Member (top 1%)",
                    "posted_at": "2026-11-23", "posted_ago": None, "replies_count": None, "leads": [], "last_reply": None}
    threads = parsers.parse_search(raw("search_forum_fibonacci_threads.html"), NOW)
    assert (threads["total_count"], threads["total_pages"]) == (814, 41)
    thread = threads["results"][0]
    assert set(thread) == set(post)
    assert (thread["type"], thread["id"], thread["title"]) == ("thread", 1434041, "Elliott Wave Prediction 1.01")
    assert thread["link"] == "https://www.forexfactory.com/thread/1434041-elliott-wave-prediction-101"
    assert thread["forum"] == {"id": 69, "name": "Platform Tech", "link": "https://www.forexfactory.com/forum/69-platform-tech"}
    assert (thread["author"], thread["posted_at"], thread["replies_count"]) == ("Su-Bai", "2026-10-30", 1)


# ---- forums ----------------------------------------------------------------------------

def test_forums_directory():
    forums = parsers.parse_forums(raw("forums.html"))
    assert [f["id"] for f in forums] == [137, 71, 11, 69, 74, 206, 49, 56, 158]
    assert forums[0] == {"id": 137, "name": "Interactive Trading", "slug": "interactive-trading",
                         "link": "https://www.forexfactory.com/forum/137-interactive-trading",
                         "threads_count": 696, "replies_count": 4393748}
    assert parsers.parse_forums("<html></html>") == []


def test_forum_page():
    forum = parsers.parse_forum(raw("forum_11_page_2.html"), NOW)
    assert forum["forum"] == {"id": 11, "name": "Trading Discussion", "link": "https://www.forexfactory.com/forum/11-trading-discussion",
                              "threads_count": 14988, "replies_count": 677736}
    assert forum["total_pages"] == 376 and len(forum["threads"]) == 40
    thread = forum["threads"][0]
    assert thread["id"] == 82292 and thread["title"] == "Gann Take Profit Levels"
    assert thread["link"] == "https://www.forexfactory.com/thread/82292-gann-take-profit-levels"
    assert thread["preview"].startswith("I found an interesting article at: Square of Nine in Excel")
    assert thread["replies_count"] == 52 and thread["leads"] == ["deanz", "Cyrus", "JR97"]
    assert thread["last_reply"] == {
        "id": 15988099, "author": "jvivi", "posted_at": "2026-11-04", "posted_ago": None,
        "preview": thread["last_reply"]["preview"], "link": "https://www.forexfactory.com/thread/post/15988099#post15988099"}
    assert thread["last_reply"]["preview"].startswith("Hi Someone asked/ requested me")
    unanswered = [t for t in forum["threads"] if t["last_reply"] is None]
    assert [t["id"] for t in unanswered] == [1433685, 1428440, 1419117]
    assert unanswered[0]["replies_count"] == 0 and unanswered[0]["started_at"] == "2026-10-28"


def test_forum_page_with_recent_replies_and_past_the_end():
    small = parsers.parse_forum(raw("forum_206_one_page.html"), NOW)
    assert small["forum"]["id"] == 206 and len(small["threads"]) == 12
    recent = small["threads"][0]["last_reply"]
    assert (recent["author"], recent["posted_at"], recent["posted_ago"]) == ("sampat", None, "9 hr ago")
    past = parsers.parse_forum(raw("forum_11_past_end.html"), NOW)
    assert past["forum"]["id"] == 11 and past["threads"] == []          # a page past the end holds no rows


def test_thread_page():
    thread = parsers.parse_thread(raw("thread_1392238_page_1.html"), NOW)
    similar = thread["thread"].pop("similar_threads")
    assert thread["thread"] == {
        "id": 1392238, "title": "4 hour timeframe 100 pip trader",
        "link": "https://www.forexfactory.com/thread/1392238-4-hour-timeframe-100-pip-trader",
        "forum": {"id": 71, "name": "Trading Systems", "link": "https://www.forexfactory.com/forum/71-trading-systems"}}
    assert len(similar) == 5 and similar[0] == {
        "id": 1238190, "title": "4 hour strategy (the nausbot - 4 hour trader)",
        "link": "https://www.forexfactory.com/thread/1238190-4-hour-strategy-the-nausbot-4-hour", "replies_count": 25}
    assert (thread["served_page"], thread["total_pages"], len(thread["posts"])) == (1, 2, 20)
    first = thread["posts"][0]
    assert (first["id"], first["number"], first["posted_at"], first["posted_ago"]) == (15645480, 1, "2026-04-06T19:52:00Z", None)
    assert first["link"] == "https://www.forexfactory.com/thread/post/15645480#post15645480"
    assert first["author"] == {"username": "jamesagnew", "link": "https://www.forexfactory.com/jamesagnew", "avatar": None,
                               "rank": "Medium Impact Member (top 3%)", "status": "Trader", "joined": "2016-01",
                               "posts_count": 893}
    assert first["text"].startswith("hi\n\ni will share with you all a method that gives 100 pip trades")
    assert first["attachments"] == [
        {"name": "100 pip example.jpg", "type": "image", "link": "https://www.forexfactory.com/attachment/image/5178704?d=1775505109",
         "size": "35 KB", "downloads_count": None},
        {"name": "SuperTrend_james.mq4", "type": "file", "link": "https://www.forexfactory.com/attachment/file/5178699?d=1775504545",
         "size": "9 KB", "downloads_count": 443},
        {"name": "4 hour 100 pip scalper all majors.tpl", "type": "file",
         "link": "https://www.forexfactory.com/attachment/file/5178701?d=1775504583", "size": "1 KB", "downloads_count": 387}]
    second = thread["posts"][1]
    assert (second["number"], second["likes_count"], second["dislikes_count"]) == (2, 0, 1)
    assert [p["number"] for p in thread["posts"] if p["is_edited"]] == [3, 19]
    assert any(p["signature"] == "I might be wrong , I have been wrong before" for p in thread["posts"])
    # "Apr 6, 2026 8:26pm | Edited 9:34pm": posted then, edited the same day
    edited = thread["posts"][2]
    assert (edited["posted_at"], edited["edited_at"]) == ("2026-04-06T20:26:00Z", "2026-04-06T21:34:00Z")
    assert (first["is_edited"], first["edited_at"], first["quotes"]) == (False, None, [])


def test_thread_post_quotes_are_cut_out_of_its_text():
    posts = {p["number"]: p for p in parsers.parse_thread(raw("thread_1392238_page_1.html"), NOW)["posts"]}
    reply = posts[7]
    assert reply["text"].startswith("You should ignore James. His the biggest strategy hopper in FF.")
    assert reply["quotes"] == [{"post_id": 16004436, "author": "Ajmalkhaksar", "text": "{quote} what should we do know sell or buy",
                                "link": "https://www.forexfactory.com/thread/post/16004436#post16004436"}]
    for post in posts.values():                 # the quote's header and the hidden buttons are no longer in a text
        assert not any(word in (post["text"] or "") for word in ("Quoting ", "Disliked", "Ignored"))


def test_thread_post_attachments_inside_its_text():
    posts = {p["number"]: p for p in parsers.parse_thread(raw("thread_1392238_page_2.html"), NOW)["posts"]}
    inline = posts[21]
    assert inline["text"] == "RSI:\nhttps://www.forexfactory.com/thread/...3#post15491483"
    assert [(a["name"], a["type"], a["size"], a["downloads_count"]) for a in inline["attachments"]] == [
        ("893.png", "image", "44 KB", None), ("894.png", "image", "55 KB", None), ("SuperTrend-Cyril Dumas.ex4", "file", "44 KB", 40)]
    assert posts[22]["quotes"][0]["author"] == "ThaoAnh" and len(posts[22]["attachments"]) == 5
    assert "Attached" not in (posts[22]["text"] or "")


def test_thread_last_page_and_a_page_past_the_end():
    last = parsers.parse_thread(raw("thread_1392238_page_2.html"), NOW)
    assert (last["served_page"], last["total_pages"]) == (2, 2)
    assert [p["number"] for p in last["posts"]] == [21, 22, 23, 24]
    assert (last["posts"][-1]["posted_at"], last["posts"][-1]["posted_ago"]) == ("2026-11-25T23:08:00Z", "10 hr ago")
    # page 99 of a two-page thread: the site serves page 2 again, and the title says so
    past = parsers.parse_thread(raw("thread_1392238_past_end.html"), NOW)
    assert past["served_page"] == 2 and [p["number"] for p in past["posts"]] == [21, 22, 23, 24]
    single = parsers.parse_thread(raw("thread_one_post_1438434.html"), NOW)
    assert (single["thread"]["id"], single["served_page"], single["total_pages"], len(single["posts"])) == (1438434, 1, 1, 1)
    assert single["posts"][0]["posted_at"] == "2026-11-24T15:58:00Z"


def test_threads_block():
    rows = parsers.parse_threads_block(block("threads_block_hot.xml"), NOW)
    assert len(rows) == 24 and {r["type"] for r in rows} == {"thread"}
    row = rows[0]
    assert (row["id"], row["title"]) == (1436710, "Waves + RSI 7/20/100: 13 years of chart reading in one method")
    assert row["forum"]["id"] == 71 and row["author"] == "oskix" and row["replies_count"] == 19 and row["leads"] == ["oskix"]
    assert row["last_reply"] == {"id": 16021639, "author": "oskix", "posted_at": None, "posted_ago": "2 hr ago",
                                 "link": "https://www.forexfactory.com/thread/post/16021639#post16021639"}
    new = next(r for r in rows if r["replies_count"] == 0)
    assert new["last_reply"] is None and new["posted_ago"] is not None        # "<who> started 3 hr ago"
    posts = parsers.parse_threads_block(block("threads_block_posts_latest.xml"), NOW)
    assert len(posts) == 45 and {r["type"] for r in posts} == {"post"} and set(posts[0]) == set(row)
    assert posts[0]["id"] == 16021770 and posts[0]["title"] == "EURUSD & GOLD" and posts[0]["author"] == "Gelubrin"
    assert posts[0]["preview"] is None                                         # the post is a picture: only its label was there


# ---- trades ----------------------------------------------------------------------------

def test_trades_feed():
    trades = parsers.parse_trades_feed(block("trades_feed_all.xml"))
    assert len(trades) == 120 and sum(1 for t in trades if t["fills"]) == 42
    single = next(t for t in trades if t["id"] == "flexActivity_276096_55362219_1795685550")
    assert single == {
        "id": "flexActivity_276096_55362219_1795685550", "instrument": "NZD/USD", "side": "buy", "price": 0.5483,
        "is_price_approximate": False, "action": "Closed Short", "time": "2026-11-26T09:32:30Z",
        "trader": {"username": "LKTrader", "link": "https://www.forexfactory.com/lktrader", "avatar": None},
        "return_percent": 0, "pips": 0, "is_open": False, "explorer_id": 276096, "ticket": 55362219,
        "link": "https://www.forexfactory.com/lktrader#acct.42-tab.list-ticket.55362219", "fills": []}
    scaled = next(t for t in trades if t["id"] == "flexActivity_278508_2807702057_1795685426")
    assert (scaled["instrument"], scaled["side"], scaled["price"], scaled["is_price_approximate"]) == ("Gold/USD", "sell", 3572.9, True)
    assert scaled["action"] == "Scaled Out" and scaled["ticket"] is None and scaled["link"] is None
    assert [f["ticket"] for f in scaled["fills"]] == [2807702057, 2807702058, 2807712892, 2807712891]
    assert scaled["fills"][0] == {"action": "Closed Long", "price": 3572.95, "ticket": 2807702057,
                                  "link": "https://www.forexfactory.com/vimalalgosys#acct.83-tab.list-ticket.2807702057",
                                  "return_percent": 0, "pips": None}
    opened = next(t for t in trades if t["id"] == "flexActivity_267423_136510748_1795685625")
    assert opened["action"] == "Opened Short" and opened["is_open"] is True and opened["pips"] is None
    assert all(set(t) == set(single) for t in trades)
    assert parsers.parse_trades_feed("<div></div>") == []


def test_leaderboard():
    title, rows = parsers.parse_leaderboard(block("trades_leaderboard_month_live.xml"))
    assert title == "November Leaderboard / Live Accounts" and len(rows) == 99
    assert rows[0] == {"rank": 1, "account": {"id": 273724, "name": "Principal", "number": 61,
                                              "link": "https://www.forexfactory.com/yolanosv#acct.61"},
                       "return_percent": 6004.1, "is_open": False,
                       "trader": {"username": "yolanosv", "link": "https://www.forexfactory.com/yolanosv", "avatar": None}}
    assert [r["rank"] for r in rows[:5]] == [1, 2, 3, 4, 5] and rows[3]["is_open"] is True
    assert all(r["return_percent"] is not None and r["account"]["id"] for r in rows)


def test_positions():
    positions = parsers.parse_positions(block("trades_positions.xml"))
    assert len(positions) == 8
    assert positions[0] == {"instrument": "Gold/USD", "symbol": "XAUUSD", "link": "https://www.forexfactory.com/market/goldusd",
                            "traders": {"long_count": 95, "short_count": 77, "long_percent": 55, "short_percent": 45},
                            "lots": None}             # "Lots not available for this instrument."
    assert positions[1]["lots"] == {"long": 53.4, "short": 24.8, "long_percent": 68, "short_percent": 32}
    assert positions[1]["instrument"] == "EUR/USD"


# ---- traders ---------------------------------------------------------------------------

def test_member_with_an_account():
    member = parsers.parse_member(raw("trader_yolanosv.html"))
    assert (member["username"], member["link"]) == ("yolanosv", "https://www.forexfactory.com/yolanosv")
    assert member["rank"] == "High Impact Member (top 1%)" and member["status"] == "Trader"
    assert (member["last_online_ago"], member["is_invisible"], member["joined"]) == ("36 hr ago", False, "2025-05")
    assert member["trading_from"] == "Colombia" and member["real_name"] is None and member["subscribers_count"] == 298
    assert len(member["accounts"]) == 1
    account = member["accounts"][0]
    assert (account["id"], account["number"], account["name"], account["type"]) == (273724, 61, "Principal", "Brokerage Account")
    assert account["masked_account_number"] == "XXXXXX61" and account["last_sync_ago"] == "7 min ago"
    assert [s["period"] for s in account["statistics"]] == ["today", "this_week", "this_month", "this_year", "all_time"]
    # equity, unrealized and profit carry a lock: private
    assert account["statistics"][2] == {"period": "this_month", "equity": None, "unrealized": None, "return_percent": 6004.1,
                                        "profit": None, "pips": 0}
    assert account["statistics"][4]["pips"] == -70


def test_member_without_an_account_and_not_found():
    member = parsers.parse_member(raw("trader_tudorioan.html"))
    assert member["username"] == "TudorIoan" and member["accounts"] == [] and member["is_invisible"] is True
    assert member["avatar"] == "https://assets.faireconomy.media/nfs/customavatars/thumbs/big/avatar438701_6.gif"
    assert (member["real_name"], member["trading_from"]) == ("Tudor", "Bucharest, Romania")
    assert member["trading_styles"] == "Automated Systems, Technical Analyst" and member["markets_traded"] == "Equities, Forex"
    assert (member["subscribers_count"], member["buddies_count"], member["joined"]) == (264, 59, "2015-12")
    assert len(member["subscribers"]) == 40 and member["subscribers"][:2] == ["HydraCapital", "LordShandows"]      # the 40 the page shows
    assert member["buddies"][:2] == ["7thTorch", "RossEdwards"] and member["ignored_count"] == 251
    assert parsers.parse_member(raw("trader_not_found.html"))["username"] is None


def test_explorer_overview():
    overview = parsers.parse_explorer_overview(load("explorer_overview_273724.json")["html"])
    assert overview["broker"] == {"name": "Hantec", "link": "https://www.hantecmarkets.com/"}
    assert overview["account_type"] == "live"
    assert (overview["balance"], overview["unrealized"], overview["equity"]) == (None, None, None)      # "Viewing Restricted"
    assert overview["performance"][2] == {"period": "this_month", "return_percent": 6004.1, "profit": None, "pips": None,
                                          "entries_count": 235, "exits_count": 235, "lots": None}
    assert overview["performance"][4]["pips"] == -70 and overview["performance"][0]["period"] == "today"
    assert len(overview["latest_closed_trades"]) == 5
    assert overview["latest_closed_trades"][0] == {
        "instrument": "Gold/USD", "side": "sell", "open_price": 3576.95, "close_price": 3589.51, "closed_ago": "5 hr ago",
        "closed_on": None, "lots": None, "return_percent": -1.2, "profit": None, "pips": None}
    assert parsers.parse_explorer_overview("")["performance"] == []


# ---- market data -----------------------------------------------------------------------

def test_instrument_list():
    instruments = [parsers.parse_instrument(row) for row in load("instrument_list.json")["data"]]
    assert len(instruments) == 95
    by_name = {i["name"]: i for i in instruments}
    assert by_name["EUR/USD"] == {
        "id": 7, "name": "EUR/USD", "symbol": "EURUSD", "title": "Euro / US Dollar",
        "link": "https://www.forexfactory.com/market/eurusd", "asset_class": "forex", "decimals": 4, "quote_symbol": "$",
        "unit": None, "keywords": ["fiber", "eu", "euro"], "popularity_rank": 1, "history_starts_on": None,
        "is_in_holiday": False, "next_holiday_at": "2026-11-27T22:00:00Z"}
    assert by_name["Gold/USD"]["symbol"] == "GOLDUSD" and by_name["Gold/USD"]["unit"] == "ozt"
    assert by_name["Gold/USD"]["history_starts_on"] == "1996-08-01"
    assert {i["asset_class"] for i in instruments} == {"forex", "crypto", "energy", "metal", "equities"}


def test_quotes():
    quotes = [parsers.parse_quote(row) for row in load("quotes_eurusd_gold.json")["data"]]
    eurusd, gold = quotes
    assert (eurusd["name"], eurusd["symbol"], eurusd["bid"], eurusd["ask"], eurusd["price"]) == ("EUR/USD", "EURUSD", 1.09786, 1.09789, 1.097875)
    assert eurusd["updated_at"] == "2026-11-26T09:34:20Z"
    assert [w["window"] for w in eurusd["windows"]] == ["M5", "M10", "M15", "M20", "M25", "M30", "H1", "H2", "H3", "H4", "H5",
                                                        "H6", "H12", "D1", "D2"]
    assert eurusd["windows"][0] == {"window": "M5", "open": 1.09786, "high": 1.09796, "low": 1.09783, "change": 1.5e-05,
                                    "change_percent": 0.0014, "average_spread_pips": 0.7}
    assert len(eurusd["broker_quotes"]) == 81 and sum(b["is_live"] for b in eurusd["broker_quotes"]) == 39
    stale = eurusd["broker_quotes"][0]
    assert stale == {"source": "ACY", "bid": 1.08762, "ask": 1.08765, "updated_at": "2024-11-01T04:05:17Z", "is_live": False}
    assert (gold["bid"], gold["ask"], gold["price"]) == (3574.35525, 3574.53025, 3574.44275)       # no float noise
    assert parsers.parse_quote({})["price"] is None


def test_bars():
    bars = parsers.parse_bars(load("bars_eurusd_h1.json"))
    assert len(bars) == 5
    assert bars[0] == {"time": "2026-11-26T09:00:00Z", "open": 1.09697, "high": 1.09817, "low": 1.09677, "close": 1.09786}
    assert [b["time"] for b in bars] == sorted((b["time"] for b in bars), reverse=True)
    assert parsers.parse_bars(load("bars_before_history.json")) == []


# ---- brokers ---------------------------------------------------------------------------

def test_brokers_of_a_country():
    guide = parsers.parse_brokers(raw("brokers_united_states.html"))
    assert guide["country"] == {"code": "US", "name": "United States", "slug": "united-states",
                                "link": "https://www.forexfactory.com/brokers/united-states"}
    assert guide["is_sanctioned_country"] is False
    assert [(b["name"], b["company"], b["placement"]) for b in guide["brokers"]] == [
        ("OANDA", "OANDA Corporation", "featured"), ("FOREX.com", "GAIN Capital Group LLC", "featured"),
        ("tastyfx", "tastyfx, LLC", "featured")]
    oanda = guide["brokers"][0]
    assert (oanda["id"], oanda["slug"], oanda["founded"], oanda["ceo"]) == (1299, "oanda-corporation", 2003, "Gavin Bambury")
    assert oanda["link"] == "https://www.forexfactory.com/brokers/profile/oanda-corporation"
    assert oanda["headquarters"] == {"city": "New York", "country": "United States"}
    assert oanda["employees_count"] == 500 and oanda["is_employees_count_approximate"] is True
    assert oanda["regulators"][0] == {"code": "NFA", "name": "United States National Futures Association",
                                      "link": "http://www.nfa.futures.org/basicnet/Details.aspx?entityid=tDw0VT6Nt%2F8%3D&rn=Y"}
    assert (oanda["website"], oanda["email"], oanda["phone"]) == ("https://www.oanda.com/us-en/", "frontdesk@oanda.com", "12128587690")
    assert [s["name"] for s in oanda["social"]] == ["Facebook", "Instagram", "LinkedIn", "X", "YouTube"]
    assert oanda["platforms"][0] == {"name": "MT4", "link": "https://www.oanda.com/us-en/trading/platforms/metatrader-4/"}
    assert (oanda["max_leverage"], oanda["minimum_trade"], oanda["fifo"], oanda["pairs_count"]) == (50, "1 unit", "yes", 68)
    assert oanda["deposit_options"] == ["ACH deposit", "bank wire", "debit card"]
    assert oanda["base_currencies"] == ["EUR", "HKD", "SGD", "USD"] and oanda["markets"] == ["crypto"]
    assert oanda["languages"] == ["Chinese", "English", "French", "Italian", "Spanish"]
    assert oanda["min_deposit"] == {"amount": 0, "currency": None} and oanda["trade_explorers_count"] == 534
    assert oanda["notes"][1] == {"about": "Max Lev", "note": "Varies by pair S1.",
                                 "sources": ["https://www.oanda.com/us-en/legal/margin-rates/"]}
    assert all(set(b) == set(oanda) for b in guide["brokers"])


def test_broker_links_lose_tracking_and_ad_redirects():
    guide = parsers.parse_brokers(raw("brokers_united_states.html"))
    forex_com, tastyfx = guide["brokers"][1], guide["brokers"][2]
    assert forex_com["website"] == "https://www.forex.com/us/"                # utm_source / utm_medium dropped
    assert all("utm_" not in (link["link"] or "") for link in forex_com["platforms"])
    # tastyfx's links all lead through an ad server: the website is read from the name the guide prints
    assert tastyfx["website"] == "https://tastyfx.com"
    assert {link["link"] for link in tastyfx["platforms"]} == {None}
    assert forex_com["other_names"] == ["Gain Capital", "GainCapital"] and forex_com["min_deposit"] == {"amount": 100, "currency": "USD"}


def test_broker_profile():
    broker = parsers.parse_broker_profile(raw("broker_gain_capital_group_llc.html"))
    assert (broker["id"], broker["name"], broker["company"]) == (1245, "FOREX.com", "GAIN Capital Group LLC")
    assert broker["headquarters"] == {"city": "Warren", "country": "United States"} and broker["ceo"] == "Philip Smith"
    assert (broker["employees_count"], broker["languages_note"], broker["minimum_trade"]) == (5400, "11 languages", "1 micro lot")
    assert broker["website"] == "https://www.forex.com/us/" and broker["email"] == "support@forex.com"
    assert parsers._one_line("90 days<br/>of inactivity") == "90 days of inactivity"
    assert parsers._one_line("Philip\nSmith") == "Philip Smith" and parsers._one_line("") is None
    assert parsers.parse_broker_profile(raw("brokers_united_states.html")) is None     # a country page holds no profile
    assert parsers.parse_broker_profile("<html></html>") is None
    assert parsers.parse_brokers("<html></html>")["brokers"] == []
