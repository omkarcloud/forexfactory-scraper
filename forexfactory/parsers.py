"""Raw JSON / HTML -> clean dicts for every /forexfactory/* endpoint. Pure
functions, no I/O.

What the site sends (fixtures/ captured 2026-11-26 through fetch.py, so
every page was read with the clock set to UTC):

  * the calendar's JSON (apply-settings, details, graph, search) and the
    state object its pages carry (`days: [...]`, window.calendarSoloState)
  * the news block's JSON; a story is a server-rendered page, its
    comments one HTML block inside JSON
  * forum, thread, search and member pages: server-rendered HTML
  * "flex" blocks (trades feed, leaderboard, positions, forum threads): an
    HTML block, tables or `flexposts` lists
  * the market data API's JSON
  * the broker guide: one JSON object in an attribute of <broker-guide>

Value conventions:
  * a calendar value stays as printed ("1.4%", "189K", "<0.10%", "5|4")
    and gets a number beside it (`..._value`: 1.4, 189000, 0.1, null) with
    the K / M / B / T letter applied
  * times are ISO in UTC ("2026-11-22T21:45:00Z"). A time the site writes
    only as "37 hr ago" stays as written in an `..._ago` field. A recent
    post reads "Nov 25, 9:01am (20 hr ago)" with no year: the year is the
    latest one that does not put the time in the future
  * text is plain: tags removed, entities decoded (the site writes
    windows-1252 characters as &#x92;, which html.unescape maps), an emoji
    picture becomes its character, a trailing ";" of a calendar note dropped
  * a value the member keeps private (a lock icon) is null
  * keys are snake_case, `link` not `url`, booleans read as questions
"""
import html as htmllib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup

from forexfactory import refs
from scraper_utils.dates import epoch_utc, iso_date
from scraper_utils.pages import assigned_json
from scraper_utils.text import clean, html_to_text
from scraper_utils.values import as_dict, as_list, first_int, num, to_int

SEARCH_PAGE_SIZE = 20
FORUM_PAGE_SIZE = 40
THREAD_PAGE_SIZE = 20
MAX_SEARCH_RESULTS = 30000          # the site's own cap ("30,000 Results")

_SCALES = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
_VALUE_RE = re.compile(r"^[<>]?\s*(-?\d[\d,]*\.?\d*)\s*([KMBT]?)\s*%?$")
_BETTER_WORSE = {1: "better", 2: "worse"}
_IMPACT_BY_COLOR = {"red": "high", "ora": "medium", "yel": "low", "gra": "holiday"}
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
# the comma may stand apart: the site wraps the year in its own <span> ("Nov 4" + ", 2026")
_STAMP_RE = re.compile(r"\b([A-Z][a-z]{2})[a-z]* (\d{1,2})(?:\s*,\s*(\d{4}))?\s*,?\s+(\d{1,2}):(\d{2})\s*([ap]m)\b")
_DAY_RE = re.compile(r"\b([A-Z][a-z]{2})[a-z]* (\d{1,2})\s*,\s*(\d{4})\b")
_AGO_RE = re.compile(r"((?:[<~]\s*)?\d+\s*(?:min|hr|day|wk|mo|yr)s?(?:\s+\d+\s*(?:min|hr)s?)?\s+ago|just now)", re.I)
_LOCK = "icon--lock"
_C1_ENTITY_RE = re.compile(r"&#(?:[xX]([89][0-9a-fA-F])|(1[2-5][0-9]));")


# ---- small helpers ---------------------------------------------------------------------

def _c1(match):
    code = int(match.group(1), 16) if match.group(1) else int(match.group(2))
    return bytes([code]).decode("cp1252", "ignore") if 128 <= code <= 159 else match.group(0)


def _soup(markup):
    """Parsed HTML. The site writes windows-1252 punctuation as numeric
    references (&#x92; for an apostrophe); an HTML parser reads those as
    control characters, so they are turned into the characters first."""
    return BeautifulSoup(_C1_ENTITY_RE.sub(_c1, markup or ""), "lxml")


def _txt(node):
    """A node's text with whitespace collapsed; None when empty."""
    if node is None:
        return None
    text = clean(node.get_text(" ", strip=True))
    return re.sub(r"\s+,", ",", text) if text else text


def _attr(node, name):
    value = node.get(name) if node is not None else None
    return clean(value) if isinstance(value, str) else None


def _plain(fragment):
    """An HTML fragment (or text with entities) -> one line of plain text."""
    if fragment is None:
        return None
    if "<" not in str(fragment):
        return clean(fragment)
    return _txt(_soup(str(fragment)))


def _note(fragment):
    """A calendar note: plain text without the ";" the site ends each with."""
    text = _plain(fragment)
    return (text.rstrip(";").strip() or None) if text else None


def _number(value):
    """A whole float as an int (384.0 -> 384); others as they are."""
    if value is None:
        return None
    return int(value) if float(value).is_integer() else value


def value_number(text):
    """A calendar value as a number: '1.4%' -> 1.4, '189K' -> 189000,
    '-12.5B' -> -12500000000, '<0.10%' -> 0.1. A value that is not one
    number ('5|4', '1-0-8', '') -> None."""
    match = _VALUE_RE.match(clean(text) or "")
    if not match:
        return None
    number = num(match.group(1))
    if number is None:
        return None
    return _number(round(number * _SCALES.get(match.group(2), 1), 6))


def percent(text):
    """'6,004.1%' / '-0.1%' -> 6004.1 / -0.1; 'na', a lock and '' -> None."""
    text = clean(text) or ""
    match = re.match(r"^(-?\d[\d,]*\.?\d*)\s*%", text)
    return _number(num(match.group(1))) if match else None


def _amount(text):
    """'3,594.3' / '-54' -> a number; 'na' and '' -> None."""
    match = re.match(r"^~?\s*(-?\d[\d,]*\.?\d*)$", clean(text) or "")
    return _number(num(match.group(1))) if match else None


def _count(text):
    """'4,393,748 Replies' -> 4393748; None when the text has no number."""
    return first_int(text) if text and re.search(r"\d", str(text)) else None


def _now(now):
    return now or datetime.now(timezone.utc)


def _stamp(text, now=None):
    """The clock time the site prints, read as UTC: 'Apr 6, 2026 7:52pm' ->
    '2026-04-06T19:52:00Z'. 'Nov 25, 9:01am (20 hr ago)' has no year: the
    latest year that keeps it out of the future. None when there is none."""
    match = _STAMP_RE.search(text or "")
    if not match:
        return None
    month = _MONTHS.get(match.group(1).lower())
    if not month:
        return None
    hour = int(match.group(4)) % 12 + (12 if match.group(6) == "pm" else 0)
    now = _now(now)
    try:
        if match.group(3):
            moment = datetime(int(match.group(3)), month, int(match.group(2)), hour, int(match.group(5)), tzinfo=timezone.utc)
        else:
            moment = datetime(now.year, month, int(match.group(2)), hour, int(match.group(5)), tzinfo=timezone.utc)
            if moment > now + timedelta(days=1):
                moment = moment.replace(year=now.year - 1)
    except ValueError:
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(text):
    """'Added at 5:14am' -> '05:14' (the page's clock, UTC); None when there is none."""
    match = re.search(r"\b(\d{1,2}):(\d{2})\s*([ap]m)\b", text or "")
    if not match:
        return None
    return f"{int(match.group(1)) % 12 + (12 if match.group(3) == 'pm' else 0):02d}:{match.group(2)}"


def _day(text):
    """'Submitted Nov 9, 2026' -> '2026-11-09'; None when it holds no date."""
    match = _DAY_RE.search(text or "")
    return iso_date(f"{match.group(1)} {match.group(2)}, {match.group(3)}") if match else None


def _ago(text):
    """'Gelubrin replied 15 min ago' -> '15 min ago'; None when there is none."""
    match = _AGO_RE.search(text or "")
    return clean(match.group(1)) if match else None


def _when(text, now=None):
    """What the site prints for a moment -> (ISO time or date, the "ago" text)."""
    return _stamp(text, now) or _day(text), _ago(text)


def _rank(node):
    """A member's rank badge ('High Impact Member (top 1%)'), or None."""
    badge = node.select_one(".mirs__icon") if node is not None else None
    return _attr(badge, "title")


def _avatar(node):
    image = node.select_one(".usernamedisplay__avatar img") if node is not None else None
    return refs.absolute(_attr(image, "src"))


def _user(node, with_rank=True):
    """The member a `usernamedisplay` block names -> {username, link,
    avatar, rank}. with_rank=False for the blocks that never print the
    rank badge (the trades feed, the leaderboard)."""
    if node is None:
        return None
    name = _txt(node.select_one(".usernamedisplay__username"))
    anchor = node.select_one("a[href]")
    href = _attr(anchor, "href")
    profile = href if href and re.match(r"^[A-Za-z0-9._#-]+$", href) else None
    if not name and not profile:
        return None
    user = {"username": name, "link": refs.member_link(profile), "avatar": _avatar(node)}
    if with_rank:
        user["rank"] = _rank(node)
    return user


def _emoji(node):
    """Replace the site's emoji pictures with their characters, in place."""
    for image in node.select("img.emoji"):
        codes = re.search(r"/([0-9a-f]{4,6}(?:-[0-9a-f]{4,6})*)\.png", image.get("src") or "")
        try:
            image.replace_with("".join(chr(int(code, 16)) for code in codes.group(1).split("-")) if codes else "")
        except ValueError:
            image.replace_with("")


