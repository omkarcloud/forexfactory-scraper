"""Reference resolvers, link builders and the choice tables for
/forexfactory/*.

ONE param per input: every record param accepts the site's own id OR a
forexfactory.com link of that record. Resolvers raise ValueError with a
user-facing message (RefField turns it into a 400).

Identifier shapes (www.forexfactory.com, 2026-11-26):
  * event     a calendar release: its numeric id (150011), the id the site
              prints in /calendar?day=nov23.2026#detail=150011. A recurring
              event ("NZ Core Retail Sales q/q") has an id of its own, seen
              only in its page link /calendar/511-nz-core-retail-sales-qq;
              such a link stands for the event's latest release.
  * story     a news story: /news/1438260-<slug> (the id alone redirects)
  * forum     /forum/11-trading-discussion; nine forums, ids fixed
  * thread    /thread/1392238-<slug>; /thread/post/<post id> opens the
              thread at that post
  * trader    the member's name as the profile link writes it
              (forexfactory.com/yolanosv, lower case)
  * broker    the slug of /brokers/profile/<slug>
  * country   the slug of /brokers/<slug> (united-kingdom); an ISO code or
              the country's name is mapped through the site's own table
  * instrument  the site's name with the slash (EUR/USD, Gold/USD); the
              market page writes it without (/market/eurusd), so both are
              accepted and matched against the site's instrument list
"""
import re
from urllib.parse import quote, unquote, urlparse

from forexfactory.tables import COUNTRIES, TIME_ZONES

SITE = "https://www.forexfactory.com"
HOSTS = ("forexfactory.com",)

# ---- the calendar's filters: the public value -> the id the site sends -------------

CURRENCIES = {"AUD": 1, "CAD": 2, "CHF": 3, "CNY": 4, "EUR": 5, "GBP": 6, "JPY": 7, "NZD": 8, "USD": 9}
IMPACTS = {"high": 3, "medium": 2, "low": 1, "holiday": 0}
EVENT_TYPES = {"growth": 1, "inflation": 2, "employment": 3, "central_bank": 4, "bonds": 5, "housing": 7,
               "consumer_surveys": 8, "business_surveys": 9, "speeches": 10, "misc": 11}
MAX_CALENDAR_DAYS = 62          # the site's own maxRange: a longer range is cut to 62 days without a word
CALENDAR_FIRST_DAY = "2007-01-01"
CALENDAR_LAST_DAY = "2027-12-31"
DEFAULT_TIME_ZONE = "Etc/UTC"
_ZONE_NAMES = {zone.lower(): zone for zone in TIME_ZONES}
_ZONE_NAMES.update({"utc": "Etc/UTC", "gmt": "Etc/UTC", "etc/gmt": "Etc/UTC"})

# ---- news ------------------------------------------------------------------------------

NEWS_CATEGORIES = {"all": 0, "breaking": 8, "fundamental": 107, "technical": 89, "entertainment": 106,
                   "industry": 108, "educational": 174}
NEWS_CATEGORY_NAMES = {0: "All News", 8: "Breaking News", 107: "Fundamental Analysis", 89: "Technical Analysis",
                       106: "Entertainment News", 108: "Forex Industry News", 174: "Educational News"}
NEWS_SORTS = ("latest", "hot", "last_commented", "most_commented", "most_viewed")
NEWS_PERIODS = ("12h", "24h", "48h", "7d", "30d")
SEARCH_IN = {"all": "both", "stories": "threads", "comments": "replies"}
FORUM_SEARCH_IN = {"all": "both", "threads": "threads", "replies": "replies"}
SEARCH_SORTS = {"date": "lastpostdate", "relevance": "relevancy"}

# ---- forums ----------------------------------------------------------------------------

