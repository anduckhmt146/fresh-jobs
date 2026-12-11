#!/usr/bin/env python3
"""Static server + /api/jobs proxy for LinkedIn's public guest job search.
Run: python3 server.py  ->  http://localhost:8000
"""
import json, re, threading, time, urllib.parse, urllib.request, urllib.error
from html import unescape
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36"

# key -> (location, geoId or "", forced keyword prefix)
REGIONS = {
    "vn":  ("Vietnam", "104195383", ""),
    "sg":  ("Singapore", "102454443", ""),
    "au":  ("New South Wales, Australia", "", ""),
    "ie":  ("Ireland", "", ""),
    "uk":  ("London, England, United Kingdom", "", ""),
    "dk":  ("Denmark", "", ""),
    "nl":  ("Netherlands", "", ""),
    "de":  ("Germany", "", ""),
    "jp":  ("Japan", "", ""),
}
PER_PAGE = 10
CACHE_TTL = 300         # results are fresh for 5 min; expired ones are kept only as an error fallback
REGION_GAP = 30         # background job prewarms ONE region every 30s, round-robin
POLL_INTERVAL = REGION_GAP * len(REGIONS)  # so each region is refreshed every 270s (4.5 min, under CACHE_TTL)
PREWARM_RETRIES = 3     # attempts per region per round
RETRY_DELAY = 10        # seconds before retry 2 (and 20 before retry 3)
MIN_GAP = 2.5           # seconds between LinkedIn requests, shared by all users and the poller
# What the page asks for on first load; this is the view that gets prewarmed per region.
DEFAULT_QUERY = {"keywords": "software engineer", "f_E": "4", "limit": "20"}


class TTLCache:
    """In-process (per pod) cache: thread-safe, TTL, bounded size, single-flight.

    Concurrent requests for the same key share ONE loader call (the others wait
    for it), and if the loader fails a stale copy is served instead of an error.
    """

    def __init__(self, max_items=500):
        self.lock = threading.Lock()
        self.data = {}       # key -> (value, fresh_until)
        self.inflight = {}   # key -> [Event, error]
        self.max_items = max_items

    def get_or_load(self, key, loader):
        now = time.time()
        with self.lock:
            entry = self.data.get(key)
            if entry and now < entry[1]:
                return entry[0]
            flight = self.inflight.get(key)
            leader = flight is None
            if leader:
                flight = self.inflight[key] = [threading.Event(), None]
        if not leader:  # someone is already loading this key: wait and reuse
            flight[0].wait(timeout=180)
            with self.lock:
                entry = self.data.get(key)
            if entry:
                return entry[0]
            raise flight[1] or RuntimeError("timed out waiting for LinkedIn")
        try:
            value, complete = loader()
            if complete:  # incomplete (rate-limited) results are returned but never cached
                self._put(key, value)
            return value
        except Exception as e:
            flight[1] = e
            if entry:  # stale-if-error: serve the expired copy rather than fail
                return entry[0]
            raise
        finally:
            with self.lock:
                self.inflight.pop(key, None)
            flight[0].set()

    def refresh(self, key, value):
        """Store value and restart its TTL. Returns True if it differs from what was cached."""
        with self.lock:
            old = self.data.get(key)
        changed = old is None or [j["id"] for j in old[0]] != [j["id"] for j in value]
        self._put(key, value)
        return changed

    def _put(self, key, value):
        with self.lock:
            self.data[key] = (value, time.time() + CACHE_TTL)
            if len(self.data) > self.max_items:  # evict the oldest entry
                self.data.pop(min(self.data, key=lambda k: self.data[k][1]))


cache = TTLCache()
_gate = threading.Lock()
_last = [0.0]


def fetch(params, retries=3):
    """One LinkedIn request. Globally spaced out, with backoff on 429."""
    url = f"{SEARCH}?{urllib.parse.urlencode(params)}"
    for i in range(retries):
        with _gate:
            wait = MIN_GAP - (time.time() - _last[0])
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
            return urllib.request.urlopen(req, timeout=20).read().decode()
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < retries - 1:
                try:
                    delay = min(int(e.headers.get("Retry-After", "")), 20)
                except ValueError:
                    delay = 5 * 2 ** i
                time.sleep(delay)
                continue
            raise


def grab(pat, s):
    m = re.search(pat, s, re.S)
    return unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""