def _message(node):
    """A post or comment body -> readable plain text (line breaks kept)."""
    if node is None:
        return None
    _emoji(node)
    return html_to_text(node.decode_contents())


def _likes(node):
    """The like / dislike counts of a post's <like-controls>."""
    control = node.select_one("like-controls") if node is not None else None
    if control is None:
        return None, None
    return to_int(control.get(":likes")), to_int(control.get(":dislikes"))


def _max_page(markup, pattern=r"[?&;]page=(\d+)"):
    numbers = [int(n) for n in re.findall(pattern, markup or "")]
    return max(numbers) if numbers else 1


_AD_HOSTS = ("doubleclick.net", "googleadservices.com", "googlesyndication.com")


def _is_ad_link(link):
    host = (urlparse(link).hostname or "").lower() if isinstance(link, str) else ""
    return any(host == h or host.endswith("." + h) for h in _AD_HOSTS)


def _without_tracking(link):
    """A link without its utm_* parameters; None for none and for a link
    that only leads through an ad server's click counter."""
    if not link or not isinstance(link, str) or _is_ad_link(link):
        return None
    parsed = urlparse(link.strip())
    if not parsed.scheme.startswith("http"):
        return link.strip() or None
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    return urlunparse(parsed._replace(query=urlencode(query)))


# ---- the calendar ----------------------------------------------------------------------

def _local(stamp, zone):
    from zoneinfo import ZoneInfo
    try:
        return datetime.fromtimestamp(stamp, ZoneInfo(zone or refs.DEFAULT_TIME_ZONE))
    except Exception:
        return datetime.fromtimestamp(stamp, timezone.utc)


def _values(raw):
    out = {}
    for key, source in (("actual", "actual"), ("forecast", "forecast"), ("previous", "previous"),
                        ("revised_previous", "revision")):
        text = clean(raw.get(source))
        out[key] = text
        out[key + "_value"] = value_number(text)
    out["actual_vs_forecast"] = _BETTER_WORSE.get(to_int(raw.get("actualBetterWorse")))
    out["revision_vs_previous"] = _BETTER_WORSE.get(to_int(raw.get("revisionBetterWorse")))
    return out


def parse_event(raw, zone=None):
    """One calendar row. `zone` is the time zone the calendar was asked in:
    `date` and `time` are in it, `datetime` is UTC. An event without a
    clock time (All Day, Tentative, Day 2) has `time` and `datetime` null
    and says which in `time_label`; an all-day event's date is its own
    calendar date whatever the zone (the site keeps it at 00:00 UTC)."""
    raw = as_dict(raw)
    stamp = to_int(raw.get("dateline"))
    label = clean(raw.get("timeLabel"))
    masked = bool(raw.get("timeMasked"))
    all_day = masked and (label or "").lower() == "all day"
    local = _local(stamp, "Etc/UTC" if all_day else zone) if stamp else None
    series = refs.series_id(raw.get("soloUrl")) or to_int(raw.get("ebaseId"))
    return {
        "id": to_int(raw.get("id")),
        "name": clean(raw.get("name")),
        "full_name": clean(raw.get("prefixedName")),
        "link": refs.absolute(raw.get("url")),
        "currency": clean(raw.get("currency")),
        "country": clean(raw.get("country")),
        "impact": clean(raw.get("impactName")),
        "date": local.strftime("%Y-%m-%d") if local else None,
        "time": local.strftime("%H:%M") if local and not masked else None,
        "datetime": epoch_utc(stamp) if not masked else None,
        "time_label": label if masked else None,
        "is_all_day": all_day,
        "is_tentative": masked and (label or "").lower() == "tentative",
        **_values(raw),
        "has_history": bool(raw.get("hasGraph")),
        "has_linked_threads": bool(raw.get("hasLinkedThreads")),
        "notice": _note(raw.get("notice")),
        "series": {"id": series, "link": refs.absolute(raw.get("soloUrl")) or f"{refs.SITE}/calendar/{series}"} if series else None,
    }


def calendar_days(payload):
    """The `days` of a calendar answer, or of a calendar page's state."""
    if isinstance(payload, str):
        match = re.search(r"\bdays:\s*(\[.*?\]),[ \t]*\r?\n", payload, re.S)
        try:
            return as_list(json.loads(match.group(1))) if match else []
        except ValueError:
            return []
    return as_list(as_dict(payload).get("days"))


def _starts_day(stamp, zone):
    """Whether `stamp` is the first second of a day in `zone`."""
    return _local(stamp - 1, zone).date() != _local(stamp, zone).date()


def calendar_zone_matches(payload, zone):
    """Whether the site read the calendar in `zone`: each day it answers
    starts with that zone's day. (A zone it does not know is ignored
    and the visitor's own is used, which would shift every day.) A day
    starts at midnight, or at 01:00 on the day a zone's clocks skip midnight
    (America/Santiago, Africa/Cairo), so the test is the day's first second:
    the second before it is the day before.

    A range that starts on the day a zone's clocks go back is stamped one
    hour short of the next midnight by the site, its events at their right
    times (2026-11-01 in America/New_York: 23:00 EST; Europe/London's
    2026-10-25 and Australia/Sydney's 2026-04-05 the same, 2026-11-26), so
    on such a day a stamp an hour before a day's start passes too."""
    days = calendar_days(payload)
    if not days:
        return True
    stamp = to_int(days[0].get("dateline"))
    if not stamp or _starts_day(stamp, zone):
        return True
    falls_back = _local(stamp - 86400, zone).utcoffset() > _local(stamp + 86400, zone).utcoffset()
    return falls_back and _starts_day(stamp + 3600, zone)


def parse_calendar(payload, zone=None):
    """A calendar answer -> {date_from, date_to, events}, in time order."""
    settings = as_dict(as_dict(payload).get("settings"))
    events = [parse_event(event, zone) for day in calendar_days(payload) for event in as_list(as_dict(day).get("events"))]
    return {
        "date_from": iso_date(settings.get("begin_date")),
        "date_to": iso_date(settings.get("end_date")),
        "events": events,
    }


def parse_event_row(page, event_id, zone=None):
    """The row of one event out of a calendar page's state; None when the
    page does not hold it."""
    for day in calendar_days(page):
        for event in as_list(as_dict(day).get("events")):
            if to_int(as_dict(event).get("id")) == to_int(event_id):
                return parse_event(event, zone)
    return None


_SPEC_KEYS = {"description": "description", "measures": "measures", "usual effect": "usual_effect",
              "frequency": "frequency", "ff notes": "notes", "why traders care": "why_traders_care",
              "also called": "also_called", "acro expand": "acronyms", "speaker": "speaker",
              "derived via": "derived_via", "ff notice": "notice"}


def _release(raw):
    """One row of the details' recent releases."""
    raw = as_dict(raw)
    return {
        "id": to_int(raw.get("event_id")),
        "date": iso_date(raw.get("date")),
        "link": refs.absolute(raw.get("url")),
        "impact": clean(raw.get("impact")),
        **_values(raw),
        "description": _note(raw.get("description")),
    }


def parse_event_details(data):
    """What the calendar shows under an opened row: the notes about the
    event (its source, what it measures, the usual effect ...), the five
    releases before it, the stories and threads linked to it."""
    data = as_dict(data)
    out = {"source": None, "description": None, "measures": None, "usual_effect": None, "frequency": None,
           "speaker": None, "next_release": None, "notes": None, "why_traders_care": None, "also_called": None,
           "acronyms": None, "derived_via": None, "notice": None, "other_details": []}
    for spec in as_list(data.get("specs")):
        spec = as_dict(spec)
        title = _plain(spec.get("title")) or ""
        key = title.lower()
        body = spec.get("html")
        if key == "source":
            links = [refs.absolute(a.get("href")) for a in _soup(body).select("a[href]")]
            name = _txt(_soup(body).select_one("a")) or _note(re.sub(r"\(.*?\)", "", _plain(body) or ""))
            out["source"] = {"name": name, "link": links[0] if links else None,
                             "latest_release_link": links[1] if len(links) > 1 else None}
        elif key == "next release":
            anchor = _soup(body).select_one("a[href]")
            href = _attr(anchor, "href")
            match = re.search(r"detail=(\d+)", href or "")
            out["next_release"] = {"date": iso_date(_plain(body)), "event_id": int(match.group(1)) if match else None,
                                   "link": refs.absolute(href)}
        elif key in _SPEC_KEYS:
            out[_SPEC_KEYS[key]] = _note(body)
        elif title:
            out["other_details"].append({"name": title, "value": _note(body)})
    history = as_dict(data.get("history"))
    out["recent_releases"] = [_release(row) for row in as_list(history.get("events"))]
    out["has_more_releases"] = bool(history.get("has_more"))
    stories = as_dict(data.get("related_stories"))
    out["related_stories"] = [parse_news_item(item) for item in as_list(stories.get("items"))]
    threads = data.get("linked_threads")
    threads = as_list(threads.get("threads")) if isinstance(threads, dict) else as_list(threads)
    out["linked_threads"] = [{"id": to_int(t.get("id")), "title": _plain(t.get("title")), "link": refs.absolute(t.get("url"))}
                             for t in threads if isinstance(t, dict)]
    return out


