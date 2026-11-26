"""The /forexfactory/* endpoint functions (route_glue's route_table calls
them with the schema's loaded kwargs).

Caching (cache.cached_call) sits here, on shared upstream pieces as well
as on the answers, so endpoints that read the same thing pay one fetch:

  forexfactory.news_block    the cumulative news block: every page of
                             news/list is a slice of one answer
  forexfactory.search_first  a search's first page with the id the site
                             issued for it: later pages reuse the id
  forexfactory.instruments   the instrument list: instruments/list, and the
                             name lookup of quote, history and news/list
  forexfactory.series        a recurring event's page -> its latest release
  forexfactory.thread_id     a post link -> its thread

Paging. The site pages three ways and all are offered as `page`:
  * forum, thread and search pages are real pages (40, 20 and 20 rows)
  * the news block is cumulative ("More" returns everything so far, up to
    500 stories): a page is cut out of the smallest answer that holds it
  * a thread page past the end is answered by the site with the last
    page, a forum page past the end with no rows: both are an empty page
"""
from datetime import date, datetime, timedelta, timezone

import config
from cache import cached_call
from forexfactory import cache_config as ttl
from forexfactory import parsers, refs
from forexfactory.fetch import (ForexFactoryBadRequest, ForexFactoryNotFound, ForexFactoryUpstreamError, fetch_bars,
                                fetch_broker, fetch_brokers, fetch_calendar, fetch_event_details, fetch_event_history,
                                fetch_event_page, fetch_event_search, fetch_event_series, fetch_explorer_overview,
                                fetch_flex, fetch_forum, fetch_forums, fetch_instrument_list, fetch_member,
                                fetch_news_block, fetch_news_comments, fetch_news_story, fetch_quotes, fetch_search,
                                fetch_search_results, fetch_thread)
from scraper_utils import fanout

NEWS_PAGE_SIZE = 30
NEWS_BLOCK_SIZES = (30, 90, 270, 500)       # rows the news block holds after 0, 1, 2 and 3 presses of "More" (2026-11-26)
FORUM_BLOCK = "Forum_forumsLeft1"
TRADES_FEED_BLOCK = "Trades/Activity_tradesActivity"
LEADERBOARD_BLOCK = "Trades/Leaderboard_tradesLeaderboard"
POSITIONS_BLOCK = "Trades/Positions_tradesPositions"

_ALL_CURRENCIES = list(refs.CURRENCIES.values())
_ALL_IMPACTS = list(refs.IMPACTS.values())
_ALL_EVENT_TYPES = list(refs.EVENT_TYPES.values())
_LEADERBOARD_NAMES = {token: name for name, token in refs.LEADERBOARD_PERIODS.items()}


def _parallel(fns):
    return fanout.per_call(fns, config.FOREXFACTORY_WORKERS)


# ---- events ----------------------------------------------------------------------------

def _calendar_ttl(data, result):
    """A range that ended two days ago or more only changes with a revision."""
    end = (result or {}).get("date_to")
    try:
        ended = datetime.strptime(end, "%Y-%m-%d").date() if end else None
    except ValueError:
        ended = None
    if ended and ended < date.today() - timedelta(days=2):
        return ttl.CALENDAR_PAST_CACHE
    return ttl.CALENDAR_LIVE_CACHE


def _events_list(**data):
    zone = data.get("timezone") or refs.DEFAULT_TIME_ZONE
    start, end = data.get("date_from"), data.get("date_to")
    start, end = start or end, end or start
    currencies, impacts, kinds = data.get("currencies"), data.get("impacts"), data.get("event_types")
    payload = fetch_calendar(
        start, end,
        [refs.CURRENCIES[c] for c in currencies] if currencies else _ALL_CURRENCIES,
        [refs.IMPACTS[i] for i in impacts] if impacts else _ALL_IMPACTS,
        [refs.EVENT_TYPES[k] for k in kinds] if kinds else _ALL_EVENT_TYPES,
        zone=zone)
    if not parsers.calendar_zone_matches(payload, zone):
        raise ForexFactoryBadRequest(f"timezone: the site did not answer in {zone}; use another time zone name.")
    calendar = parsers.parse_calendar(payload, zone)
    return {
        "date_from": calendar["date_from"],
        "date_to": calendar["date_to"],
        "timezone": "UTC" if zone == refs.DEFAULT_TIME_ZONE else zone,
        "currencies": currencies,
        "impacts": impacts,
        "event_types": kinds,
        "count": len(calendar["events"]),
        "events": calendar["events"],
    }


