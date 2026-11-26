"""Forex Factory transport: plain curl_cffi with chrome TLS. No browser, no
login and no token: every surface answered a fresh session with no cookie
from the pod's own IP on 2026-11-26 (notes/config/forexfactory.md). One
session per request thread on the exit config.FOREXFACTORY_EXIT names; a
retryable failure drops the session, so the retry rides a fresh connection.

Two hosts:

  www.forexfactory.com        the site: JSON calls its own scripts make,
                              server-rendered pages, and flex.php (an HTML
                              block inside an XML envelope)
  mds-api.forexfactory.com    its market data API (instruments, quotes, bars)

What every request carries, and why:

  * `cookie: fftimezone=<zone>` and nothing else. The site puts a visitor
    in the time zone of the IP, and every date it prints follows it; this
    cookie (the one its own Time Zone dialog stores) sets the clock for one
    request, so pages are read in UTC wherever the exit is.
  * No cookie the site set. The calendar's filters, once sent, stick to the
    session cookie (ffsettingshash) and would filter the next calendar page
    this thread loads; the jar is emptied before every request.
  * The headers of the kind of call (PAGE_HEADERS for a navigation,
    XHR_HEADERS for a call a page's script makes, MDS_HEADERS for the
    market data host), as Chrome sent them on 2026-11-26. The page's
    x-csrf-token is left out: every call answered the same without it.

The site answers "no such record" in five ways (2026-11-26):
  event details / history   HTTP 400 {"error": "Invalid event id."}
  explorer overview         HTTP 400 {"error": "invalid request"}
  news comments             HTTP 404 {"error": "Page Not Found"}
  quotes                    HTTP 404 {"data": {"error": "No instruments found."}}
  a page (story, forum, thread, recurring event, member)
                            its own "Notice" page ("Sorry, you've requested
                            an invalid page.") with HTTP 400, 403 or 404
A 403 is therefore read by its page: the Notice is NotFound, anything else
is a block.

Failure taxonomy (scraper_errors, mapped to HTTP by route_glue):
  ForexFactoryUpstreamError  transport failure / 5xx / unexpected body  retryable
  ForexFactoryBlocked        403 / 429 / a challenge page                retryable
  ForexFactoryBadRequest     the site rejected the parameters            never retried
  ForexFactoryNotFound       unknown record                              never retried
"""
import json
import re
import threading
from urllib.parse import parse_qs, urlparse

import config
import egress
from forexfactory.refs import DEFAULT_TIME_ZONE, SITE, time_zone_cookie
from scraper_errors import BadRequest, Blocked, NotFound, UpstreamError
from scraper_utils import pages, retry, sessions

IMPERSONATE = "chrome"
TIMEOUT = 30
BARS_TIMEOUT = 45           # 9,999 bars are 1.7 MB
MDS = "https://mds-api.forexfactory.com"
ENCODING = "cp1252"         # <meta charset="windows-1252">; the header says ISO-8859-1, which browsers read the same way

# A page navigation, as Chrome sent it (samples/pages/*.request.json).
PAGE_HEADERS = {
    "accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,image/jxl,image/avif,image/webp,image/apng,"
               "*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"),
    "priority": "u=0, i",
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "none",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
}
# A call one of the site's own scripts makes (samples/calls/p4-02-www_details_1_150011.request.json).
XHR_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "priority": "u=1, i",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
}
# The market page's calls to the market data host (samples/calls/p17-07-mds_api_bars.request.json).
MDS_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "origin": SITE,
    "priority": "u=1, i",
    "referer": SITE + "/market/eurusd",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-site",
}

CALENDAR_SETTINGS = {"default_view": "this_week"}       # what the calendar's own filter form adds to every POST
SEARCH_FLOODED = "Search flooded"                        # the search page's own "try again in a few moments"


class ForexFactoryUpstreamError(UpstreamError):
    """Transport failure, 5xx or an unexpected payload — retryable."""


