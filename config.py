"""Configuration for the Idealo Scraper. Everything can be set with an environment
variable; the defaults work out of the box.

    PORT           port the API listens on (default 8000)
    IDEALO_PROXY   proxy URL for every request, e.g. http://user:pass@host:port
                   (default: none, requests go out from your own connection)

Your own connection works for every endpoint. For the price history the scraper opens Chrome
about once an hour to earn Akamai's cookie; if Akamai does not validate Chrome on your
connection (the price history then answers 502), set IDEALO_PROXY to a datacenter proxy URL.
    CACHE          0 fetches anew on every call (default 1: an answer is kept in memory for
                   a while)

Everything else below is a plain constant with a working default.
"""
import os

PORT = int(os.environ.get("PORT", "8000"))

IDEALO_PROXY = os.environ.get("IDEALO_PROXY") or None


# ---- what the code reads off config: defaults for a direct run ----
CACHE_ENABLED = os.environ.get("CACHE", "1").lower() not in ("0", "false", "no", "off")   # answers kept in memory for a while (cache.py)
IDEALO_COOKIE_MAX_AGE = 50 * 60
IDEALO_COOKIE_REFRESH_AGE = 40 * 60
IDEALO_COOKIE_REFUSALS = 3
IDEALO_EXIT = IDEALO_PROXY      # the exit every session leaves through: your proxy, or direct
IDEALO_FALLBACK_EXIT = None
IDEALO_HISTORY_EXIT = IDEALO_PROXY      # the service's 'datacenter:isp' exit: in a direct run, your proxy, or direct
IDEALO_MINTS_PER_MINUTE = 4
IDEALO_MINT_EXIT = IDEALO_PROXY      # the exit the code gives Chrome: your proxy, or direct
IDEALO_MINT_TRIES = 4
IDEALO_MINT_VARIANT = ''
MAX_RETRIES = 3
RETRY_BACKOFF = 2
def burst_slots(share):
    return share


def exit_geo(proxy, timeout=12):
    """Geo of a proxy's exit IP, looked up THROUGH the proxy (ip-api.com, free
    tier, keyed per exit IP so the quota is never shared). Returns the dict
    {countryCode, regionName, city, lat, lon, timezone, query, proxy, hosting}
    or None on any failure — callers keep their configured/system timezone then.
    `proxy` / `hosting` are ip-api's flags for a known proxy address and for
    a server network (exit_pools.py reads them); lat/lon are camoufox's
    geolocation when its own GeoIP database does not know the exit
    (camoufox_driver.geo_fallback)."""
    try:
        import requests
        r = requests.get(
            "http://ip-api.com/json/?fields=status,countryCode,regionName,city,lat,lon,timezone,query,proxy,hosting",
            proxies={"http": proxy, "https": proxy}, timeout=timeout)
        d = r.json()
        if d.get("status") == "success" and d.get("timezone"):
            return d
    except Exception:
        pass
    return None