def events_list(**data):
    return cached_call("forexfactory.events_list", data, _events_list, _calendar_ttl)


def _series_latest(series):
    """A recurring event's latest release id (its next one when it has had none)."""
    record = parsers.parse_event_series(fetch_event_series(series))
    release = record.get("latest_release") or record.get("next_release")
    if not release or not release.get("id"):
        raise ForexFactoryNotFound(f"recurring event {series} has no release")
    return {"event_id": release["id"]}


def _event_id(event):
    """The schema's `event` -> a release id ('series:511' -> its latest release)."""
    if str(event).startswith("series:"):
        series = str(event).split(":", 1)[1]
        return cached_call("forexfactory.series", {"series": series}, _series_latest, ttl.EVENT_SERIES_CACHE)["event_id"]
    return int(event)


def _events_details(event):
    event_id = _event_id(event)
    details, page = _parallel([lambda: fetch_event_details(event_id), lambda: fetch_event_page(event_id)])
    row = parsers.parse_event_row(page, event_id) or parsers.parse_event({"id": event_id})
    row["link"] = row["link"] or refs.event_link(event_id)
    # the row sits under `event`: flat, its `previous` figure would read as the route layer's page link
    return {"event": row, **parsers.parse_event_details(details)}


def events_details(**data):
    return cached_call("forexfactory.events_details", data, _events_details, ttl.EVENT_CACHE)


def _events_history(event, limit):
    event_id = _event_id(event)
    history = parsers.parse_event_history(fetch_event_history(event_id, limit))
    series = history["series_id"]
    return {
        "event_id": event_id,
        "series": {"id": series, "link": f"{refs.SITE}/calendar/{series}"} if series else None,
        "interval": history["interval"],
        "decimals": history["decimals"],
        "count": len(history["releases"]),
        "has_more": history["has_more"],
        "releases": history["releases"],
    }


def events_history(**data):
    return cached_call("forexfactory.events_history", data, _events_history, ttl.EVENT_CACHE)


def _events_search(query):
    results = parsers.parse_event_search(fetch_event_search(query))
    return {"query": query, "count": len(results), "results": results}


def events_search(**data):
    return cached_call("forexfactory.events_search", data, _events_search, ttl.EVENT_SEARCH_CACHE)


# ---- instruments (shared) --------------------------------------------------------------

def _fetch_instruments():
    return {"instruments": [parsers.parse_instrument(row) for row in fetch_instrument_list()]}


def _instruments():
    return cached_call("forexfactory.instruments", {}, _fetch_instruments, ttl.INSTRUMENTS_CACHE)["instruments"]


def _instrument_name(key):
    """The schema's instrument key ('EURUSD') -> the site's name ('EUR/USD'); None when the site has none."""
    return next((row["name"] for row in _instruments() if row["symbol"] == key), None)


def _known_instrument(key, param):
    name = _instrument_name(key)
    if name is None:
        raise ValueError(f"{param}: {key} is not an instrument of the site (instruments/list has them all).")
    return name


# ---- news ------------------------------------------------------------------------------

def _news_block(**block):
    settings = {"category": block["category"], "display_format": "headlines", "display_items": NEWS_PAGE_SIZE,
                "sort_by": block["sort"], "sort_period": block["period"], "stream": "false",
                "instrument": block["instrument"] or "", "related_story": 0,
                "calendar_event": block["event"] or 0, "ebase_event": block["series"] or 0}
    stories, has_more = parsers.parse_news_list(fetch_news_block(settings, block["more"]))
    return {"stories": stories, "has_more": has_more}