class ForexFactoryBlocked(ForexFactoryUpstreamError, Blocked):
    """403 / 429, a challenge page or a flooded search — retryable."""


class ForexFactoryBadRequest(BadRequest):
    """The site rejected the parameters — never retried."""


class ForexFactoryNotFound(NotFound):
    """No such event, story, forum, thread, member, instrument or broker — never retried."""


# ---- sessions ------------------------------------------------------------------------

# One curl session per request thread (a curl handle must not be shared
# across threads). The calls are stateless: no cookie or token is carried.
_local = threading.local()


def _session():
    return sessions.thread_session(
        _local, lambda: egress.exit_session(config.FOREXFACTORY_EXIT, impersonate=IMPERSONATE))


def _drop_session():
    """Close the thread's session so the retry rides a fresh connection / exit."""
    sessions.drop(_local)


def _retrying(fn):
    """fn() under the shared retry policy: only ForexFactoryUpstreamError
    (Blocked included) is retried; NotFound and BadRequest surface at once."""
    return retry.run(fn, config, ForexFactoryUpstreamError, lambda e: _drop_session())


# ---- one request ---------------------------------------------------------------------

def _send(method, url, label, headers, zone=None, timeout=TIMEOUT, **kw):
    """One request with an empty cookie jar and the clock cookie -> the response."""
    sess = _session()
    try:
        sess.cookies.clear()
    except Exception:
        pass
    sent = {**headers, "cookie": time_zone_cookie(zone or DEFAULT_TIME_ZONE)}
    try:
        return sess.request(method, url, headers=sent, timeout=timeout, **kw)
    except Exception as e:
        raise ForexFactoryUpstreamError(f"request failed for {label}: {type(e).__name__}: {e}")


def _text(resp):
    return resp.content.decode(ENCODING, "replace")


def _is_notice(text):
    """The site's own "Notice" page (an unknown record, or one a guest may not open)."""
    return pages.page_title(text).startswith("Notice")


def _refuse(resp, text, label):
    """Raise for a response that is not the answer: a challenge or a 403 /
    429 is a block, anything else an upstream error."""
    status = resp.status_code
    if pages.is_challenged(status, resp.headers, text) or status in (401, 403, 429):
        raise ForexFactoryBlocked(f"HTTP {status} for {label}")
    raise ForexFactoryUpstreamError(f"HTTP {status} for {label}: {text[:120]!r}")


def _error_message(text):
    """The message of the site's JSON error bodies: {"error": "..."} or
    {"data": {"error": "...", "errors": {...}}}."""
    try:
        body = json.loads(text)
    except ValueError:
        return ""
    if isinstance(body, dict):
        inner = body.get("data") if isinstance(body.get("data"), dict) else body
        message = inner.get("error") or body.get("message")
        if isinstance(message, str):
            return message[:200]
    return ""


def _page(path, label, params=None, zone=None, final=False):
    """GET a page -> its HTML (and the address it ended on with final=True).
    The site's Notice page -> NotFound."""
    def once():
        resp = _send("GET", SITE + path, label, PAGE_HEADERS, zone=zone, params=params)
        text = _text(resp)
        if pages.is_challenged(resp.status_code, resp.headers, text):
            raise ForexFactoryBlocked(f"challenge page for {label}")
        if _is_notice(text):
            raise ForexFactoryNotFound(f"{label} not found")
        if resp.status_code != 200:
            _refuse(resp, text, label)
        if "<html" not in text[:2000].lower():
            raise ForexFactoryUpstreamError(f"{label} answered no page: {text[:120]!r}")
        return (text, str(resp.url)) if final else text
    return _retrying(once)