def parse_event_history(payload):
    """Every release of an event's series, newest first. `revised_actual`
    is what the release's own number was later revised to. (The answer's
    past_timestamps / future_timestamps are the chart's grid, one per
    interval, not release times: left out.)"""
    meta = as_dict(as_dict(payload).get("meta"))
    data = as_dict(as_dict(payload).get("data"))
    releases = []
    for row in as_list(data.get("events")):
        row = as_dict(row)
        item = {"id": to_int(row.get("id")), "date": iso_date(row.get("date")), "datetime": epoch_utc(row.get("dateline"))}
        for key, source in (("actual", "actual_formatted"), ("forecast", "forecast_formatted"),
                            ("revised_actual", "revision_formatted")):
            text = clean(row.get(source))
            item[key] = text
            item[key + "_value"] = value_number(text)
        item["is_latest"] = bool(row.get("is_most_recent"))
        releases.append(item)
    releases.reverse()
    return {
        "series_id": to_int(meta.get("ebase_event_id")),
        "interval": clean(meta.get("interval_name")),
        "decimals": to_int(meta.get("decimals")),
        "has_more": bool(meta.get("is_more")),
        "releases": releases,
    }


def parse_event_series(page, zone=None):
    """A recurring event's own page -> its name, notes, latest release and
    the next one. `upcoming` is a dict when one is scheduled, [] when not."""
    state = as_dict(assigned_json(page, "window.calendarSoloState"))
    soup = _soup(page[:20000])
    canonical = _attr(soup.select_one('meta[property="og:url"]'), "content")
    latest = parse_event(state.get("latest"), zone) if isinstance(state.get("latest"), dict) else None
    upcoming = parse_event(state.get("upcoming"), zone) if isinstance(state.get("upcoming"), dict) else None
    title = _attr(soup.select_one('meta[property="og:title"]'), "content")
    return {
        "id": refs.series_id(canonical) or ((latest or upcoming or {}).get("series") or {}).get("id"),
        "name": title or (latest or upcoming or {}).get("full_name"),
        "link": canonical,
        "description": _note(state.get("description")),
        "why_traders_care": _note(state.get("care")),
        "notes": _note(state.get("notes")),
        "notice": _note(state.get("notice")),
        "has_data": bool(state.get("isDataRelease")),
        "latest_release": latest,
        "next_release": upcoming,
    }


def parse_event_search(rows):
    """The calendar search box's suggestions -> recurring events."""
    out = []
    for row in as_list(rows):
        row = as_dict(row)
        link = refs.absolute(row.get("solo") or row.get("value"))
        color = re.search(r"icon--ff-impact-([a-z]{3})", row.get("display") or "")
        out.append({"id": refs.series_id(link), "name": _plain(row.get("display")), "link": link,
                    "impact": _IMPACT_BY_COLOR.get(color.group(1)) if color else None})
    return out


# ---- news ------------------------------------------------------------------------------

def _preview(fragment):
    """A story preview without the labels the site puts where it removed a
    table or a picture. A search preview may carry its highlight markup
    escaped (&lt;span class="searchHighlight"&gt;), so what is left is
    read once more."""
    if not fragment:
        return None
    soup = _soup(str(fragment))
    for label in soup.select(".flexposts__storylabel, .icon"):
        label.decompose()
    text = _txt(soup)
    return _txt(_soup(text)) if text and "<" in text and ">" in text else text


def _node_preview(node):
    return _preview(node.decode_contents()) if node is not None else None


def parse_news_item(raw):
    """One story of a news block."""
    raw = as_dict(raw)
    return {
        "id": to_int(raw.get("id")),
        "title": _plain(raw.get("title")),
        "link": refs.absolute(raw.get("url")),
        "source": clean(raw.get("source")),
        "preview": _preview(raw.get("preview")),
        "image": None if raw.get("is_default_picture") else refs.absolute(raw.get("picture_url")),
        "impact": clean(raw.get("impact")),
        "published_at": epoch_utc(raw.get("dateline")),
        "comments_count": to_int(raw.get("comments")),
        "updates_count": to_int(raw.get("alloy_count")),
        "is_video": bool(raw.get("is_video")),
        "is_volatility_now": bool(raw.get("is_volatility_now")),
        "is_linked_to_calendar": bool(raw.get("calendar_linked")),
    }


def parse_news_list(payload):
    """A news block answer -> (stories, whether the site has more)."""
    payload = as_dict(payload)
    return [parse_news_item(item) for item in as_list(payload.get("items"))], bool(payload.get("more"))


def _tweet(node, now=None):
    """The post an X-sourced story shows -> {author, username, text, link, posted_at}."""
    preview = node.select_one(".x-twitter-post-preview") if node is not None else None
    if preview is None:
        return None
    return {
        "author": _txt(preview.select_one(".x-twitter-post-preview__name")),
        "username": _txt(preview.select_one(".x-twitter-post-preview__username")),
        "text": _txt(preview.select_one(".x-twitter-post-preview__text")),
        "link": _attr(preview.select_one("a.x-twitter-post-preview__body"), "href"),
        "posted_at": _stamp(_txt(preview.select_one("time")), now),
    }


def _article(node, now=None):
    """One article block of a story page (the story itself, or an update)."""
    caption = node.select_one(".news__caption a")
    tweet = _tweet(node, now)
    copy = node.select_one(".news__copy")
    if copy is not None:
        for more in copy.select(".nowrap"):         # the "(full story)" link
            more.decompose()
    image = node.select_one(".news__image:not(.news__image--hidden) img[src]")
    hidden = node.select_one("a.hidden[href]")
    source = re.sub(r"^From\s+", "", _txt(caption) or "") or None
    return {
        "source": source or (tweet or {}).get("username"),
        "source_link": _attr(caption, "href") or _attr(hidden, "href") or (tweet or {}).get("link"),
        "text": _txt(copy) or (tweet or {}).get("text"),
        "image": refs.absolute(_attr(image, "src")),
        "post": tweet,
    }


def parse_news_story(page, now=None):
    """A story page -> the story, its source link, statistics, the updates
    added under it and the related stories."""
    soup = _soup(page)
    canonical = _attr(soup.select_one("link[rel=canonical]"), "href") or _attr(soup.select_one('meta[property="og:url"]'), "content")
    match = re.search(r"/news/(\d+)", canonical or "")
    articles = soup.select("li.news__article")
    main = _article(articles[0], now) if articles else {"source": None, "source_link": None, "text": None, "image": None, "post": None}
    updates = []
    for node in articles[1:]:
        header = node.find_parent("ul").find_previous_sibling(class_="news__alloyheader") if node.find_parent("ul") else None
        item = _article(node, now)
        updates.append({"added_time": _clock(_txt(header)), **item})
    stats = soup.select_one(".news-stats")
    category = stats.select_one(".news-stats__detail--category") if stats else None
    impact = re.search(r"impact-ff-(low|medium|high)", str(category or ""))
    category_text = _txt(category)
    if category_text and impact:
        category_text = re.sub(r"^(Low|Medium|High) Impact\s+", "", category_text)
    posted = _txt(stats.select_one(".news-stats__date strong")) if stats else None
    viewers = re.search(r"(\d[\d,]*) traders? viewing now", _txt(stats) or "") if stats else None
    related = re.search(r'<news-block-component[^>]*\sdata-items="([^"]*)"', page or "")
    try:
        related_items = as_list(json.loads(htmllib.unescape(related.group(1)))) if related else []
    except ValueError:
        related_items = []
    return {
        "id": int(match.group(1)) if match and articles else None,       # the site's Notice page names the id asked for too
        "title": _txt(soup.select_one("li.news__article h1")) or _attr(soup.select_one('meta[property="og:title"]'), "content"),
        "link": canonical,
        "source": main["source"],
        "source_link": main["source_link"],
        "text": main["text"],
        "image": main["image"],
        "post": main["post"],
        "category": category_text,
        "impact": impact.group(1) if impact else None,
        "instruments": [_txt(a) for a in (stats.select(".news-stats__section--instruments a") if stats else []) if _txt(a)],
        "posted_at": _stamp(posted, now),
        "posted_by": _user(stats.select_one(".news-stats__poster .usernamedisplay")) if stats else None,
        "comments_count": _count(_attr(stats.select_one(".news-stats__detail--comments"), "title")) if stats else None,
        "views_count": _count(_attr(stats.select_one(".news-stats__detail--views"), "title")) if stats else None,
        "viewing_now_count": _count(viewers.group(1)) if viewers else None,
        "updates": updates,
        "related_stories": [parse_news_item(item) for item in related_items],
    }


def _own(node, selector, wrapper_class="postbit-wrapper"):
    """The first match of `selector` that belongs to `node` itself, not to a
    reply nested inside it."""
    for found in node.select(selector):
        if found.find_parent(class_=wrapper_class) is node:
            return found
    return None


def parse_news_comments(block, now=None):
    """A story's comments block -> the comments as a tree (a reply sits in
    its parent's `replies`) and how many there are in all."""
    soup = _soup(block)
    box = soup.select_one(".news-comments")
    top = [w for w in soup.select(".postbit-wrapper") if w.find_parent(class_="postbit-wrapper") is None]
    comments = [_comment_tree(w, now) for w in top]
    return {
        "story_id": to_int(_attr(box, "data-story-id")),
        "story_link": refs.absolute(_attr(box, "data-story-url")),
        "comments_count": len(soup.select(".postbit-wrapper")),
        "comments": comments,
    }


