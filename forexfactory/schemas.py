"""Marshmallow request schemas for every /forexfactory/* route.

ONE param per input (never a sibling `url` / `id` pair):

    event        a calendar event id (150011) OR a forexfactory.com calendar
                 link; a recurring event's page link stands for its latest
                 release
    story        a news story id OR its link
    forum        a forum id (11), its slug (trading-discussion) OR its link
    thread       a thread id OR its link (a post's link names its thread)
    trader       a member's username OR the profile link
    instrument   the site's name (EUR/USD, Gold/USD; EURUSD works too) OR a
                 market link
    broker       a broker's profile slug OR its link
    country      an ISO code (GB), a country name OR a brokers link

A value the site would silently ignore is refused here: a filter value it
does not have, a `period` on a sort that has none, a date range longer
than the calendar serves in one call.
"""
from datetime import datetime, timedelta, timezone

from marshmallow import ValidationError, pre_load, validates_schema

from forexfactory import refs
from schema_fields import BaseSchema as _SharedBaseSchema
from schema_fields import (ChoiceField, CommaListField, DateField, LimitField, PageField, QueryField,
                           RefField, StrippedString)

MAX_QUERY = 100
NEWS_PAGE_SIZE = 30
NEWS_MAX_PAGE = 17              # the news block ends at 500 stories: 16 pages of 30 and one of 20
SEARCH_MAX_PAGE = 1500          # 30,000 results at 20 a page
FORUM_MAX_PAGE = 5000           # the largest forum has 545 pages of threads (21,771 threads, 2026-11-26)
THREAD_MAX_PAGE = 100000        # the longest thread has 61,450 pages (EURUSD, 1,228,997 replies)
MAX_HISTORY = 5000              # limit=5000 answered all 1,404 releases of a weekly event since 2000
DEFAULT_HISTORY = 100
DEFAULT_BARS = 200              # what the site's own chart asks for
# the sorts a period changes: with hot and last_commented every period answered the same rows (2026-11-26)
_PERIOD_SORTS = ("most_commented", "most_viewed")
_THREAD_PERIOD_SORTS = ("most_replied", "most_viewed")


class BaseSchema(_SharedBaseSchema):
    """The base of every /forexfactory/* schema."""

    @pre_load
    def empty_is_absent(self, data, **kwargs):
        """An optional param sent empty (`page=`, `limit=`, `date_from=`: a
        form or an automation that sends every field) is the absent param,
        so it takes its default instead of a 400 for a number or a date that
        was never given. A required param sent empty is still refused."""
        required = {field.data_key or name for name, field in self.fields.items() if field.required}
        return {key: value for key, value in data.items()
                if key in required or not (isinstance(value, str) and not value.strip())}


class DefaultedChoice(ChoiceField):
    """A choice whose empty value means its default, as a missing one does
    (StrippedString hands back None for `?sort=`)."""

    def _deserialize(self, value, attr, data, **kwargs):
        value = super()._deserialize(value, attr, data, **kwargs)
        return self.load_default if value is None and isinstance(self.load_default, str) else value


class EventRefField(RefField):
    resolver = staticmethod(refs.resolve_event)


class StoryRefField(RefField):
    resolver = staticmethod(refs.resolve_story)


class ForumRefField(RefField):
    resolver = staticmethod(refs.resolve_forum)


class ForumsRefField(RefField):
    """'11, trading-systems' -> the forum ids the search is kept to."""
    resolver = staticmethod(refs.resolve_forums)


class ThreadRefField(RefField):
    resolver = staticmethod(refs.resolve_thread)


class TraderRefField(RefField):
    resolver = staticmethod(refs.resolve_trader)


class InstrumentRefField(RefField):
    resolver = staticmethod(refs.resolve_instrument)


class InstrumentsRefField(RefField):
    """'EUR/USD, Gold/USD' -> the instruments, in order, repeats dropped."""
    resolver = staticmethod(refs.resolve_instruments)


class BrokerRefField(RefField):
    resolver = staticmethod(refs.resolve_broker)


class CountryRefField(RefField):
    resolver = staticmethod(refs.resolve_country)


class TimeZoneField(RefField):
    """An IANA time zone the site offers; empty or missing = UTC."""
    resolver = staticmethod(refs.resolve_time_zone)

    def _deserialize(self, value, attr, data, **kwargs):
        value = super()._deserialize(value, attr, data, **kwargs)
        return refs.DEFAULT_TIME_ZONE if value is None else value