# id -> (slug, name): the Forum Directory of /forums on 2026-11-26
FORUMS = {
    137: ("interactive-trading", "Interactive Trading"),
    71: ("trading-systems", "Trading Systems"),
    11: ("trading-discussion", "Trading Discussion"),
    69: ("platform-tech", "Platform Tech"),
    74: ("broker-discussion", "Broker Discussion"),
    206: ("prop-firm-discussion", "Prop Firm Discussion"),
    49: ("trading-journals", "Trading Journals"),
    56: ("rookie-talk", "Rookie Talk"),
    158: ("commercial-content", "Commercial Content"),
}
SEARCHABLE_FORUMS = (137, 71, 11, 69, 74, 206, 49, 56)      # the search form leaves Commercial Content out
FORUM_SORTS = {"last_reply": "lastpost", "replies": "replycount", "created": "dateline", "title": "title"}
# The block also offers latestliked and mostliked, but a guest gets the rows of latest for the one and the
# oldest threads (ids 1, 6, 13 ...) for the other (2026-11-26): left out.
THREAD_SORTS = {"latest": "latest", "hot": "hottest", "last_replied": "latestreplies", "most_replied": "mostreplied",
                "most_viewed": "mostviewed"}
THREAD_PERIODS = {"12h": "last12h", "24h": "last24h", "3d": "last3d", "7d": "last7d", "30d": "last30d"}

# ---- trades ----------------------------------------------------------------------------

TRADE_TYPES = ("all", "entries", "exits", "winners", "losers")
ACCOUNT_TYPES = ("live", "demo")
LEADERBOARD_PERIODS = {"week": "thisweek", "month": "thismonth", "year": "thisyear"}
# the instrument boxes of the trades feed's own filter (34 pairs and "stocks")
TRADE_INSTRUMENTS = ("AUDCAD", "AUDCHF", "AUDJPY", "AUDNZD", "AUDUSD", "CADCHF", "CADJPY", "CHFJPY", "EURAUD", "EURCAD",
                     "EURCHF", "EURGBP", "EURJPY", "EURNZD", "EURUSD", "GBPAUD", "GBPCAD", "GBPCHF", "GBPJPY", "GBPNZD",
                     "GBPUSD", "NZDCAD", "NZDCHF", "NZDJPY", "NZDUSD", "USDCAD", "USDCHF", "USDCNH", "USDHUF", "USDJPY",
                     "USDMXN", "USDSEK", "USDTRY", "USDZAR", "stocks")

# ---- market data -----------------------------------------------------------------------

INTERVALS = {"M1": 60, "M5": 300, "M10": 600, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400,
             "W1": 604800, "MN1": 2419200}
MAX_QUOTE_INSTRUMENTS = 32      # "The instruments may not have more than 32 items." (HTTP 422 at 33)
MAX_BARS = 9999                 # per_page=10000 answers 422

_ID_RE = re.compile(r"^[0-9]{1,10}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#-]{0,39}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,99}$")
_INSTRUMENT_RE = re.compile(r"^[A-Za-z0-9]{2,12}(/[A-Za-z]{3,4})?$")
# first path segments that are pages of the site, never a member's profile
_RESERVED = {"calendar", "news", "forum", "forums", "thread", "trades", "traders", "tradeexplorer", "market", "brokers",
             "search", "login", "contact", "blog", "mission", "products", "userguide", "mediakit", "timezone", "notices",
             "create-account", "attachment", "flex.php", "explorerapi.php", "resources", "manifests"}

_EVENT_HELP = ("Must be a calendar event id (150011) or a forexfactory.com calendar link "
               "(https://www.forexfactory.com/calendar?day=nov23.2026#detail=150011, or a recurring event's page "
               "https://www.forexfactory.com/calendar/511-nz-core-retail-sales-qq).")
_STORY_HELP = "Must be a news story id (1438260) or a forexfactory.com news link (https://www.forexfactory.com/news/1438260-...)."
_FORUM_HELP = ("Must be a forum id (11), its slug (trading-discussion) or a forexfactory.com forum link "
               "(https://www.forexfactory.com/forum/11-trading-discussion).")
_THREAD_HELP = ("Must be a thread id (1392238) or a forexfactory.com thread link "
                "(https://www.forexfactory.com/thread/1392238-...).")