def _comment_tree(wrapper, now=None):
    """One comment with its replies; every field is read from the comment's
    own block, never from a reply nested in it."""
    date = _own(wrapper, ".news-comment__header-date span")
    posted_at, ago = _when(_attr(date, "title") or _txt(date), now)
    control = _own(wrapper, "like-controls")
    children = [child for child in wrapper.select(".postbit-wrapper")
                if child.find_parent(class_="postbit-wrapper") is wrapper]
    author = _user(_own(wrapper, ".news-comment__header-username .usernamedisplay"))
    if author:
        author["avatar"] = _avatar(_own(wrapper, ".news-comment__gutter"))
    return {
        "id": to_int(wrapper.get("data-id")),
        "link": refs.absolute(_attr(_own(wrapper, ".news-comment__control--postcount a[href]"), "href")),
        "author": author,
        "posted_at": posted_at,
        "posted_ago": ago,
        "text": _message(_own(wrapper, ".news-comment__comment-message")),
        "likes_count": to_int(control.get(":likes")) if control is not None else None,
        "dislikes_count": to_int(control.get(":dislikes")) if control is not None else None,
        "replies": [_comment_tree(child, now) for child in children],
    }


# ---- flexposts rows: search results and the forum block ----------------------------------

def _story_row(item, now=None):
    """A story of the news search. News rows (stories and comments) share
    one set of keys; what a kind does not have is null."""
    title = item.select_one(".flexposts__story-title a[href]")
    caption = item.select_one(".flexposts__caption")
    caption_text = _txt(caption) or ""
    submitter = caption.select_one("span[title^='Submitted by']") if caption else None
    source = next((a for a in (caption.select("a[href]") if caption else []) if (_txt(a) or "").startswith("From ")), None)
    comments = item.select_one(".flexposts__comments a")
    impact = next((c.rsplit("--", 1)[1] for c in item.get("class", []) if c.startswith("flexposts__story--")
                   and c.rsplit("--", 1)[1] in ("low", "medium", "high")), None)
    link = (refs.absolute(_attr(title, "href")) or "").split("?")[0] or None
    return {
        "type": "story",
        "id": to_int(item.get("data-story-id")),
        "title": _txt(title),
        "link": link,
        "preview": _node_preview(item.select_one(".flexposts__preview")),
        "source": re.sub(r"^From\s+", "", _txt(source) or "") or None,
        "impact": impact,
        "author": re.sub(r"^Submitted by\s+", "", _attr(submitter, "title") or "") or None,
        "author_rank": _rank(caption),
        "posted_at": epoch_utc(item.get("data-timestamp")) or _day(caption_text),
        "posted_ago": None,
        "comments_count": _count(_txt(comments)) if comments is not None else 0,
        "story_link": link,
    }


def _reply_head(item, now=None):
    """Who wrote a comment or a post, when, and its link and id."""
    head = item.select_one(".flexposts__comment-titlerow a[href], .flexposts__title a[href]")
    href = _attr(head, "href")
    post = re.search(r"(?:/comment/|/thread/post/)(\d+)", href or "")
    head_text = _txt(head) or ""
    who = re.match(r"^(.*?)\s+(commented|replied|started|posted)\b", head_text)
    when, ago = _when(head_text, now)
    preview = item.select_one(".flexposts__preview")
    return {"id": int(post.group(1)) if post else None, "link": refs.absolute(href),
            "author": who.group(1) if who else None, "posted_at": when, "posted_ago": ago,
            "preview": _node_preview(preview),
            "title": _txt(item.select_one(".flexposts__caption a[href]"))}


def _comment_row(item, now=None):
    """A comment of the news search (`title` is its story's)."""
    head = _reply_head(item, now)
    story = (head["link"] or "").split("/comment/")[0].split("#")[0].split("?")[0] or None
    return {
        "type": "comment",
        "id": head["id"],
        "title": head["title"],
        "link": head["link"],
        "preview": head["preview"],
        "source": None,
        "impact": None,
        "author": head["author"],
        "author_rank": _rank(item),
        "posted_at": head["posted_at"],
        "posted_ago": head["posted_ago"],
        "comments_count": None,
        "story_link": story,
    }


def _post_row(item, now=None):
    """A post of the forum search or of the forum block (`title` is its
    thread's). Forum rows (threads and posts) share one set of keys."""
    head = _reply_head(item, now)
    return {
        "type": "post",
        "id": head["id"],
        "title": head["title"],
        "link": head["link"],
        "preview": head["preview"],
        "forum": None,
        "author": head["author"],
        "author_rank": _rank(item),
        "posted_at": head["posted_at"],
        "posted_ago": head["posted_ago"],
        "replies_count": None,
        "leads": [],
        "last_reply": None,
    }


def _thread_row(item, now=None):
    title = item.select_one(".flexposts__title a[href]")
    href = refs.absolute(_attr(title, "href"))
    match = re.search(r"/thread/(\d+)", href or "")
    forum = item.select_one(".flexposts__caption a[href*='/forum/']")
    forum_id = re.search(r"/forum/(\d+)", _attr(forum, "href") or "")
    replies = next((t for t in (_txt(s) for s in item.select(".flexposts__nowrap")) if t and re.search(r"\brepl", t)), None)
    started = item.select_one("span[title^='Started by']")
    captions = _txt(item.select_one(".flexposts__caption")) or ""
    last = item.select_one(".flexposts__caption--last a[href]")
    last_text = _txt(last) or ""
    last_post = re.search(r"/thread/post/(\d+)", _attr(last, "href") or "")
    who = re.match(r"^(.*?)\s+(replied|started)\b", last_text)
    last_when, last_ago = _when(last_text, now)
    leads = [re.sub(r"'s Last Post$", "", a.get("title")) for a in item.select(".threadleads a[title]") if a.get("title")]
    starter = re.match(r"^Started by ([^:\n]+):", _attr(title, "title") or "")
    opened_now = bool(who and who.group(2) == "started")
    author = (re.sub(r"^Started by\s+", "", _attr(started, "title") or "") or (starter.group(1).strip() if starter else None)
              or (who.group(1) if opened_now else None))
    return {
        "type": "thread",
        "id": int(match.group(1)) if match else to_int(re.sub(r"\D", "", item.get("id") or "")),
        "title": _txt(title),
        "link": href.split("?")[0] if href else None,
        "preview": _node_preview(item.select_one(".flexposts__preview, .flexposts__caption-preview")),
        "forum": {"id": int(forum_id.group(1)), "name": _txt(forum), "link": refs.absolute(_attr(forum, "href"))} if forum_id else None,
        "author": author,
        "author_rank": None,
        "posted_at": _day(captions) if started is not None else (last_when if opened_now else None),
        "posted_ago": last_ago if opened_now else None,
        "replies_count": _count(replies),
        "leads": leads,
        "last_reply": {"id": int(last_post.group(1)) if last_post else None, "author": who.group(1) if who else None,
                       "posted_at": last_when, "posted_ago": last_ago, "link": refs.absolute(_attr(last, "href"))}
                      if last is not None and not opened_now else None,
    }


def _flex_row(item, now=None):
    classes = item.get("class", [])
    if "flexposts__story" in classes:
        return _story_row(item, now)
    if "flexposts__thread" in classes:
        return _thread_row(item, now)
    if "flexposts__comment" in classes:
        return _comment_row(item, now)
    return _post_row(item, now)


def parse_search(page, now=None):
    """A search result page -> its rows (stories and comments for the news
    search, threads and posts for the forum search), the totals the site
    prints and how many pages it has (20 rows a page)."""
    soup = _soup(page)
    rows = [_flex_row(item, now) for item in soup.select(".searchresults__container li.flexposts__item")]
    totals = next((t for t in (_txt(n.parent) for n in soup.find_all(string=re.compile(r"\d[\d,]* Results?\b")))
                   if t and re.match(r"^[\d,]+ Results?", t)), None)
    total = _count(totals)
    parts = {name.lower(): _count(count) for count, name in re.findall(r"([\d,]+)\s+(Stories|Comments|Threads|Replies)", totals or "")}
    if total is None:
        total = len(rows)
    return {
        "total_count": total,
        "counts": parts or None,
        "total_pages": math.ceil(min(total, MAX_SEARCH_RESULTS) / SEARCH_PAGE_SIZE) if total else 0,
        "results": rows,
    }


def parse_threads_block(block, now=None):
    """The forum block (hot threads, latest replies ...) -> its rows."""
    return [_flex_row(item, now) for item in _soup(block).select("li.flexposts__item")]


# ---- forums ----------------------------------------------------------------------------

def parse_forums(page):
    """The Forum Directory of /forums."""
    out = []
    for row in _soup(page).select(".forums__row"):
        anchor = row.select_one(".forums__link a[href]")
        href = _attr(anchor, "href")
        match = re.search(r"/forum/(\d+)(?:-([a-z0-9-]+))?", href or "")
        caption = _txt(row.select_one(".forums__caption")) or ""
        threads = re.search(r"([\d,]+)\s+Threads?", caption)
        replies = re.search(r"([\d,]+)\s+Repl", caption)
        if not match:
            continue
        out.append({"id": int(match.group(1)), "name": _txt(anchor), "slug": match.group(2),
                    "link": refs.absolute(href),
                    "threads_count": _count(threads.group(1)) if threads else None,
                    "replies_count": _count(replies.group(1)) if replies else None})
    return out