def _json(method, url, label, headers, not_found=(), bad_request=(), zone=None, timeout=TIMEOUT, **kw):
    """A JSON call -> the decoded body. A status in `not_found` raises
    NotFound, one in `bad_request` BadRequest with the site's message."""
    def once():
        resp = _send(method, url, label, headers, zone=zone, timeout=timeout, **kw)
        text = _text(resp)
        status = resp.status_code
        if status in not_found:
            raise ForexFactoryNotFound(f"{label} not found")
        if status in bad_request:
            raise ForexFactoryBadRequest(_error_message(text) or f"the site rejected {label}")
        if status != 200:
            _refuse(resp, text, label)
        try:
            return json.loads(text)
        except ValueError:
            if pages.is_challenged(status, resp.headers, text):
                raise ForexFactoryBlocked(f"challenge page for {label}")
            raise ForexFactoryUpstreamError(f"non-JSON answer for {label}: {text[:120]!r}")
    return _retrying(once)


def _xhr(referer, post=False, **extra):
    headers = {**XHR_HEADERS, "referer": SITE + referer, **extra}
    if post:
        headers["origin"] = SITE
    return headers


# ---- the calendar ----------------------------------------------------------------------

def fetch_calendar(begin, end, currencies, impacts, event_types, zone=None):
    """The calendar from `begin` to `end` (ISO days; both empty = the site's
    "this week") with every filter named, as the calendar's own filter form
    posts it. The answer holds at most 62 days."""
    body = {**CALENDAR_SETTINGS, "impacts": impacts, "event_types": event_types, "currencies": currencies,
            "begin_date": begin or "", "end_date": end or ""}
    label = f"calendar {begin or 'this week'}..{end or ''}"
    payload = _json("POST", SITE + "/calendar/apply-settings/1", label,
                    _xhr("/calendar", post=True, **{"content-type": "application/json"}),
                    params={"navigation": 0}, data=json.dumps(body), zone=zone)
    if not isinstance(payload, dict) or not isinstance(payload.get("days"), list):
        raise ForexFactoryUpstreamError(f"{label} answered no days: {str(payload)[:120]!r}")
    return payload


def fetch_event_details(event_id):
    """What the calendar shows when a row is opened: {specs, history,
    linked_threads, related_stories}. Unknown id -> NotFound."""
    payload = _json("GET", f"{SITE}/calendar/details/1-{event_id}", f"event {event_id}", _xhr("/calendar"),
                    not_found=(400, 404))
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or "specs" not in data:
        raise ForexFactoryUpstreamError(f"event {event_id} answered no details: {str(payload)[:120]!r}")
    return data


def fetch_event_page(event_id):
    """The calendar page of the event's own day, narrowed to that event
    (/calendar?findevent=<id> redirects there) -> its HTML. For an unknown
    id the site does not redirect and shows this week instead: NotFound."""
    text, final = _page("/calendar", f"event {event_id}", params={"findevent": event_id}, final=True)
    if parse_qs(urlparse(final).query).get("event") != [str(event_id)]:
        raise ForexFactoryNotFound(f"event {event_id} not found")
    return text


def fetch_event_history(event_id, limit):
    """Every release of the event's series up to `limit`, oldest first, with
    the release times ahead. Unknown id -> NotFound."""
    payload = _json("GET", f"{SITE}/calendar/graph/{event_id}", f"history of event {event_id}", _xhr("/calendar"),
                    params={"limit": limit, "site_id": 1}, not_found=(400, 404))
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ForexFactoryUpstreamError(f"history of event {event_id} answered no data: {str(payload)[:120]!r}")
    return payload


def fetch_event_series(series):
    """A recurring event's own page (/calendar/511 redirects to its slug) -> HTML."""
    return _page(f"/calendar/{series}", f"recurring event {series}")


def fetch_event_search(query):
    """The calendar search box's suggestions: at most 15 recurring events."""
    payload = _json("GET", SITE + "/calendar/search", f"event search {query!r}", _xhr("/calendar"),
                    params={"solo": 1, "q": query})
    if not isinstance(payload, list):
        raise ForexFactoryUpstreamError(f"event search {query!r} answered no list: {str(payload)[:120]!r}")
    return payload