class MomentField(StrippedString):
    """A day (2026-11-26) or a UTC time (2026-11-26T09:30, an optional
    :SS and Z) -> epoch seconds. A day is its first second, or its last
    with end_of_day=True."""

    def __init__(self, end_of_day=False, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("load_default", None)
        super().__init__(**kwargs)
        self.end_of_day = end_of_day

    def _deserialize(self, value, attr, data, **kwargs):
        value = super()._deserialize(value, attr, data, **kwargs)
        if value is None:
            return None
        text = value.rstrip("Zz").replace(" ", "T")
        for fmt, is_day in (("%Y-%m-%d", True), ("%Y-%m-%dT%H:%M", False), ("%Y-%m-%dT%H:%M:%S", False)):
            try:
                moment = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if is_day and self.end_of_day:
                moment += timedelta(days=1) - timedelta(seconds=1)
            return int(moment.timestamp())
        raise ValidationError("Must be a day (2026-11-26) or a UTC time (2026-11-26T09:30).")


def _day(value):
    return datetime.strptime(value, "%Y-%m-%d").date()


# ---- events ----------------------------------------------------------------------------

class EventsListSchema(BaseSchema):
    date_from = DateField(metadata={"description": "First day, YYYY-MM-DD. Without both dates: the current week (Sunday to Saturday). The calendar covers 2007-01-01 to 2027-12-31."})
    date_to = DateField(metadata={"description": "Last day, YYYY-MM-DD; at most 62 days after date_from (the site's own limit for one call). One date alone asks for that single day."})
    currencies = CommaListField(allowed=list(refs.CURRENCIES), metadata={"description": "Keep these currencies, comma-separated: AUD, CAD, CHF, CNY, EUR, GBP, JPY, NZD, USD. Default: all."})
    impacts = CommaListField(allowed=list(refs.IMPACTS), upper=False, metadata={"description": "Keep these impact levels, comma-separated: high, medium, low, holiday. Default: all."})
    event_types = CommaListField(allowed=list(refs.EVENT_TYPES), upper=False, metadata={"description": "Keep these kinds of event, comma-separated: growth, inflation, employment, central_bank, bonds, housing, consumer_surveys, business_surveys, speeches, misc. Default: all."})
    timezone = TimeZoneField(required=False, load_default=refs.DEFAULT_TIME_ZONE, metadata={"description": "IANA time zone the days are cut in and `date` / `time` are written in (America/New_York, Europe/London, Asia/Tokyo). Default: UTC. `datetime` is always UTC."})

    @validates_schema
    def _range(self, data, **kwargs):
        start, end = data.get("date_from"), data.get("date_to")
        for name, value in (("date_from", start), ("date_to", end)):
            if value and not refs.CALENDAR_FIRST_DAY <= value <= refs.CALENDAR_LAST_DAY:
                raise ValidationError(f"The calendar covers {refs.CALENDAR_FIRST_DAY} to {refs.CALENDAR_LAST_DAY}.", name)
        if start and end:
            if end < start:
                raise ValidationError("date_to must not be before date_from.", "date_to")
            if (_day(end) - _day(start)).days + 1 > refs.MAX_CALENDAR_DAYS:
                raise ValidationError(f"At most {refs.MAX_CALENDAR_DAYS} days in one call (the site's own limit); "
                                      "ask a longer range in several calls.", "date_to")


class EventSchema(BaseSchema):
    event = EventRefField(metadata={"description": "A calendar event id (150011) or a forexfactory.com calendar link. A recurring event's page link (/calendar/11-us-unemployment-claims) stands for its latest release."})


class EventsHistorySchema(BaseSchema):
    event = EventRefField(metadata={"description": "A calendar event id (150011) or a forexfactory.com calendar link; any release of the event, or its recurring event's page link."})
    limit = LimitField(default=DEFAULT_HISTORY, max_size=MAX_HISTORY, metadata={"description": "How many releases back from the newest, 1-5000 (default 100). 5000 returns a weekly event's whole history."})


class EventsSearchSchema(BaseSchema):
    query = QueryField(max_length=MAX_QUERY, metadata={"description": "Part of an event's name: cpi, non-farm, unemployment rate, boe."})


# ---- news ------------------------------------------------------------------------------

class NewsListSchema(BaseSchema):
    category = DefaultedChoice(list(refs.NEWS_CATEGORIES), load_default="all", metadata={"description": "all (default), breaking, fundamental, technical, entertainment, industry or educational."})
    sort = DefaultedChoice(refs.NEWS_SORTS, load_default="latest", metadata={"description": "latest (default), hot, last_commented, most_commented or most_viewed."})
    period = ChoiceField(refs.NEWS_PERIODS, metadata={"description": "The window most_commented and most_viewed look at: 12h (default), 24h, 48h, 7d or 30d."})
    instrument = InstrumentRefField(required=False, load_default=None, metadata={"description": "Only stories about one instrument: EUR/USD, Gold/USD, BTC/USD (or a market link)."})
    event = EventRefField(required=False, load_default=None, metadata={"description": "Only stories linked to one calendar event: an event id or link (that release), or a recurring event's page link (every release of it)."})
    page = PageField(max_page=NEWS_MAX_PAGE, metadata={"description": "Page of 30 stories, 1-17: the site lists the newest 500. Older stories: news/search."})

    @validates_schema
    def _period(self, data, **kwargs):
        if data.get("period") and data.get("sort") not in _PERIOD_SORTS:
            raise ValidationError(f"period applies to the sorts {', '.join(_PERIOD_SORTS)}; the others have no window.", "period")


class NewsSearchSchema(BaseSchema):
    query = QueryField(max_length=MAX_QUERY, metadata={"description": "Words to find in stories and comments."})
    categories = CommaListField(allowed=[c for c in refs.NEWS_CATEGORIES if c != "all"], upper=False, metadata={"description": "Keep these categories, comma-separated: breaking, fundamental, technical, entertainment, industry, educational. Default: all."})
    search_in = DefaultedChoice(list(refs.SEARCH_IN), load_default="all", metadata={"description": "all (default: stories and comments), stories or comments."})
    sort = DefaultedChoice(list(refs.SEARCH_SORTS), load_default="date", metadata={"description": "date (default: newest first) or relevance."})
    page = PageField(max_page=SEARCH_MAX_PAGE, metadata={"description": "Page of 20 results, 1-1500 (the site lists at most 30,000 results)."})


class StorySchema(BaseSchema):
    story = StoryRefField(metadata={"description": "A news story id (1438260) or a forexfactory.com news link."})


# ---- forums ----------------------------------------------------------------------------

class ForumsListSchema(BaseSchema):
    pass


class ForumsThreadsSchema(BaseSchema):
    forum = ForumRefField(metadata={"description": "A forum id (11), its slug (trading-discussion) or a forexfactory.com forum link. forums/list has them all."})
    sort = DefaultedChoice(list(refs.FORUM_SORTS), load_default="last_reply", metadata={"description": "last_reply (default), replies, created or title."})
    order = DefaultedChoice(["desc", "asc"], load_default="desc", metadata={"description": "desc (default) or asc."})
    page = PageField(max_page=FORUM_MAX_PAGE, metadata={"description": "Page of 40 threads."})


class ThreadsListSchema(BaseSchema):
    sort = DefaultedChoice(list(refs.THREAD_SORTS), load_default="latest", metadata={"description": "latest (default), hot, last_replied, most_replied or most_viewed."})
    period = ChoiceField(list(refs.THREAD_PERIODS), metadata={"description": "The window most_replied and most_viewed look at: 12h, 24h (default), 3d, 7d or 30d."})
    forum = ForumRefField(required=False, load_default=None, metadata={"description": "Only one forum: its id (71), slug (trading-systems) or link. Default: all forums."})
    format = DefaultedChoice(["threads", "posts"], load_default="threads", metadata={"description": "threads (default) or posts: the single posts instead of their threads."})

    @validates_schema
    def _check(self, data, **kwargs):
        if data.get("period") and data.get("sort") not in _THREAD_PERIOD_SORTS:
            raise ValidationError(f"period applies to the sorts {', '.join(_THREAD_PERIOD_SORTS)}.", "period")
        forum = data.get("forum")
        if forum and int(forum) not in refs.SEARCHABLE_FORUMS:
            names = ", ".join(refs.FORUMS[f][0] for f in refs.SEARCHABLE_FORUMS)
            raise ValidationError(f"Must be one of the forums this list covers: {names}.", "forum")


class ThreadsSearchSchema(BaseSchema):
    query = QueryField(max_length=MAX_QUERY, metadata={"description": "Words to find in threads and replies."})
    forums = ForumsRefField(required=False, load_default=None, metadata={"description": "Keep these forums, comma-separated ids, slugs or links (11, trading-systems). Default: all eight the search covers."})
    search_in = DefaultedChoice(list(refs.FORUM_SEARCH_IN), load_default="all", metadata={"description": "all (default: threads and replies), threads or replies."})
    sort = DefaultedChoice(list(refs.SEARCH_SORTS), load_default="date", metadata={"description": "date (default: newest first) or relevance."})
    date_from = DateField(bound="past", metadata={"description": "Only posts from this day on, YYYY-MM-DD."})
    date_to = DateField(metadata={"description": "Only posts up to this day, YYYY-MM-DD."})
    thread = ThreadRefField(required=False, load_default=None, metadata={"description": "Search inside one thread: its id or link."})
    page = PageField(max_page=SEARCH_MAX_PAGE, metadata={"description": "Page of 20 results, 1-1500 (the site lists at most 30,000 results)."})

    @validates_schema
    def _range(self, data, **kwargs):
        start, end = data.get("date_from"), data.get("date_to")
        if start and end and end < start:
            raise ValidationError("date_to must not be before date_from.", "date_to")


class ThreadsPostsSchema(BaseSchema):
    thread = ThreadRefField(metadata={"description": "A thread id (1392238) or a forexfactory.com thread link (a post's link names its thread)."})
    page = PageField(max_page=THREAD_MAX_PAGE, metadata={"description": "Page of 20 posts, oldest first."})


# ---- trades ----------------------------------------------------------------------------

class TradesListSchema(BaseSchema):
    trade_type = DefaultedChoice(refs.TRADE_TYPES, load_default="all", metadata={"description": "all (default), entries, exits, winners or losers."})
    account_type = DefaultedChoice(refs.ACCOUNT_TYPES, load_default="live", metadata={"description": "live (default) or demo accounts."})
    instruments = CommaListField(allowed=list(refs.TRADE_INSTRUMENTS), max_items=len(refs.TRADE_INSTRUMENTS), metadata={"description": "Keep these instruments, comma-separated, as the feed's own filter names them: EURUSD, GBPUSD, USDJPY, ... (34 currency pairs) or stocks. Default: everything."})


class TradesPositionsSchema(BaseSchema):
    pass


class TradesLeaderboardSchema(BaseSchema):
    period = DefaultedChoice(list(refs.LEADERBOARD_PERIODS), load_default="month", metadata={"description": "week, month (default) or year: the current one."})
    account_type = DefaultedChoice(refs.ACCOUNT_TYPES, load_default="live", metadata={"description": "live (default) or demo accounts."})


class TraderSchema(BaseSchema):
    trader = TraderRefField(metadata={"description": "A member's username (yolanosv) or a forexfactory.com profile link."})


# ---- market data -----------------------------------------------------------------------

class InstrumentsListSchema(BaseSchema):
    asset_class = ChoiceField(["forex", "crypto", "energy", "metal", "equities"], metadata={"description": "Keep one class: forex, crypto, energy, metal or equities. Default: all."})


class InstrumentsQuoteSchema(BaseSchema):
    instruments = InstrumentsRefField(metadata={"description": "Up to 32 instruments, comma-separated, as the site names them (EUR/USD, Gold/USD, BTC/USD; EURUSD works too) or market links. instruments/list has them all."})


class InstrumentsHistorySchema(BaseSchema):
    instrument = InstrumentRefField(metadata={"description": "One instrument as the site names it (EUR/USD, Gold/USD, BTC/USD; EURUSD works too) or a market link."})
    interval = DefaultedChoice(list(refs.INTERVALS), load_default="D1", metadata={"description": "Bar length: M1, M5, M10, M15, M30, H1, H4, D1 (default), W1 or MN1."})
    date_from = MomentField(metadata={"description": "Oldest bar wanted: a day (2026-11-01) or a UTC time (2026-11-26T09:30). Default: as far back as `limit` reaches."})
    date_to = MomentField(end_of_day=True, metadata={"description": "Newest bar wanted: a day or a UTC time. Default: now."})
    limit = LimitField(default=DEFAULT_BARS, max_size=refs.MAX_BARS, metadata={"description": "How many bars, newest first, 1-9999 (default 200)."})

    @validates_schema
    def _range(self, data, **kwargs):
        start, end = data.get("date_from"), data.get("date_to")
        if start is not None and end is not None and end < start:
            raise ValidationError("date_to must not be before date_from.", "date_to")
        if start is not None and start > datetime.now(timezone.utc).timestamp():
            raise ValidationError("date_from is in the future.", "date_from")


# ---- brokers ---------------------------------------------------------------------------

class BrokersListSchema(BaseSchema):
    country = CountryRefField(required=False, load_default=None, metadata={"description": "The country whose brokers to list: an ISO code (GB), a name (United Kingdom) or a forexfactory.com brokers link. Default: United States."})


class BrokerSchema(BaseSchema):
    broker = BrokerRefField(metadata={"description": "A broker's profile slug (gain-capital-group-llc), as brokers/list returns it, or its forexfactory.com profile link."})