def _forum_thread(row, now=None):
    thread_id = to_int(row.get("data-thread-id"))
    title = row.select_one("a.threadlist__title-link")
    text = row.select_one(".threadlist__title-text")
    poster = row.select_one(".threadlist__lastposter")
    name = poster.select_one(".usernamedisplay__username") if poster else None
    mobile = poster.select_one("a.visible-mv") if poster else None
    when_text = _txt(mobile) or _txt(poster) or ""
    name_text = _txt(name) or ""
    author = name_text[: -len(when_text)].strip() if when_text and name_text.endswith(when_text) else None
    if name is not None and author is None:
        author = re.sub(r"\s+(?:[A-Z][a-z]{2} \d{1,2}(?:, \d{4})?|(?:[<~]\s*)?\d+ (?:min|hr).*ago)$", "", name_text).strip() or None
    last_link = row.select_one(".threadlist__lastpost a[href], .threadlist__lastposter a[href*='/thread/post/']")
    last_post = re.search(r"/thread/post/(\d+)", _attr(last_link, "href") or "")
    posted_at, ago = _when(when_text, now)
    has_replies = "threadlist__row--no-replies" not in row.get("class", [])
    leads = [re.sub(r"'s Last Post$", "", a.get("title")) for a in row.select(".threadlist__leads a[title]") if a.get("title")]
    last = {"id": int(last_post.group(1)) if last_post else None, "author": author, "posted_at": posted_at,
            "posted_ago": ago, "preview": _txt(row.select_one(".threadlist__lastpost")),
            "link": refs.post_link(last_post.group(1)) if last_post else None}
    return {
        "id": thread_id,
        "title": _txt(text) or _txt(title),
        "link": (_attr(title, "href") or "").split("?")[0] or (refs.thread_link(thread_id) if thread_id else None),
        "preview": _attr(text, "title"),
        "replies_count": _count(_txt(row.select_one(".threadlist__replies"))),
        "leads": leads,
        "last_reply": last if has_replies else None,
        "started_at": None if has_replies else posted_at,
        "started_ago": None if has_replies else ago,
    }


def parse_forum(page, now=None):
    """One page of a forum -> the forum, its threads (40 a page) and the
    last page number. A page past the end holds no rows."""
    soup = _soup(page)
    canonical = _attr(soup.select_one('meta[property="og:url"]'), "content") or ""
    match = re.search(r"/forum/(\d+)(?:-([a-z0-9-]+))?", canonical) or re.search(r'href="/forum/(\d+)-([a-z0-9-]+)\?', page or "")
    title = re.sub(r"\s*\|.*$", "", (soup.title.get_text() if soup.title else "")).strip() or None
    forum_id = int(match.group(1)) if match else None
    totals = next((t for t in (_txt(li) for li in soup.select("li.right")) if t and re.search(r"\d\s+Threads?\b", t)), "")
    threads, replies = re.search(r"([\d,]+)\s+Threads?", totals), re.search(r"([\d,]+)\s+Repl", totals)
    return {
        "forum": {"id": forum_id, "name": title, "link": refs.forum_link(forum_id, match.group(2)) if match else None,
                  "threads_count": _count(threads.group(1)) if threads else None,
                  "replies_count": _count(replies.group(1)) if replies else None},
        "total_pages": _max_page(page, r"/forum/\d+[^\"']*?[?&;]page=(\d+)"),
        "threads": [_forum_thread(row, now) for row in soup.select("tr.threadlist__row")],
    }


def _attachments(frames):
    """The files and pictures of a post's attachment frames (under the post,
    or inline in its text)."""
    out = []
    for frame in frames:
        for anchor in frame.select("a[href*='/attachment/']"):
            href = _attr(anchor, "href")
            image = anchor.select_one("img")
            info = anchor.find_next_sibling(class_="flexposts__attachments-info")
            info_text = _txt(info) or ""
            alt = (image.get("alt") if image is not None else "") or ""
            name = re.search(r"Name:\s*(.+?)\s*(?:Size:|$)", " ".join(alt.split()))
            size = re.search(r"(\d[\d.,]*\s*(?:KB|MB|GB|B))\b", info_text) or re.search(r"Size:\s*(\d[\d.,]*\s*(?:KB|MB|GB|B))", alt)
            downloads = re.search(r"([\d,]+)\s+downloads?", info_text)
            out.append({"name": (name.group(1) if name else None) if image is not None else _txt(anchor),
                        "type": "image" if "/attachment/image/" in (href or "") else "file",
                        "link": refs.absolute(href),
                        "size": size.group(1) if size else None,
                        "downloads_count": _count(downloads.group(1)) if downloads else None})
    return out


def _quotes(body):
    """The posts a post quotes, cut out of its text: [{post_id, author,
    text, link}]. The site writes a picture, a file or a nested quote of
    the quoted post as {image}, {file}, {quote}: kept as written."""
    out = []
    for container in body.select("blockquote .quotecontainer") if body is not None else []:
        post_id = to_int(container.get("data-quotepostid"))
        shown = [q for q in container.select("div.quote") if "hidden" not in q.get("class", [])]
        out.append({"post_id": post_id,
                    "author": re.sub(r"^Quoting\s+", "", _txt(container.select_one(".quoteauthor")) or "") or None,
                    "text": _message(shown[0]) if shown else None,
                    "link": refs.post_link(post_id) if post_id else None})
        quote = container.find_parent("blockquote")
        frame = quote.find_parent("div", class_="frame") if quote is not None else None
        (frame if frame is not None and frame.find_parent(class_="threadpost-content__message") is body else quote).decompose()
    return out