def _news_list(**data):
    page, event = data["page"], data.get("event")
    wanted = page * NEWS_PAGE_SIZE
    more = next((index for index, size in enumerate(NEWS_BLOCK_SIZES) if wanted <= size), len(NEWS_BLOCK_SIZES) - 1)
    instrument = _known_instrument(data["instrument"], "instrument") if data.get("instrument") else None
    is_series = bool(event) and str(event).startswith("series:")
    block = {"category": refs.NEWS_CATEGORIES[data["category"]], "sort": data["sort"], "period": data.get("period") or "12h",
             "instrument": instrument, "event": None if is_series or not event else int(event),
             "series": int(str(event).split(":", 1)[1]) if is_series else None, "more": more}
    answer = cached_call("forexfactory.news_block", block, _news_block, ttl.NEWS_LIST_CACHE)
    stories = answer["stories"]
    rows = stories[wanted - NEWS_PAGE_SIZE:wanted]
    has_next = len(stories) > wanted or (answer["has_more"] and len(stories) >= wanted and wanted < NEWS_BLOCK_SIZES[-1])
    return {
        "category": data["category"],
        "sort": data["sort"],
        "period": data.get("period"),
        "instrument": instrument,
        "pagination": {"page": page, "items_per_page": NEWS_PAGE_SIZE, "total_pages": None, "total_count": None,
                       "has_next": bool(has_next)},
        "stories": rows,
    }


def news_list(**data):
    return _news_list(**data)


def _news_details(story):
    record = parsers.parse_news_story(fetch_news_story(story))
    if not record.get("id"):
        raise ForexFactoryUpstreamError(f"story {story} answered a page without a story")
    return record


def news_details(**data):
    return cached_call("forexfactory.news_details", data, _news_details, ttl.NEWS_STORY_CACHE)


def _news_comments(story):
    parsed = parsers.parse_news_comments(fetch_news_comments(story))
    return {"story_id": parsed["story_id"] or int(story), "story_link": parsed["story_link"],
            "count": parsed["comments_count"], "comments": parsed["comments"]}


def news_comments(**data):
    return cached_call("forexfactory.news_comments", data, _news_comments, ttl.NEWS_COMMENTS_CACHE)


# ---- search (news and forum) -----------------------------------------------------------

def _search_first(provider, query, options):
    page, search_id = fetch_search(provider, query, [tuple(pair) for pair in options])
    return {"search_id": search_id, "first": parsers.parse_search(page)}


def _search(provider, query, options, page):
    """One page of a search. The first page comes with the search id the
    site issued; a later page is asked by that id. An id the site has
    dropped answers no rows: the search is run again once."""
    key = {"provider": provider, "query": query, "options": [list(pair) for pair in options]}
    first = cached_call("forexfactory.search_first", key, _search_first, ttl.SEARCH_ID_CACHE)
    found = first["first"]
    if page == 1 or not first["search_id"] or page > found["total_pages"]:
        return found, (found["results"] if page == 1 else [])
    rows = parsers.parse_search(fetch_search_results(first["search_id"], page)[0])["results"]
    if not rows:
        first = cached_call("forexfactory.search_first", key, _search_first, ttl.SEARCH_ID_CACHE, refresh=True)
        found = first["first"]
        if first["search_id"] and page <= found["total_pages"]:
            rows = parsers.parse_search(fetch_search_results(first["search_id"], page)[0])["results"]
    return found, rows


def _search_pagination(found, page):
    return {"page": page, "items_per_page": parsers.SEARCH_PAGE_SIZE, "total_pages": found["total_pages"],
            "total_count": found["total_count"]}


def _news_search(**data):
    categories = data.get("categories")
    options = [("advanced", 1)]
    options += [(f"search[News][Categories][{refs.NEWS_CATEGORIES[c]}]", 1)
                for c in (categories or [c for c in refs.NEWS_CATEGORIES if c != "all"])]
    options += [("search[News][SearchIn]", refs.SEARCH_IN[data["search_in"]]),
                ("search[News][SortBy]", refs.SEARCH_SORTS[data["sort"]])]
    found, rows = _search("News", data["query"], options, data["page"])
    counts = found["counts"] or {}
    return {
        "query": data["query"],
        "categories": categories,
        "search_in": data["search_in"],
        "sort": data["sort"],
        "stories_count": counts.get("stories", found["total_count"] if data["search_in"] == "stories" else None),
        "comments_count": counts.get("comments", found["total_count"] if data["search_in"] == "comments" else None),
        "pagination": _search_pagination(found, data["page"]),
        "results": rows,
    }


