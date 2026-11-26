"""Configuration for the ForexFactory Scraper. Everything can be set with an environment
variable; the defaults work out of the box.

    PORT                 port the API listens on (default 8000)
    FOREXFACTORY_PROXY   proxy URL for every request, e.g. http://user:pass@host:port
                         (default: none, requests go out from your own connection).
                         ForexFactory answers your own connection, so no proxy is needed.

Everything else below is a plain constant with a working default.
"""
import os

PORT = int(os.environ.get("PORT", "8000"))

FOREXFACTORY_PROXY = os.environ.get("FOREXFACTORY_PROXY") or None


# ---- what the code reads off config: defaults for a direct run ----
FOREXFACTORY_DEFAULT_BROKERS_COUNTRY = 'united-states'
FOREXFACTORY_EXIT = FOREXFACTORY_PROXY      # the exit every session leaves through: your proxy, or direct
FOREXFACTORY_WORKERS = 4
MAX_RETRIES = 3
RETRY_BACKOFF = 2