def _post_times(wrapper, now=None):
    """(posted_at, posted_ago, edited_at) of a post. The wide header holds
    both ("Sep 18, 2025 12:31pm | Edited Jan 23, 2026 12:22pm"; an edit on
    the same day is only a clock: "Edited 9:34pm"); the narrow one only
    the edit."""
    header = wrapper.select_one(".threadpost-header__controllink--nolink")
    wide = [s for s in (header.select("span.visible-dv") if header is not None else [])
            if s.find_parent(class_="threadpost-header__dateprefix") is None]
    text = _txt(wide[0]) if wide else _txt(header.select_one("span.visible-mv")) if header is not None else None
    parts = [part.strip() for part in (text or "").split("|") if part.strip()]
    posted = next((part for part in parts if not part.startswith("Edited")), None)
    edited = next((part for part in parts if part.startswith("Edited")), None)
    posted_at, ago = _when(posted, now)
    edited_at = _stamp(edited, now) if edited else None
    clock = _clock(edited) if edited and not edited_at else None
    if clock and posted_at and "T" in posted_at:
        moment = datetime.strptime(posted_at[:10] + " " + clock, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        if moment.strftime("%Y-%m-%dT%H:%M:%SZ") < posted_at:
            moment += timedelta(days=1)
        edited_at = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    return posted_at, ago, edited_at, bool(edited)


def _post(wrapper, now=None):
    number = wrapper.select_one("a.postnum")
    posted_at, ago, edited_at, is_edited = _post_times(wrapper, now)
    info = _txt(wrapper.select_one(".threadpost-header__userbit-details")) or ""
    joined = re.search(r"Joined ([A-Z][a-z]{2}) (\d{4})", info)
    status = re.search(r"Status:\s*(.+?)(?:\s*\||$)", info)
    posts = re.search(r"([\d,]+)\s+Posts?", info)
    author = _user(wrapper.select_one(".threadpost-header__userbit--username .usernamedisplay"))
    body = wrapper.select_one(".threadpost-content__message")
    quotes = _quotes(body)
    frames = wrapper.select(".threadpost-content__attachments .flexposts__attachments-frame")
    inline = body.select(".flexposts__attachments-frame") if body is not None else []
    attachments = _attachments(inline + frames)
    for frame in inline:
        frame.decompose()
    likes, dislikes = _likes(wrapper)
    post_id = to_int(wrapper.get("data-id"))
    if author:
        author = {**author, "status": clean(status.group(1)) if status else None,
                  "joined": f"{joined.group(2)}-{_MONTHS[joined.group(1).lower()]:02d}" if joined and joined.group(1).lower() in _MONTHS else None,
                  "posts_count": _count(posts.group(1)) if posts else None}
    return {
        "id": post_id,
        "number": to_int(number.get("data-postnum")) if number is not None else None,
        "link": refs.post_link(post_id) if post_id else None,
        "author": author,
        "posted_at": posted_at,
        "posted_ago": ago,
        "is_edited": is_edited,
        "edited_at": edited_at,
        "text": _message(body),
        "quotes": quotes,
        "signature": _message(wrapper.select_one(".threadpost-content__signature")),
        "attachments": attachments,
        "likes_count": likes,
        "dislikes_count": dislikes,
    }


def parse_thread(page, now=None):
    """One page of a thread -> the thread, the page the site actually
    served (a page past the end is answered with the last one), the last
    page number and the posts (20 a page)."""
    soup = _soup(page)
    canonical = _attr(soup.select_one("link[rel=canonical]"), "href") or _attr(soup.select_one('meta[property="og:url"]'), "content") or ""
    match = re.search(r"/thread/(\d+)(?:-([a-z0-9-]+))?", canonical)
    header = soup.select_one(".showthread--header")
    thread_id = int(match.group(1)) if match else to_int(_attr(header, "data-thread-id"))
    forum = soup.select_one(".showthread__breadcrumb a[href*='/forum/']")
    forum_id = re.search(r"/forum/(\d+)", _attr(forum, "href") or "")
    page_title = soup.title.get_text() if soup.title else ""
    served = re.search(r"\|\s*Page (\d+)\s*\|", page_title)
    title = _attr(soup.select_one('meta[property="og:title"]'), "content") or re.sub(r"\s*\|.*$", "", page_title).strip() or None
    posts = [_post(w, now) for w in soup.select(".postbit-wrapper") if w.select_one(".threadpost-header") is not None]
    served_page = int(served.group(1)) if served else 1
    similar = []
    for row in soup.select("p.sidebar__similarthread"):
        anchor = row.select_one("a[href]")
        other = re.search(r"/thread/(\d+)", _attr(anchor, "href") or "")
        if other:
            similar.append({"id": int(other.group(1)), "title": _txt(anchor), "link": refs.absolute(_attr(anchor, "href")),
                            "replies_count": _count(_txt(row.select_one("span")))})
    return {
        "thread": {"id": thread_id, "title": title, "link": refs.thread_link(thread_id, match.group(2) if match else None) if thread_id else None,
                   "forum": {"id": int(forum_id.group(1)), "name": _txt(forum), "link": refs.absolute(_attr(forum, "href"))} if forum_id else None,
                   "similar_threads": similar},
        "served_page": served_page,
        "total_pages": max(_max_page(page, r"/thread/\d+[^\"']*?[?&;]page=(\d+)") if not served else
                           max([int(n) for n in re.findall(r"/thread/\d+[^\"'?]*\?page=(\d+)", page)] or [1]), served_page),
        "posts": posts,
    }


# ---- trades ----------------------------------------------------------------------------

def _trade_link(href):
    """'/nattsir#acct.64-tab.list-ticket.149513976' -> (link, ticket)."""
    ticket = re.search(r"ticket\.(\d+)", href or "")
    link = refs.member_link(href) if href and not href.startswith("javascript") else None
    return link, (int(ticket.group(1)) if ticket else None)


def _cell_values(cell, selector):
    """The values of a return / pips cell: (the row's own, [one per fill])."""
    if cell is None:
        return None, []
    scaled = cell.select_one(".trades_activity__scaled")
    fills = [_txt(div) for div in scaled.select(selector)] if scaled is not None else []
    if scaled is not None:
        scaled.extract()
    return _txt(cell), fills


def _trade(row):
    overview = row.select_one(".trades_activity__overview")
    direction = overview.select_one(".trades_activity__direction") if overview else None
    side = (_txt(direction) or "").lower() or None
    approx = overview is not None and overview.select_one(".trades_activity__approx") is not None
    words = (_txt(overview) or "").split()
    instrument = words[0] if words else None
    info = row.select_one(".trades_activity__info")
    action = info.select_one("a") if info else None
    link, ticket = _trade_link(_attr(action, "href"))
    fills_box = row.select_one("td.trade .trades_activity__scaled")
    fill_rows = fills_box.select("p") if fills_box is not None else []
    own_return, fill_returns = _cell_values(row.select_one("td.return"), ".return")
    own_pips, fill_pips = _cell_values(row.select_one("td.pips"), ".pips")
    fills = []
    for index, fill in enumerate(fill_rows):
        fill_link, fill_ticket = _trade_link(_attr(fill.select_one("a"), "href"))
        price = re.search(r"\bat\s+(-?[\d,.]+)", _txt(fill) or "")
        fills.append({"action": _txt(fill.select_one("a")), "price": _amount(price.group(1)) if price else None,
                      "ticket": fill_ticket, "link": fill_link,
                      "return_percent": percent(fill_returns[index]) if index < len(fill_returns) else None,
                      "pips": _amount(re.sub(r"\s*MTM$", "", fill_pips[index] or "")) if index < len(fill_pips) else None})
    row_id = re.match(r"flexActivity_(\d+)_(\d+)_(\d+)", row.get("id") or "")
    return {
        "id": row.get("id"),
        "instrument": instrument,
        "side": side,
        "price": _amount(words[-1]) if words else None,
        "is_price_approximate": approx,
        "action": _txt(action),
        "time": epoch_utc(_attr(info, "data-timestamp")),
        "trader": _user(row.select_one("td.trader .usernamedisplay"), with_rank=False),
        "return_percent": percent(own_return),
        "pips": _amount(re.sub(r"\s*MTM$", "", own_pips or "")),
        "is_open": "MTM" in (own_return or ""),
        "explorer_id": int(row_id.group(1)) if row_id else None,
        "ticket": ticket or (int(row_id.group(2)) if row_id and not fills else None),
        "link": link,
        "fills": fills,
    }


def parse_trades_feed(block):
    """The trades feed -> one row per trade action, newest first. A scaled
    entry or exit lists its single fills."""
    return [_trade(row) for row in _soup(block).select("tr.trades_activity__row")]


def parse_leaderboard(block):
    """The leaderboard block -> (its title, the ranked accounts)."""
    soup = _soup(block)
    rows = []
    for row in soup.select("tr.trades_leaderboard__row"):
        account = row.select_one("td.explorer a[href]")
        chart = row.select_one("td.chart a[data-account-id]")
        cell = _txt(row.select_one("td.return")) or ""
        tag = re.search(r"#acct\.(\d+)", _attr(account, "href") or "")
        rows.append({
            "rank": _count(_txt(row.select_one("td.rank"))),
            "account": {"id": to_int(_attr(chart, "data-account-id")), "name": _txt(account),
                        "number": int(tag.group(1)) if tag else None, "link": refs.member_link(_attr(account, "href"))},
            "return_percent": percent(cell),
            "is_open": "MTM" in cell,
            "trader": _user(row.select_one("td.trader .usernamedisplay"), with_rank=False),
        })
    return _txt(soup.select_one(".flexTitle")), rows


def _share(label):
    text = _txt(label) or ""
    share = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    amount = re.search(r"(-?[\d,]+(?:\.\d+)?)\s*(Traders?|Lots?)", text)
    return (_number(num(share.group(1))) if share else None), (_number(num(amount.group(1))) if amount else None)


def parse_positions(block):
    """The positions block -> per instrument, how many traders and lots are
    long and short. Lots are null where the site says they are not
    available for the instrument."""
    out = []
    for entry in _soup(block).select("div.entry"):
        name = _txt(entry.select_one("a.currency"))
        key = _attr(entry.select_one("input[type=hidden]"), "value")
        traders = entry.select_one(".trades_position__chart--traders")
        lots = entry.select_one(".trades_position__chart--lots")
        long_share, long_traders = _share(traders.select_one(".trades_position__label--long") if traders else None)
        short_share, short_traders = _share(traders.select_one(".trades_position__label--short") if traders else None)
        long_lots_share, long_lots = _share(lots.select_one(".trades_position__label--long") if lots else None)
        short_lots_share, short_lots = _share(lots.select_one(".trades_position__label--short") if lots else None)
        has_lots = "Lots not available" not in (_txt(entry) or "")
        if not name:
            continue
        out.append({
            "instrument": name,
            "symbol": key,
            "link": refs.market_link(name),
            "traders": {"long_count": long_traders, "short_count": short_traders,
                        "long_percent": long_share, "short_percent": short_share},
            "lots": {"long": long_lots, "short": short_lots, "long_percent": long_lots_share,
                     "short_percent": short_lots_share} if has_lots else None,
        })
    return out


# ---- traders ---------------------------------------------------------------------------

def _locked(cell):
    return cell is not None and cell.select_one("." + _LOCK) is not None


def _metric(cell, kind="amount"):
    """A statistics cell -> its number; a lock, 'na' and '' -> None."""
    if cell is None or _locked(cell):
        return None
    text = _txt(cell)
    return percent(text) if kind == "percent" else _amount(text)


_ABOUT_KEYS = {"real name": "real_name", "trading from": "trading_from", "trading style(s)": "trading_styles",
               "trading philosophy": "trading_philosophy", "markets traded": "markets_traded",
               "contracts traded": "contracts_traded", "favorite trading quote": "favorite_trading_quote",
               "website": "website", "occupation": "occupation", "age": "age", "gender": "gender"}
_PERIODS = {"today": "today", "week": "this_week", "month": "this_month", "year": "this_year", "all": "all_time"}


def parse_member(page):
    """A member's profile page -> who they are, what they wrote about
    themselves and their Trade Explorer accounts with the statistics the
    profile shows per period (private values are null)."""
    soup = _soup(page)
    box = soup.select_one(".memberprofile")
    info = box.select_one(".memberinfo__userinfo") if box else None
    details = {}
    for column in box.select(".memberinfo__userdetails ul") if box else []:
        items = column.find_all("li")
        if len(items) >= 2:
            details[(_txt(items[0]) or "").rstrip(":").lower()] = _txt(items[1])
    about, other = {key: None for key in ("real_name", "trading_from", "trading_styles", "trading_philosophy",
                                          "markets_traded", "contracts_traded", "favorite_trading_quote")}, []
    for column in box.select(".memberinfo__panel--aboutinfo ul.memberinfo__column") if box else []:
        items = column.find_all("li")
        if len(items) < 2:
            continue
        label = (_txt(items[0]) or "").rstrip(":")
        _emoji(items[1])
        value = _txt(items[1])
        key = _ABOUT_KEYS.get(label.lower())
        if key in about:
            about[key] = value
        elif label and value:
            other.append({"name": label, "value": value})
    joined = re.match(r"([A-Z][a-z]{2}) (\d{4})", details.get("joined forex factory") or "")
    online = details.get("last online")
    counts, shown = {}, {}
    for network in soup.select(".member_network__network"):
        label = re.search(r"(Buddies|Subscribers|Subscriptions|Ignored)\s*\(\s*([\d,]+)\s*\)", _txt(network) or "")
        if label:
            counts[label.group(1).lower()] = _count(label.group(2))
            shown[label.group(1).lower()] = [name for name in (_txt(n) for n in network.select(".usernamedisplay__username")) if name]
    accounts = {}
    for row in soup.select("tr.memberinfo__explorers-row"):
        anchor = row.select_one("a.memberinfo__explorers-link")
        tag = re.search(r"#acct\.(\d+)", _attr(anchor, "href") or "")
        if not tag:
            continue
        account = accounts.setdefault(int(tag.group(1)), {"number": int(tag.group(1)), "name": _txt(anchor),
                                                          "link": refs.member_link(_attr(anchor, "href")), "statistics": []})
        cells = row.find_all("td")
        if len(cells) >= 6:
            account["statistics"].append({"period": _PERIODS.get(row.get("data-period"), row.get("data-period")),
                                          "equity": _metric(cells[1]), "unrealized": _metric(cells[2]),
                                          "return_percent": _metric(cells[3], "percent"), "profit": _metric(cells[4]),
                                          "pips": _metric(cells[5])})
    for shell in soup.select(".trade_explorer[data-id]"):
        number = to_int(shell.get("data-tag"))
        account = accounts.setdefault(number, {"number": number, "name": None, "link": None, "statistics": []})
        account["id"] = to_int(shell.get("data-id"))
        account["name"] = _txt(shell.select_one(".explorer__titlesegment--title")) or account["name"]
        account["type"] = _txt(shell.select_one(".explorer__titlesegment--type"))
        account["masked_account_number"] = _txt(shell.select_one(".explorer__titlesegment--accountnumber"))
        account["last_sync_ago"] = _ago(_txt(shell.select_one(".last-sync-date")))
    username = _txt(info.select_one(".usernamedisplay__username")) if info else None
    canonical = _attr(soup.select_one('meta[property="og:url"]'), "content")
    return {
        "username": username,
        "link": canonical or (refs.member_link(username.lower()) if username else None),
        "avatar": _avatar(info),
        "rank": _rank(info),
        "status": details.get("status"),
        "last_online_ago": _ago(online),
        "is_invisible": (online or "").lower() == "invisible",
        "joined": f"{joined.group(2)}-{_MONTHS[joined.group(1).lower()]:02d}" if joined and joined.group(1).lower() in _MONTHS else None,
        **about,
        "other_details": other,
        "subscribers_count": counts.get("subscribers"),
        "subscribers": shown.get("subscribers", []),
        "buddies_count": counts.get("buddies"),
        "buddies": shown.get("buddies", []),
        "ignored_count": counts.get("ignored"),
        "accounts": [{"id": a.get("id"), "number": a["number"], "name": a["name"], "type": a.get("type"),
                      "masked_account_number": a.get("masked_account_number"), "link": a["link"],
                      "last_sync_ago": a.get("last_sync_ago"), "statistics": a["statistics"]}
                     for a in accounts.values()],
    }


def _table(table):
    """A table whose header row names the columns -> [{header: cell node}]
    (the site puts an empty spacer column between every two)."""
    if table is None:
        return []
    headers = [_txt(th) for th in (table.select_one("tr").find_all(["th", "td"]) if table.select_one("tr") else [])]
    rows = []
    for tr in table.select("tr")[1:]:
        cells = tr.find_all("td")
        if len(cells) < len(headers):
            continue
        rows.append({header: cells[index] for index, header in enumerate(headers) if header})
    return rows


def parse_explorer_overview(block):
    """A Trade Explorer's overview tab -> the account (broker, live or
    demo, balance figures), its performance per period and its latest
    closed trades. What the trader keeps private is null."""
    soup = _soup(block)
    info = soup.select_one("table.explorer_info")
    labels = [(_txt(li) or "").rstrip(":").lower() for li in info.select("ul[class*='--left'] li")] if info else []
    values = info.select("ul[class*='--right'] li") if info else []
    fields = dict(zip(labels, values))
    broker = fields.get("broker")
    performance = []
    for row in _table(soup.select_one("table.explorer_perf__table")):
        period = _txt(row.get("Performance")) or ""
        trades = re.match(r"^([\d,]+)\s*/\s*([\d,]+)$", _txt(row.get("Entr/Exit")) or "")
        performance.append({
            "period": re.sub(r"\s*\(.*\)$", "", period).lower().replace(" ", "_") or None,
            "return_percent": _metric(row.get("Return"), "percent"),
            "profit": _metric(row.get("Profit")),
            "pips": _metric(row.get("Pips")),
            "entries_count": _count(trades.group(1)) if trades else None,
            "exits_count": _count(trades.group(2)) if trades else None,
            "lots": _metric(row.get("Lots")),
        })
    trades = []
    closed = soup.select_one(".explorer_overview_trades--closed table") or soup.select_one(".explorer_overview__trades table")
    for row in _table(closed):
        first = _txt(row.get("Latest Closed Trades")) or ""
        parts = re.match(r"^(\S+)\s+(Buy|Sell)\s+(-?[\d,.]+)$", first)
        trades.append({
            "instrument": parts.group(1) if parts else first or None,
            "side": parts.group(2).lower() if parts else None,
            "open_price": _amount(parts.group(3)) if parts else None,
            "close_price": _metric(row.get("Close")),
            "closed_ago": _ago(_txt(row.get("Closed"))),
            "closed_on": _day(_txt(row.get("Closed"))),
            "lots": _metric(row.get("Lots")),
            "return_percent": _metric(row.get("Return"), "percent"),
            "profit": _metric(row.get("Profit")),
            "pips": _metric(row.get("Pips")),
        })
    return {
        "broker": {"name": _txt(broker), "link": _attr(broker.select_one("a[href]"), "href")}
                  if broker is not None and _txt(broker) else None,
        "account_type": (_txt(fields.get("type")) or "").lower() or None,
        "balance": _metric(fields.get("balance")),
        "unrealized": _metric(fields.get("unrealized")),
        "equity": _metric(fields.get("equity")),
        "performance": performance,
        "latest_closed_trades": trades,
    }


# ---- market data -----------------------------------------------------------------------

def _price(value):
    """A price as the site sends it, without the float noise of its averages."""
    number = num(value)
    return round(number, 8) if number is not None else None


def _symbol(fragment):
    """A currency symbol the site writes with markup ('<span><i>CA</i></span>$',
    '&#8364;') -> 'CA$', '\u20ac'; None for none."""
    if not fragment:
        return None
    return clean(htmllib.unescape(re.sub(r"<[^>]+>", "", str(fragment))))


def parse_instrument(raw):
    """One row of the instrument list."""
    raw = as_dict(raw)
    name = clean(raw.get("name"))
    keywords = [k.strip() for k in str(raw.get("keywords") or "").split(",") if k.strip()]
    return {
        "id": to_int(raw.get("id")),
        "name": name,
        "symbol": refs.instrument_key(name) if name else None,
        "title": clean(raw.get("title")),
        "link": refs.market_link(name),
        "asset_class": (clean(raw.get("instrument_class_name")) or "").lower() or None,
        "decimals": to_int(raw.get("decimals")),
        "quote_symbol": _symbol(raw.get("base_symbol")),
        "unit": clean(raw.get("instrument_suffix")),
        "keywords": keywords,
        "popularity_rank": to_int(raw.get("rank")),
        "history_starts_on": clean(raw.get("start_date")),
        "is_in_holiday": bool(raw.get("is_in_holiday")),
        "next_holiday_at": epoch_utc(raw.get("next_holiday_timestamp")),
    }


def _interval_seconds(name):
    match = re.match(r"^(MN|M|H|D|W)(\d+)$", name or "")
    if not match:
        return 0
    unit = {"M": 60, "H": 3600, "D": 86400, "W": 604800, "MN": 2419200}[match.group(1)]
    return unit * int(match.group(2))


def parse_quote(raw):
    """One instrument's quote: the site's aggregate bid / ask, the range
    and the change over each window it tracks (5 minutes to 2 days), and
    every broker feed with the time of its last tick (a feed may have
    stopped years ago: `is_live` says whether it ticked with the
    aggregate)."""
    raw = as_dict(raw)
    instrument = as_dict(raw.get("instrument"))
    name = clean(instrument.get("name"))
    decimals = to_int(instrument.get("decimals"))
    feeds = [as_dict(q) for q in as_list(raw.get("quotes"))]
    aggregate = next((q for q in feeds if q.get("data_source_id") == "MDSAgg"), None)
    bid, ask = (_price(aggregate.get("bid")), _price(aggregate.get("ask"))) if aggregate else (None, None)
    price = round((bid + ask) / 2, 6) if bid is not None and ask is not None else None
    latest = to_int(aggregate.get("timestamp")) if aggregate else max([to_int(q.get("timestamp")) or 0 for q in feeds] or [0])
    windows = []
    for window, values in sorted(as_dict(raw.get("metrics")).items(), key=lambda kv: _interval_seconds(kv[0])):
        values = as_dict(values)
        start = _price(values.get("price"))
        change = round(price - start, 6) if price is not None and start is not None else None
        windows.append({"window": window, "open": start, "high": _price(values.get("high")), "low": _price(values.get("low")),
                        "change": change,
                        "change_percent": round(change / start * 100, 4) if change is not None and start else None,
                        "average_spread_pips": num(values.get("spread"))})
    brokers = []
    for feed in feeds:
        if feed.get("data_source_id") == "MDSAgg":
            continue
        stamp = to_int(feed.get("timestamp"))
        brokers.append({"source": clean(feed.get("data_source_id")), "bid": _price(feed.get("bid")), "ask": _price(feed.get("ask")),
                        "updated_at": epoch_utc(stamp),
                        "is_live": bool(stamp and latest and latest - stamp <= 300)})
    return {
        "id": to_int(instrument.get("id")),
        "name": name,
        "symbol": refs.instrument_key(name) if name else None,
        "link": refs.market_link(name),
        "asset_class": (clean(instrument.get("instrument_class_name")) or "").lower() or None,
        "decimals": decimals,
        "bid": bid,
        "ask": ask,
        "price": price,
        "quote_symbol": _symbol(raw.get("base_symbol")),
        "updated_at": epoch_utc(latest),
        "is_in_holiday": bool(instrument.get("is_in_holiday")),
        "next_holiday_at": epoch_utc(instrument.get("next_holiday_timestamp")),
        "windows": windows,
        "broker_quotes": brokers,
    }


def parse_bars(payload):
    """A bars answer -> OHLC bars, newest first."""
    return [{"time": epoch_utc(bar.get("timestamp")), "open": _price(bar.get("open")), "high": _price(bar.get("high")),
             "low": _price(bar.get("low")), "close": _price(bar.get("close"))}
            for bar in (as_dict(b) for b in as_list(as_dict(payload).get("data")))]


# ---- brokers ---------------------------------------------------------------------------

def broker_guide(page):
    """The data attributes of the page's <broker-guide> element, decoded
    ({} when the page has none). The attribute holds 100 to 400 KB of
    JSON, so it is cut out of the page text rather than parsed as HTML."""
    match = re.search(r"<broker-guide\b([^>]*)>", page or "")
    if not match:
        return {}
    out = {}
    for name, value in re.findall(r'\s([a-z-]+)="([^"]*)"', match.group(1)):
        try:
            out[name] = json.loads(htmllib.unescape(value)) if value else None
        except ValueError:
            out[name] = None
    return out


def _options(fields):
    """The guide's field definitions -> {field: {id: label}} for the
    fields stored as ids."""
    out = {}
    for field in as_list(fields):
        field = as_dict(field)
        table = {}
        for line in str(field.get("data") or "").splitlines():
            key, sep, label = line.partition("=")
            if sep and key.strip():
                table[key.strip()] = _plain(label.replace("<br>", " ").replace("<br/>", " "))
        if table:
            out[field.get("name")] = table
    return out


def _labels(value, table):
    return [table[str(v)] for v in as_list(value) if str(v) in (table or {})]


def _named_links(value):
    """{label: link} -> [{name, link}] (tracking parameters dropped)."""
    return [{"name": clean(name), "link": _without_tracking(link)} for name, link in as_dict(value).items() if clean(name)]


def _site_of(name):
    """'tastyfx.com' / 'forex.com/us' (how the guide prints a website) ->
    'https://tastyfx.com'; None when it is not a host name."""
    name = (clean(name) or "").lower()
    return "https://" + name if re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/[^\s]*)?$", name) else None