_TRADER_HELP = "Must be a member's username (yolanosv) or a forexfactory.com profile link (https://www.forexfactory.com/yolanosv)."
_BROKER_HELP = ("Must be a broker slug (gain-capital-group-llc) or a forexfactory.com broker profile link "
                "(https://www.forexfactory.com/brokers/profile/gain-capital-group-llc).")
_COUNTRY_HELP = ("Must be a country: its ISO code (GB), its name (United Kingdom) or a forexfactory.com brokers link "
                 "(https://www.forexfactory.com/brokers/united-kingdom).")
_INSTRUMENT_HELP = ("Must be an instrument as the site names it (EUR/USD, Gold/USD, BTC/USD; EURUSD works too) or a "
                    "forexfactory.com market link (https://www.forexfactory.com/market/eurusd).")


def _site_url(value):
    """(path, query, fragment) of a forexfactory.com link or of a bare site
    path; None when the value is neither. Another site's link raises ValueError."""
    if value.startswith("/") and not value.startswith("//"):
        parsed = urlparse(SITE + value)
    elif value.startswith(("http://", "https://", "//", "www.forexfactory.com/", "forexfactory.com/")):
        url = value
        if url.startswith("//"):
            url = "https:" + url
        elif not url.startswith("http"):
            url = "https://" + url
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not any(host == h or host.endswith("." + h) for h in HOSTS):
            raise ValueError("not a forexfactory.com link")
    else:
        return None
    return unquote(parsed.path), parsed.query, parsed.fragment


def _segments(path):
    return [part for part in path.split("/") if part]


def _leading_id(segment):
    """'1438260-eu-proposes' / '1438260' -> '1438260'; None otherwise."""
    match = re.match(r"^([0-9]{1,10})(?:-|$)", segment or "")
    return match.group(1) if match else None


# ---- events ----------------------------------------------------------------------------

def resolve_event(value):
    """-> '150011' (a release) or 'series:511' (a recurring event's page:
    the API then takes its latest release)."""
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_EVENT_HELP)
    if url is None:
        if _ID_RE.match(value) and int(value) > 0:
            return str(int(value))
        raise ValueError(_EVENT_HELP)
    path, query, fragment = url
    parts = _segments(path)
    if not parts or parts[0] != "calendar":
        raise ValueError(_EVENT_HELP)
    for text in (fragment, query):
        match = re.search(r"(?:^|&)(?:detail|event|findevent|graph)=([0-9]{1,10})(?:&|$)", text or "")
        if match:
            return str(int(match.group(1)))
    if len(parts) == 2 and _leading_id(parts[1]):
        return "series:" + str(int(_leading_id(parts[1])))
    raise ValueError(_EVENT_HELP)


def event_link(event_id):
    return f"{SITE}/calendar?findevent={event_id}#detail={event_id}"


def series_id(link):
    """'/calendar/511-nz-core-retail-sales-qq' -> 511; None for anything else."""
    match = re.search(r"/calendar/([0-9]{1,10})(?:-|$|[?#/])", link or "")
    return int(match.group(1)) if match else None


def resolve_time_zone(value):
    """An IANA name the site's Time Zone dialog offers (136 of them) -> the
    name as the site writes it. 'UTC' is the site's Etc/UTC."""
    key = (value or "").strip().lower()
    zone = _ZONE_NAMES.get(key)
    if zone is None:
        raise ValueError("Must be a time zone the site offers, as an IANA name (UTC, America/New_York, Europe/London, "
                         "Asia/Tokyo, Australia/Sydney, ...).")
    return zone


def time_zone_cookie(zone):
    """The cookie that sets the site's clock for one request (the value its
    own Time Zone dialog stores): fftimezone=Etc%2FUTC."""
    return "fftimezone=" + quote(zone or DEFAULT_TIME_ZONE, safe="")


# ---- news ------------------------------------------------------------------------------

