# Fresh Jobs

LinkedIn jobs posted in the last 24 hours, by region, with filters. Pure-Python (stdlib) server + static HTML/CSS/JS.

```
python3 server.py   # http://localhost:8000
```

Env: `HOST` (default 127.0.0.1), `PORT` (default 8000).

## Deploy
`.github/workflows/deploy.yml` tests the server, then builds a Docker image and pushes it to
`ghcr.io/anduckhmt146/fresh-jobs`. If the repo secret `RENDER_DEPLOY_HOOK_URL` is set, it also triggers a Render deploy.
