"""Cache TTL per /forexfactory/* surface (cache.py, keyed on the validated
params). The calendar and the market move by the second around a release,
so what a trader reads live is cached for seconds; reference pages for
hours.
"""
from datetime import timedelta

# events/list while the range reaches today or later: an `actual` appears
# the second a figure is released, forecasts are revised through the week
CALENDAR_LIVE_CACHE = timedelta(seconds=30)
# events/list for a range that ended two days ago or more: the rows only
# change when a later release revises them
CALENDAR_PAST_CACHE = timedelta(hours=6)
# events/details and events/history: the notes are static, the row and the
# newest release change at release time
EVENT_CACHE = timedelta(minutes=2)
# a recurring event's page -> its latest release id (changes once per release)
EVENT_SERIES_CACHE = timedelta(minutes=10)
# events/search: the list of recurring events hardly changes
EVENT_SEARCH_CACHE = timedelta(hours=24)
# the news block behind news/list: a new story every few minutes
NEWS_LIST_CACHE = timedelta(seconds=60)
# news/details: text is fixed, views and comment counts tick
NEWS_STORY_CACHE = timedelta(minutes=5)
# news/comments: a busy story gains a comment a minute
NEWS_COMMENTS_CACHE = timedelta(minutes=2)
# news/search and threads/search pages (newest first by default)
SEARCH_CACHE = timedelta(minutes=5)
# the search id the site issued for a query, reused for its later pages
SEARCH_ID_CACHE = timedelta(minutes=30)
# forums/list: nine forums; only the counters move
FORUMS_CACHE = timedelta(hours=1)
# forums/threads and threads/list: ordered by last reply, moving all day
FORUM_PAGE_CACHE = timedelta(minutes=2)
# threads/posts: an old page never changes, the last one grows
THREAD_PAGE_CACHE = timedelta(minutes=2)
# a post link -> its thread id (fixed for good)
THREAD_ID_CACHE = timedelta(days=7)
# trades/list: the live feed
TRADES_FEED_CACHE = timedelta(seconds=15)
# trades/positions and trades/leaderboard: recomputed by the site every few minutes
TRADES_STATS_CACHE = timedelta(minutes=2)
# traders/details: profile plus account statistics (synced every few minutes)
TRADER_CACHE = timedelta(minutes=5)
# the instrument list (instruments/list and name lookups): changes with a new listing
INSTRUMENTS_CACHE = timedelta(hours=12)
# instruments/quote: live prices
QUOTES_CACHE = timedelta(seconds=5)
# instruments/history: the newest bar is still forming
BARS_CACHE = timedelta(seconds=30)
# brokers/list and brokers/details: edited by the site's staff, days apart
BROKERS_CACHE = timedelta(hours=12)