def news_search(**data):
    return cached_call("forexfactory.news_search", data, _news_search, ttl.SEARCH_CACHE)


def _thread_id(thread):
    """The schema's `thread` -> a thread id ('post/16021538' -> the thread that post is in)."""
    if not str(thread).startswith("post/"):
        return int(thread)

    def lookup(post):
        found = parsers.parse_thread(fetch_thread(post, 1))["thread"]["id"]
        if not found:
            raise ForexFactoryNotFound(f"thread of {post} not found")
        return {"thread_id": found}
    return cached_call("forexfactory.thread_id", {"post": str(thread)}, lookup, ttl.THREAD_ID_CACHE)["thread_id"]


def _threads_search(**data):
    forums = data.get("forums")
    options = [("advanced", 1)]
    options += [(f"search[Forum][Forums][{forum}]", 1) for forum in (forums or refs.SEARCHABLE_FORUMS)]
    options += [("search[Forum][SearchIn]", refs.FORUM_SEARCH_IN[data["search_in"]]),
                ("search[Forum][SortBy]", refs.SEARCH_SORTS[data["sort"]])]
    if data.get("date_from"):
        options.append(("search[Forum][DateRange][from]", data["date_from"]))
    if data.get("date_to"):
        options.append(("search[Forum][DateRange][to]", data["date_to"]))
    thread_id = _thread_id(data["thread"]) if data.get("thread") else None
    if thread_id:
        options.append(("search[Forum][ThreadSearch]", thread_id))
    found, rows = _search("Forum", data["query"], options, data["page"])
    counts = found["counts"] or {}
    return {
        "query": data["query"],
        "forums": [{"id": int(f), "name": refs.FORUMS[int(f)][1]} for f in forums] if forums else None,
        "search_in": data["search_in"],
        "sort": data["sort"],
        "date_from": data.get("date_from"),
        "date_to": data.get("date_to"),
        "thread_id": thread_id,
        "threads_count": counts.get("threads", found["total_count"] if data["search_in"] == "threads" else None),
        "replies_count": counts.get("replies", found["total_count"] if data["search_in"] == "replies" else None),
        "pagination": _search_pagination(found, data["page"]),
        "results": rows,
    }


def threads_search(**data):
    return cached_call("forexfactory.threads_search", data, _threads_search, ttl.SEARCH_CACHE)


# ---- forums ----------------------------------------------------------------------------

def _forums_list():
    forums = parsers.parse_forums(fetch_forums())
    if not forums:
        raise ForexFactoryUpstreamError("the forums page answered no forum directory")
    return {"count": len(forums), "forums": forums}


def forums_list(**data):
    return cached_call("forexfactory.forums_list", data, _forums_list, ttl.FORUMS_CACHE)


def _forums_threads(forum, sort, order, page):
    parsed = parsers.parse_forum(fetch_forum(forum, refs.FORUM_SORTS[sort], order, page))
    threads = parsed["threads"]
    past_end = not threads and page > 1
    return {
        "forum": parsed["forum"],
        "sort": sort,
        "order": order,
        "pagination": {"page": page, "items_per_page": parsers.FORUM_PAGE_SIZE,
                       "total_pages": None if past_end else max(parsed["total_pages"], page),
                       "total_count": None, **({"has_next": False} if past_end else {})},
        "threads": threads,
    }


def forums_threads(**data):
    return cached_call("forexfactory.forums_threads", data, _forums_threads, ttl.FORUM_PAGE_CACHE)


