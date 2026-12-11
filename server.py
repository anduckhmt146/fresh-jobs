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
CACHE_TTL = 1800        # fresh for 30 min
STALE_TTL = 6 * 3600    # on LinkedIn errors, serve a copy up to 6 h old
PARTIAL_TTL = 60        # incomplete (rate-limited) results are retried after 1 min
MIN_GAP = 2.5           # seconds between LinkedIn requests, shared by all users


class TTLCache:
    """In-process (per pod) cache: thread-safe, TTL, bounded size, single-flight.

    Concurrent requests for the same key share ONE loader call (the others wait
    for it), and if the loader fails a stale copy is served instead of an error.
    """

    def __init__(self, max_items=500):
        self.lock = threading.Lock()
        self.data = {}       # key -> (value, fresh_until, stale_until)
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
            if entry and time.time() < entry[2]:
                return entry[0]
            raise flight[1] or RuntimeError("timed out waiting for LinkedIn")
        try:
            value, ttl = loader()
            self._put(key, value, ttl)
            return value
        except Exception as e:
            flight[1] = e
            if entry and time.time() < entry[2]:  # stale-if-error
                return entry[0]
            raise
        finally:
            with self.lock:
                self.inflight.pop(key, None)
            flight[0].set()

    def _put(self, key, value, ttl):
        now = time.time()
        with self.lock:
            self.data[key] = (value, now + ttl, now + STALE_TTL)
            if len(self.data) > self.max_items:  # evict the entry that expires soonest
                self.data.pop(min(self.data, key=lambda k: self.data[k][2]))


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


def get_jobs(q):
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
    key = json.dumps([params, limit], sort_keys=True)

    def load():
        jobs, seen, start = [], set(), 0
        while len(jobs) < limit:
            try:
                batch = parse(fetch({**params, "start": start}))
            except urllib.error.HTTPError:
                if jobs:  # rate-limited midway: keep what we have, retry soon
                    return jobs[:limit], PARTIAL_TTL
                raise
            if not batch:
                break
            for j in batch:
                if j["id"] not in seen:
                    seen.add(j["id"])
                    jobs.append(j)
            start += PER_PAGE
        return jobs[:limit], CACHE_TTL

    return cache.get_or_load(key, load)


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
    print(f"http://{host}:{port}")
    ThreadingHTTPServer((host, port), H).serve_forever()