def resolve_story(value):
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_STORY_HELP)
    if url is None:
        if _ID_RE.match(value) and int(value) > 0:
            return str(int(value))
        raise ValueError(_STORY_HELP)
    parts = _segments(url[0])
    if len(parts) >= 2 and parts[0] == "news" and _leading_id(parts[1]):
        return str(int(_leading_id(parts[1])))
    raise ValueError(_STORY_HELP)


def story_link(story_id, slug=None):
    return f"{SITE}/news/{story_id}" + (f"-{slug}" if slug else "")


# ---- forums and threads ----------------------------------------------------------------

_FORUM_SLUGS = {slug: forum_id for forum_id, (slug, _) in FORUMS.items()}
_FORUM_NAMES = {name.lower(): forum_id for forum_id, (_, name) in FORUMS.items()}


def resolve_forum(value):
    """-> the forum id as text ('11'). An id the directory does not list
    passes: the site answers whether it exists."""
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_FORUM_HELP)
    if url is None:
        if _ID_RE.match(value) and int(value) > 0:
            return str(int(value))
        key = value.lower()
        forum_id = _FORUM_SLUGS.get(key.replace(" ", "-")) or _FORUM_NAMES.get(key)
        if forum_id:
            return str(forum_id)
        raise ValueError(_FORUM_HELP)
    parts = _segments(url[0])
    if len(parts) >= 2 and parts[0] == "forum" and _leading_id(parts[1]):
        return str(int(_leading_id(parts[1])))
    raise ValueError(_FORUM_HELP)


def resolve_forums(value):
    """'11, trading-systems' -> ['11', '71'] for the search's forum filter
    (the eight forums its form lists)."""
    out = []
    for item in str(value or "").split(","):
        item = item.strip()
        if not item:
            continue
        forum_id = resolve_forum(item)
        if int(forum_id) not in SEARCHABLE_FORUMS:
            names = ", ".join(FORUMS[f][0] for f in SEARCHABLE_FORUMS)
            raise ValueError(f"'{item}' is not a forum the site's search covers: {names}.")
        if forum_id not in out:
            out.append(forum_id)
    if not out:
        raise ValueError(_FORUM_HELP)
    return out


def forum_link(forum_id, slug=None):
    slug = slug or (FORUMS.get(int(forum_id)) or (None,))[0]
    return f"{SITE}/forum/{forum_id}" + (f"-{slug}" if slug else "")


def resolve_thread(value):
    """-> '1392238' (a thread) or 'post/16021538' (a post's link: the site
    opens its thread at that post)."""
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_THREAD_HELP)
    if url is None:
        if _ID_RE.match(value) and int(value) > 0:
            return str(int(value))
        raise ValueError(_THREAD_HELP)
    parts = _segments(url[0])
    if len(parts) >= 3 and parts[0] == "thread" and parts[1] == "post" and _ID_RE.match(parts[2]):
        return "post/" + str(int(parts[2]))
    if len(parts) >= 2 and parts[0] == "thread" and _leading_id(parts[1]):
        return str(int(_leading_id(parts[1])))
    raise ValueError(_THREAD_HELP)


def thread_link(thread_id, slug=None):
    return f"{SITE}/thread/{thread_id}" + (f"-{slug}" if slug else "")


def post_link(post_id):
    return f"{SITE}/thread/post/{post_id}#post{post_id}"


# ---- traders ---------------------------------------------------------------------------

def resolve_trader(value):
    """-> the profile path segment, lower case ('yolanosv')."""
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_TRADER_HELP)
    if url is not None:
        parts = _segments(url[0])
        if len(parts) != 1:
            raise ValueError(_TRADER_HELP)
        value = parts[0]
    value = value.lstrip("@")
    if not _USERNAME_RE.match(value) or value.lower() in _RESERVED:
        raise ValueError(_TRADER_HELP)
    return value.lower()


def member_link(username):
    """A member's profile link from the name or the relative href the site
    writes ('tudorioan', '/nattsir#acct.64-tab.list')."""
    if not username:
        return None
    name = str(username).strip().lstrip("/")
    if not name or name.startswith(("http", "javascript")):
        return None
    return f"{SITE}/{quote(name, safe='#.-_=')}"