# ---- news ------------------------------------------------------------------------------

def fetch_news_block(settings, more):
    """The news page's main block with its settings (category, sort_by,
    sort_period, instrument, calendar_event ...). `more` is how many times
    "More" was pressed: the answer is cumulative (30, 90, 270, 500 rows)."""
    params = {"more": more, **settings}
    payload = _json("GET", SITE + "/news/block/1000", "news list", _xhr("/news"), params=params)
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ForexFactoryUpstreamError(f"news list answered no items: {str(payload)[:120]!r}")
    return payload


def fetch_news_story(story_id):
    """A story's page (the bare id redirects to its slug) -> HTML."""
    return _page(f"/news/{story_id}", f"story {story_id}")


def fetch_news_comments(story_id):
    """Every comment of a story, replies included -> the HTML block."""
    payload = _json("POST", f"{SITE}/news/{story_id}/comments", f"comments of story {story_id}",
                    _xhr(f"/news/{story_id}", post=True), not_found=(400, 404))
    block = payload.get("comments") if isinstance(payload, dict) else None
    if not isinstance(block, str):
        raise ForexFactoryUpstreamError(f"comments of story {story_id} answered no block: {str(payload)[:120]!r}")
    return block


# ---- search ----------------------------------------------------------------------------

def _search_page(params, label):
    def once():
        resp = _send("GET", SITE + "/search", label, PAGE_HEADERS, params=params)
        text = _text(resp)
        if resp.status_code != 200 or pages.is_challenged(resp.status_code, resp.headers, text):
            if _is_notice(text):
                raise ForexFactoryNotFound(f"{label} not found")
            _refuse(resp, text, label)
        if SEARCH_FLOODED in text:
            raise ForexFactoryBlocked(f"the site's search is flooded ({label})")
        match = re.search(r"searchid=(\d+)", urlparse(str(resp.url)).query)
        return text, (match.group(1) if match else None)
    return _retrying(once)


def fetch_search(provider, query, options):
    """Run a search (provider News / Forum) -> (HTML of its first page, the
    search id the site redirected to, None when nothing matched)."""
    params = [("do", "process"), ("provider", provider), ("searchquery", query), *options]
    return _search_page(params, f"{provider.lower()} search {query!r}")


def fetch_search_results(search_id, page):
    """A later page of a search already run -> (HTML, its id)."""
    return _search_page({"searchid": search_id, "page": page}, f"search {search_id} page {page}")


# ---- forums ----------------------------------------------------------------------------

def fetch_forums():
    return _page("/forums", "forums")


def fetch_forum(forum_id, sort, order, page):
    """One page of a forum's threads (40 a page). Unknown forum -> NotFound."""
    params = {"sort": sort, "order": order}
    if page > 1:
        params["page"] = page
    return _page(f"/forum/{forum_id}", f"forum {forum_id}", params=params)


def fetch_thread(thread, page):
    """One page of a thread's posts (20 a page); `thread` is an id or
    'post/<id>'. Unknown thread -> NotFound."""
    return _page(f"/thread/{thread}", f"thread {thread}", params={"page": page} if page > 1 else None)


# ---- flex blocks -----------------------------------------------------------------------

def fetch_flex(block, options, more, referer):
    """One of the site's "flex" blocks (trades feed, leaderboard, positions,
    forum threads) with its options, as the block's own form posts it ->
    the block's HTML. `more`=1 is the block after "More" (its full length)."""
    key = f"flex[{block}]"
    data = [("do", "saveoptions"), ("setdefault", "no"), ("ignoreinput", "no"),
            (f"{key}[idSuffix]", ""), (f"{key}[_flexForm_]", "flexForm")]
    for name, value in options:
        if isinstance(value, (list, tuple)):
            data += [(f"{key}[{name}][]", item) for item in value]
        else:
            data.append((f"{key}[{name}]", value))
    label = f"block {block}"

    def once():
        resp = _send("POST", SITE + "/flex.php", label, _xhr(referer, post=True),
                     params={"more": more} if more else None, data=data)
        text = _text(resp)
        if resp.status_code != 200:
            _refuse(resp, text, label)
        match = re.search(r"<flex><!\[CDATA\[(.*)\]\]></flex>", text, re.S)
        if not match:
            if pages.is_challenged(resp.status_code, resp.headers, text):
                raise ForexFactoryBlocked(f"challenge page for {label}")
            raise ForexFactoryUpstreamError(f"{label} answered no block: {text[:120]!r}")
        return match.group(1)
    return _retrying(once)


