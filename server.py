#!/usr/bin/env python3
"""Static server + /api/jobs proxy for LinkedIn's public guest job search.
Run: python3 server.py  ->  http://localhost:8000
"""
import json, re, time, urllib.parse, urllib.request, urllib.error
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
PER_PAGE, CACHE_TTL = 10, 300
cache = {}


def fetch(params, retries=3):
    url = f"{SEARCH}?{urllib.parse.urlencode(params)}"
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            return urllib.request.urlopen(req, timeout=20).read().decode()
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < retries - 1:
                time.sleep(3 * 2 ** i)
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
    hit = cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    jobs, seen, start = [], set(), 0
    while len(jobs) < limit:
        batch = parse(fetch({**params, "start": start}))
        if not batch:
            break
        for j in batch:
            if j["id"] not in seen:
                seen.add(j["id"])
                jobs.append(j)
        start += PER_PAGE
        if len(jobs) < limit:
            time.sleep(1.5)
    jobs = jobs[:limit]
    cache[key] = (time.time(), jobs)
    return jobs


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