# ---- instruments -----------------------------------------------------------------------

def resolve_instrument(value):
    """-> the instrument without its slash, upper case ('EURUSD',
    'GOLDUSD'): the key the API matches against the site's list."""
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_INSTRUMENT_HELP)
    if url is not None:
        parts = _segments(url[0])
        if len(parts) != 2 or parts[0] != "market":
            raise ValueError(_INSTRUMENT_HELP)
        value = parts[1]
    if not _INSTRUMENT_RE.match(value):
        raise ValueError(_INSTRUMENT_HELP)
    return value.replace("/", "").upper()


def resolve_instruments(value):
    """'EUR/USD, gold/usd' -> ['EURUSD', 'GOLDUSD'], repeats dropped, at
    most 32 (the site's own cap for one quotes call)."""
    out = []
    for item in str(value or "").split(","):
        item = item.strip()
        if not item:
            continue
        key = resolve_instrument(item)
        if key not in out:
            out.append(key)
    if not out:
        raise ValueError(_INSTRUMENT_HELP)
    if len(out) > MAX_QUOTE_INSTRUMENTS:
        raise ValueError(f"At most {MAX_QUOTE_INSTRUMENTS} instruments in one call (the site's own limit).")
    return out


def instrument_key(name):
    """The site's name -> the key resolve_instrument returns ('EUR/USD' -> 'EURUSD')."""
    return str(name or "").replace("/", "").upper()


def market_link(name):
    return f"{SITE}/market/{instrument_key(name).lower()}" if name else None


# ---- brokers ---------------------------------------------------------------------------

_COUNTRY_BY_CODE = {code: slug for code, slug, _ in COUNTRIES}
_COUNTRY_BY_SLUG = {slug: slug for _, slug, _ in COUNTRIES}
_COUNTRY_BY_NAME = {name.lower(): slug for _, slug, name in COUNTRIES}
COUNTRY_NAMES = {slug: name for _, slug, name in COUNTRIES}
COUNTRY_CODES = {slug: code for code, slug, _ in COUNTRIES}
_BROKER_PAGES = {"profile", "brand", "external", "spreads", "company", "support", "trading-conditions", "gold-spreads"}


def resolve_country(value):
    """-> the site's country slug ('united-kingdom')."""
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_COUNTRY_HELP)
    if url is not None:
        parts = _segments(url[0])
        if len(parts) < 2 or parts[0] != "brokers" or parts[1] in _BROKER_PAGES:
            raise ValueError(_COUNTRY_HELP)
        value = parts[1]
    key = value.lower()
    slug = (_COUNTRY_BY_CODE.get(value.upper()) if len(value) == 2 else None) or _COUNTRY_BY_SLUG.get(key.replace(" ", "-")) \
        or _COUNTRY_BY_NAME.get(key)
    if slug is None:
        raise ValueError(_COUNTRY_HELP)
    return slug


def resolve_broker(value):
    """-> the profile slug ('gain-capital-group-llc')."""
    value = (value or "").strip()
    try:
        url = _site_url(value)
    except ValueError:
        raise ValueError(_BROKER_HELP)
    if url is not None:
        parts = _segments(url[0])
        if len(parts) != 3 or parts[0] != "brokers" or parts[1] != "profile":
            raise ValueError(_BROKER_HELP)
        value = parts[2]
    value = value.lower()
    if not _SLUG_RE.match(value):
        raise ValueError(_BROKER_HELP)
    return value


def broker_link(slug):
    return f"{SITE}/brokers/profile/{slug}" if slug else None


def absolute(link):
    """A link the site writes relative ('/news/1-x', 'tudorioan',
    '//www.forexfactory.com/x') -> absolute; None for none."""
    if not link or not isinstance(link, str):
        return None
    link = link.strip()
    if not link or link.startswith(("javascript:", "#")):
        return None
    if link.startswith("//"):
        return "https:" + link
    if link.startswith(("http://", "https://")):
        return link
    return SITE + "/" + link.lstrip("/")