def _threads_list(sort, period, forum, format):
    token = refs.THREAD_SORTS[sort]
    window = refs.THREAD_PERIODS[period or "24h"]
    options = [("forum", forum or "all"), ("format", format), ("items", ""), ("sort", token), ("period", window)]
    rows = parsers.parse_threads_block(fetch_flex(FORUM_BLOCK, options, 1, "/forums"))
    return {
        "sort": sort,
        "period": period,
        "forum": {"id": int(forum), "name": refs.FORUMS[int(forum)][1], "link": refs.forum_link(forum)} if forum else None,
        "format": format,
        "count": len(rows),
        "results": rows,
    }


def threads_list(**data):
    return cached_call("forexfactory.threads_list", data, _threads_list, ttl.FORUM_PAGE_CACHE)


def _threads_posts(thread, page):
    thread_id = _thread_id(thread)
    parsed = parsers.parse_thread(fetch_thread(str(thread_id), page))
    served = parsed["served_page"]
    past_end = served != page          # the site answers a page past the end with the last page
    return {
        "thread": parsed["thread"],
        "pagination": {"page": page, "items_per_page": parsers.THREAD_PAGE_SIZE,
                       "total_pages": served if past_end else max(parsed["total_pages"], page), "total_count": None},
        "posts": [] if past_end else parsed["posts"],
    }


def threads_posts(**data):
    return cached_call("forexfactory.threads_posts", data, _threads_posts, ttl.THREAD_PAGE_CACHE)


# ---- trades ----------------------------------------------------------------------------

def _trades_list(trade_type, account_type, instruments):
    options = [("trades/tradetype", trade_type), ("trades/accounttype", account_type), ("mirs", "0"), ("buddies", "off")]
    if instruments:
        options.append(("trades/instruments", list(instruments)))
    trades = parsers.parse_trades_feed(fetch_flex(TRADES_FEED_BLOCK, options, 1, "/trades"))
    return {"trade_type": trade_type, "account_type": account_type, "instruments": instruments,
            "count": len(trades), "trades": trades}


def trades_list(**data):
    return cached_call("forexfactory.trades_list", data, _trades_list, ttl.TRADES_FEED_CACHE)


def _trades_positions():
    positions = parsers.parse_positions(fetch_flex(POSITIONS_BLOCK, [("trades/positions/type", "dual")], 1, "/trades"))
    if not positions:
        raise ForexFactoryUpstreamError("the positions block answered no instrument")
    return {"count": len(positions), "positions": positions}


def trades_positions(**data):
    return cached_call("forexfactory.trades_positions", data, _trades_positions, ttl.TRADES_STATS_CACHE)


def _trades_leaderboard(period, account_type):
    options = [("trades/period", refs.LEADERBOARD_PERIODS[period]), ("trades/accounttype", account_type)]
    title, rows = parsers.parse_leaderboard(fetch_flex(LEADERBOARD_BLOCK, options, 1, "/trades"))
    return {"period": period, "account_type": account_type, "title": title, "count": len(rows), "results": rows}


def trades_leaderboard(**data):
    return cached_call("forexfactory.trades_leaderboard", data, _trades_leaderboard, ttl.TRADES_STATS_CACHE)


# ---- traders ---------------------------------------------------------------------------

def _account(account, overview):
    """A Trade Explorer account: what the profile shows per period (equity,
    unrealized) joined with the overview tab (entries, exits, lots)."""
    overview = overview or {}
    by_period = {row["period"]: dict(row) for row in account.get("statistics") or []}
    for row in overview.get("performance") or []:
        merged = by_period.setdefault(row["period"], {"period": row["period"], "equity": None, "unrealized": None})
        for key, value in row.items():
            if value is not None or key not in merged:
                merged[key] = value
    order = ("today", "this_week", "this_month", "this_year", "all_time")
    performance = [{"period": period, "return_percent": row.get("return_percent"), "profit": row.get("profit"),
                    "pips": row.get("pips"), "equity": row.get("equity"), "unrealized": row.get("unrealized"),
                    "entries_count": row.get("entries_count"), "exits_count": row.get("exits_count"),
                    "lots": row.get("lots")}
                   for period, row in sorted(by_period.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)]
    return {
        "id": account.get("id"),
        "number": account.get("number"),
        "name": account.get("name"),
        "type": account.get("type"),
        "account_type": overview.get("account_type"),
        "masked_account_number": account.get("masked_account_number"),
        "link": account.get("link"),
        "broker": overview.get("broker"),
        "balance": overview.get("balance"),
        "unrealized": overview.get("unrealized"),
        "equity": overview.get("equity"),
        "last_sync_ago": account.get("last_sync_ago"),
        "performance": performance,
        "latest_closed_trades": overview.get("latest_closed_trades") or [],
    }


