# Fresh Jobs

LinkedIn jobs posted in the **last 24 hours**, grouped by country, with filters.
A single Python file (standard library only) serves the page and talks to LinkedIn's public guest job search.

![Fresh Jobs demo](docs/demo.png)

Live: https://fresh-jobs.onrender.com

## Features

- Regions: Vietnam, Singapore, Australia (NSW), Ireland, London, Denmark, Netherlands, Germany, Japan, plus an **All** tab.
- Filters: keywords (default `software engineer`), experience level (default **Mid-Senior**), job type, workplace (on-site / remote / hybrid), Easy Apply.
- Choose **10 / 20 / 50 / 100** jobs per region (default 20).
- Instant "filter results" box, dark mode, responsive layout for phones.
- Each job card links to the posting on LinkedIn.

## Run locally

```bash
python3 server.py        # http://localhost:8000
```

Python 3.9+; no dependencies.

| Env var | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind address (the Docker image uses `0.0.0.0`) |
| `PORT` | `8000` | Port |
| `PREWARM` | `1` | Set to `0` to turn off the background poller |

## How it works

```
browser ──▶ /api/jobs?region=vn&… ──▶ in-memory cache ──▶ LinkedIn guest search
                                          ▲
                              background prewarm poller
```

- **Files:** `server.py` (server, cache, poller), `index.html` + `style.css` + `app.js` (the page).
- **Cache:** each result is stored per key (region + keywords + filters + job count) with a **5 minute TTL** (`CACHE_TTL = 300`). The cache is in the process, thread-safe and bounded to 500 entries.
- **Shared fetches:** if many visitors request the same key at once, only one request goes to LinkedIn and the others reuse it.
- **Stale on error:** if LinkedIn fails or rate-limits (HTTP 429), the last good copy is served instead of an error. Incomplete results are never cached.
- **Prewarm poller:** a background thread refreshes **one region every 30 seconds**, round-robin (`REGION_GAP = 30`), so each region is refreshed about every 4.5 minutes, just inside the 5 minute TTL. Failed refreshes are retried after 10 s and 20 s. The cache is only replaced when the job list actually changed.
- **Throttle:** all LinkedIn requests share a 2.5 second minimum gap, with backoff on 429.

### Caveats

- The cache and poller are per process. After a restart (or a free-tier spin-down) they start empty, and with several pods each one runs its own poller.
- LinkedIn may rate-limit datacenter IPs harder than a home connection. If the logs show many `[prewarm] … failed` lines, raise `REGION_GAP`.
- This uses LinkedIn's unauthenticated guest endpoints. Scraping may breach LinkedIn's terms, so use it responsibly and at low volume.

## Deploy

`.github/workflows/deploy.yml` runs on every push to `main`:

1. **test**: compiles `server.py`, starts it, and checks that the page is served.
2. **deploy**: builds the `Dockerfile` and pushes the image to `ghcr.io/anduckhmt146/fresh-jobs` (`latest` and the commit SHA). If the repository secret `RENDER_DEPLOY_HOOK_URL` is set, it then calls that Render deploy hook so the service redeploys.

To host it on Render, create a web service from that image (make the GHCR package public), copy the service's **Deploy Hook** URL, and add it as the `RENDER_DEPLOY_HOOK_URL` repository secret.

```bash
docker build -t fresh-jobs . && docker run -p 8000:8000 fresh-jobs
```