# ---- traders ---------------------------------------------------------------------------

def fetch_member(username):
    """A member's profile page -> HTML. Unknown member -> NotFound."""
    return _page(f"/{username}", f"trader {username}")


def fetch_explorer_overview(explorer_id):
    """A Trade Explorer's overview tab (performance by period, latest closed
    trades) -> its HTML. Unknown explorer -> NotFound."""
    payload = _json("GET", SITE + "/explorerapi.php", f"explorer {explorer_id}", _xhr("/trades"),
                    params={"content": "overview", "id": explorer_id}, not_found=(400, 404))
    block = payload.get("html") if isinstance(payload, dict) else None
    if not isinstance(block, str):
        raise ForexFactoryUpstreamError(f"explorer {explorer_id} answered no block: {str(payload)[:120]!r}")
    return block


# ---- market data -----------------------------------------------------------------------

def _mds(path, label, params=None, **kw):
    return _json("GET", MDS + path, label, MDS_HEADERS, params=params, **kw)


def fetch_instrument_list():
    """Every instrument of the market pages (95 on 2026-11-26)."""
    rows = (_mds("/instrument-list", "instrument list") or {}).get("data")
    if not isinstance(rows, list):
        raise ForexFactoryUpstreamError("instrument list answered no rows")
    return rows


def fetch_quotes(names):
    """Quotes of up to 32 instruments by the site's names ('EUR/USD').
    Names the site does not know are left out; none known -> NotFound."""
    rows = (_mds("/instruments", f"quotes {','.join(names)[:60]}", params={"instruments": ",".join(names)},
                 not_found=(404,), bad_request=(400, 422)) or {}).get("data")
    if not isinstance(rows, list):
        raise ForexFactoryUpstreamError("quotes answered no rows")
    return rows


def fetch_bars(name, interval, start, end, limit):
    """OHLC bars newest first, at most 9,999; `start` / `end` are epoch
    seconds (end=0: up to now)."""
    params = {"instrument": name, "interval": interval, "per_page": limit, "extra_fields": ""}
    if start is not None:
        params["from"] = start
    params["to"] = end if end is not None else 0
    payload = _mds("/bars", f"bars {name} {interval}", params=params, bad_request=(400, 422), timeout=BARS_TIMEOUT)
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ForexFactoryUpstreamError(f"bars {name} answered no rows: {str(payload)[:120]!r}")
    return payload


# ---- brokers ---------------------------------------------------------------------------

def fetch_brokers(country):
    """The broker guide of a country (its slug) -> HTML. A slug the site
    does not know is redirected to the visitor's own country: NotFound."""
    text, final = _page(f"/brokers/{country}", f"brokers of {country}", final=True)
    if urlparse(final).path.rstrip("/") != f"/brokers/{country}":
        raise ForexFactoryNotFound(f"no broker guide for {country}")
    return text


def fetch_broker(slug):
    """A broker's profile page -> HTML. An unknown slug is redirected to
    the visitor's country guide: NotFound."""
    text, final = _page(f"/brokers/profile/{slug}", f"broker {slug}", final=True)
    if urlparse(final).path.rstrip("/") != f"/brokers/profile/{slug}":
        raise ForexFactoryNotFound(f"broker {slug} not found")
    return text