def _overview(explorer_id):
    return parsers.parse_explorer_overview(fetch_explorer_overview(explorer_id))


def _traders_details(trader):
    member = parsers.parse_member(fetch_member(trader))
    if not member.get("username"):
        raise ForexFactoryNotFound(f"trader {trader} not found")
    accounts = member.pop("accounts")
    lookups = [fanout.soft(lambda explorer=a["id"]: _overview(explorer), None, (ForexFactoryUpstreamError, ForexFactoryNotFound))
               if a.get("id") else (lambda: None) for a in accounts]
    overviews = _parallel(lookups)
    return {**member, "accounts_count": len(accounts),
            "accounts": [_account(account, overview) for account, overview in zip(accounts, overviews)]}


def traders_details(**data):
    return cached_call("forexfactory.traders_details", data, _traders_details, ttl.TRADER_CACHE)


# ---- market data -----------------------------------------------------------------------

def instruments_list(asset_class=None):
    rows = [row for row in _instruments() if not asset_class or row["asset_class"] == asset_class]
    return {"asset_class": asset_class, "count": len(rows), "instruments": rows}


def _instruments_quote(instruments):
    names = {key: _instrument_name(key) for key in instruments}
    unknown = [key for key, name in names.items() if name is None]
    if unknown:
        raise ForexFactoryNotFound(f"no instrument named {', '.join(unknown)} (instruments/list has them all)")
    found = {quote["name"]: quote for quote in (parsers.parse_quote(row) for row in fetch_quotes(list(names.values())))}
    quotes = [found[name] for name in names.values() if name in found]
    return {"count": len(quotes), "quotes": quotes}


def instruments_quote(**data):
    return cached_call("forexfactory.instruments_quote", data, _instruments_quote, ttl.QUOTES_CACHE)


def _instruments_history(instrument, interval, date_from, date_to, limit):
    name = _instrument_name(instrument)
    if name is None:
        raise ForexFactoryNotFound(f"no instrument named {instrument} (instruments/list has them all)")
    interval = interval.upper()
    bars = parsers.parse_bars(fetch_bars(name, interval, date_from, date_to, limit))
    return {
        "instrument": {"name": name, "symbol": instrument, "link": refs.market_link(name)},
        "interval": interval,
        "date_from": _iso(date_from),
        "date_to": _iso(date_to),
        "count": len(bars),
        "bars": bars,
    }


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if epoch is not None else None


def instruments_history(**data):
    return cached_call("forexfactory.instruments_history", data, _instruments_history, ttl.BARS_CACHE)


# ---- brokers ---------------------------------------------------------------------------

def _brokers_list(country):
    guide = parsers.parse_brokers(fetch_brokers(country))
    if guide["country"]["slug"] != country:
        raise ForexFactoryNotFound(f"no broker guide for {country}")
    return {"country": guide["country"], "is_sanctioned_country": guide["is_sanctioned_country"],
            "count": len(guide["brokers"]), "brokers": guide["brokers"]}


def brokers_list(country=None):
    data = {"country": country or config.FOREXFACTORY_DEFAULT_BROKERS_COUNTRY}
    return cached_call("forexfactory.brokers_list", data, _brokers_list, ttl.BROKERS_CACHE)


def _brokers_details(broker):
    record = parsers.parse_broker_profile(fetch_broker(broker))
    if not record:
        raise ForexFactoryNotFound(f"broker {broker} not found")
    for key in ("placement", "is_licensed_in_country"):     # facts of a country's list, not of the broker
        record.pop(key, None)
    return record


def brokers_details(**data):
    return cached_call("forexfactory.brokers_details", data, _brokers_details, ttl.BROKERS_CACHE)