def _one_line(value):
    """A short text the guide's staff typed, line breaks and <br> included -> one line."""
    if value is None:
        return None
    return _plain(re.sub(r"<br\s*/?>", " ", str(value))) or None


def parse_broker(listing, guide):
    """One listing of the broker guide. `guide` is the page's data (field
    definitions, regulators, columns)."""
    listing = as_dict(listing)
    brand, broker, data = as_dict(listing.get("brand")), as_dict(listing.get("broker")), as_dict(listing.get("fieldData"))
    options = _options(as_dict(guide).get("fields"))
    regulators = {clean(r.get("code")): clean(r.get("name")) for r in as_list(as_dict(guide).get("regulators")) if isinstance(r, dict)}
    columns = {str(c.get("id")): c for c in as_list(as_dict(guide).get("columns")) if isinstance(c, dict)}
    contacts = as_dict(data.get("contact_options"))
    email = next((v[len("mailto:"):].split("?")[0] for v in contacts.values() if isinstance(v, str) and v.startswith("mailto:")), None)
    phone = next((v[len("tel:"):] for v in contacts.values() if isinstance(v, str) and v.startswith("tel:")), None)
    website = as_dict(data.get("website"))
    employees = to_int(data.get("employed"))
    awards, pairs = as_dict(data.get("awards")), as_dict(data.get("pairs"))
    notes = []
    for column_id, detail in as_dict(listing.get("detail")).items():
        detail = as_dict(detail)
        note = _plain(detail.get("comment"))
        if not note or re.match(r"^S\d+\.?$", note) or note.startswith("{{"):
            continue
        column = as_dict(columns.get(str(column_id)))
        notes.append({"about": clean(column.get("title")) or str(column_id), "note": note,
                      "sources": [s for s in (_without_tracking(x) for x in as_list(detail.get("sources")) if isinstance(x, str))
                                  if s and s.startswith("http")]})
    slug = clean(broker.get("slug"))
    hq_country = (options.get("country") or {}).get(str(data.get("country")))
    return {
        "id": to_int(broker.get("id")),
        "name": clean(brand.get("name")),
        "company": clean(broker.get("title")),
        "slug": slug,
        "link": refs.broker_link(slug),
        "other_names": [n for n in (clean(x) for x in as_list(brand.get("alternate_names"))) if n],
        "logo": clean(as_dict(listing.get("avatarImage")).get("url")),
        "cover_image": clean(as_dict(listing.get("coverImage")).get("url")),
        "status": clean(broker.get("status")),
        "placement": clean(listing.get("placement")) or None,
        "is_licensed_in_country": bool(listing.get("domestically_licensed")),
        "founded": to_int(data.get("founded")),
        "headquarters": {"city": _one_line(data.get("city")), "country": hq_country},
        "ceo": _one_line(data.get("ceo")),
        "employees_count": employees,
        "is_employees_count_approximate": bool(employees and clean(data.get("employed_prefix")) == "~"),
        "regulators": [{"code": clean(code), "name": regulators.get(clean(code)), "link": _without_tracking(link)}
                       for code, link in as_dict(data.get("regulators")).items()],
        "website": _without_tracking(website.get("url")) or _site_of(website.get("name")),
        "email": email,
        "phone": phone,
        "contact_options": _named_links(contacts),
        "contact_hours": _one_line(data.get("contact_hours")),
        "social": _named_links(data.get("social_media")),
        "platforms": _named_links(data.get("platforms")),
        "apps": _named_links(data.get("apps")),
        "account_managers": _named_links(data.get("account_manager")),
        "markets": _labels(data.get("commodities"), options.get("commodities")),
        "pairs_count": to_int(pairs.get("name")),
        "pairs_link": _without_tracking(pairs.get("url")),
        "max_leverage": to_int(data.get("max_leverage")),
        "minimum_trade": (options.get("minimum_trade") or {}).get(str(data.get("minimum_trade"))),
        "commission": _one_line(data.get("commission")),
        "spread_commission": _one_line(data.get("spread_commission")),
        "fees": _one_line(data.get("fees")),
        "fifo": (options.get("fifo") or {}).get(str(data.get("fifo"))),
        "min_deposit": {"amount": _number(num(data.get("min_deposit"))), "currency": clean(data.get("min_deposit_currency"))}
                       if num(data.get("min_deposit")) is not None else None,
        "deposit_options": _labels(data.get("deposit"), options.get("deposit")),
        "base_currencies": _labels(data.get("base_currencies"), options.get("base_currencies")),
        "languages": _labels(data.get("languages"), options.get("languages")),
        "languages_note": _one_line(data.get("languages_alt")),
        "demo_expiration": _one_line(data.get("demo_expiration")),
        "awards_count": to_int(awards.get("name")),
        "awards_link": _without_tracking(awards.get("url")),
        "trade_explorers_count": to_int(as_dict(data.get("explorers")).get("count")),
        "notes": notes,
    }


def parse_brokers(page):
    """A country's broker guide -> the country, and its brokers in the
    site's own order (featured first)."""
    guide = broker_guide(page)
    data = as_dict(guide.get("data-data"))
    view = as_dict(guide.get("data-view-settings"))
    slug = clean(view.get("country"))
    return {
        "country": {"code": refs.COUNTRY_CODES.get(slug), "name": refs.COUNTRY_NAMES.get(slug), "slug": slug,
                    "link": refs.absolute(view.get("base_uri"))},
        "is_sanctioned_country": bool(view.get("sanctioned")),
        "brokers": [parse_broker(listing, data) for listing in as_list(data.get("listings"))],
    }


def parse_broker_profile(page):
    """A broker's profile page -> the broker; None when the page holds none."""
    guide = broker_guide(page)
    listing = guide.get("data-profile-listing")
    return parse_broker(listing, guide.get("data-data")) if isinstance(listing, dict) else None