def parse(html):
    out = []
    for card in html.split("<li>")[1:]:
        jid = grab(r"urn:li:jobPosting:(\d+)", card)
        if not jid:
            continue
        out.append({
            "id": jid,
            "title": grab(r'base-search-card__title[^>]*>(.*?)</h3>', card),
            "company": grab(r'base-search-card__subtitle[^>]*>(?:\s*<a[^>]*>)?(.*?)(?:</a>)?\s*</h4>', card),
            "location": grab(r'job-search-card__location[^>]*>(.*?)</span>', card),
            "posted": grab(r'<time[^>]*datetime="([^"]+)"', card),
            "ago": grab(r'<time[^>]*>(.*?)</time>', card),
            "logo": grab(r'data-delayed-url="([^"]+)"', card).replace("&amp;", "&"),
            "url": f"https://www.linkedin.com/jobs/view/{jid}",
        })
    return out


def build(q):
    """Query dict -> (LinkedIn params, limit, cache key)."""
    region = q.get("region", "vn")
    if region not in REGIONS:
        raise ValueError("bad region")
    limit = min(int(q.get("limit", 20)), 100)
    loc, geo, prefix = REGIONS[region]
    kw = f"{prefix} {q.get('keywords', 'software engineer')}".strip()
    params = {"keywords": kw, "location": loc, "f_TPR": "r86400"}
    if geo:
        params["geoId"] = geo
    for k in ("f_E", "f_JT", "f_WT", "f_AL"):
        if q.get(k):
            params[k] = q[k]
    return params, limit, json.dumps([params, limit], sort_keys=True)


def load_jobs(params, limit):
    """Fetch up to `limit` jobs from LinkedIn. Returns (jobs, complete)."""
    jobs, seen, start = [], set(), 0
    while len(jobs) < limit:
        try:
            batch = parse(fetch({**params, "start": start}))
        except urllib.error.HTTPError:
            if jobs:  # rate-limited midway: usable, but not complete, so never cached
                return jobs[:limit], False
            raise
        if not batch:
            break
        for j in batch:
            if j["id"] not in seen:
                seen.add(j["id"])
                jobs.append(j)
        start += PER_PAGE
    return jobs[:limit], True


def get_jobs(q):
    params, limit, key = build(q)
    return cache.get_or_load(key, lambda: load_jobs(params, limit))


def prewarm_region(region, offset):
    """Refresh one region's default view once per POLL_INTERVAL, retrying on failure.

    Every region has its own thread and a staggered start (`offset`), so the load on
    LinkedIn is spread across the minute and one failing region never blocks the others.
    """
    time.sleep(offset)
    params, limit, key = build({"region": region, **DEFAULT_QUERY})
    while True:
        started = time.time()
        for attempt in range(1, PREWARM_RETRIES + 1):
            try:
                jobs, complete = load_jobs(params, limit)
                if not complete:
                    raise RuntimeError("partial result")
                if cache.refresh(key, jobs):
                    print(f"[prewarm] {region}: updated ({len(jobs)} jobs)", flush=True)
                break
            except Exception as e:
                print(f"[prewarm] {region}: attempt {attempt}/{PREWARM_RETRIES} failed ({e})", flush=True)
                if attempt < PREWARM_RETRIES:
                    time.sleep(RETRY_DELAY * attempt)
        else:
            print(f"[prewarm] {region}: giving up this round, keeping cached copy", flush=True)
        time.sleep(max(1, POLL_INTERVAL - (time.time() - started)))


def start_prewarm():
    step = REGION_GAP
    for i, region in enumerate(REGIONS):
        threading.Thread(target=prewarm_region, args=(region, i * step), daemon=True).start()


def apply_url(jid):
    """Employer's own apply URL from the guest job page, or None (Easy Apply)."""
    if not jid.isdigit():
        raise ValueError("bad id")
    req = urllib.request.Request(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}", headers={"User-Agent": UA})
    page = urllib.request.urlopen(req, timeout=20).read().decode()
    m = re.search(r'externalApply/\d+\?url=([^&"\\<\s]+)', page)
    if m:
        return urllib.parse.unquote(unescape(m.group(1)))
    return None


class H(SimpleHTTPRequestHandler):
    def end_headers(self):
        # always revalidate so phones don't keep serving stale CSS/JS after a deploy
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/apply":
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            try:
                body, code = {"url": apply_url(q.get("id", ""))}, 200
            except Exception as e:
                body, code = {"error": str(e)}, 200
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if u.path != "/api/jobs":
            return super().do_GET()
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            body, code = {"jobs": get_jobs(q)}, 200
        except urllib.error.HTTPError as e:
            body, code = {"error": f"LinkedIn returned {e.code}" + (" (rate limited, wait a minute)" if e.code == 429 else "")}, 502
        except Exception as e:
            body, code = {"error": str(e)}, 500
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    import os
    host, port = os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8000"))
    if os.environ.get("PREWARM", "1") != "0":
        start_prewarm()
    print(f"http://{host}:{port}")
    ThreadingHTTPServer((host, port), H).serve_forever()
