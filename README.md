# Intersectional UK global news & crisis hub

A free (£0/month) headlines-only RSS hub, served as a standalone site at [https://news.intersectional.co.uk](https://news.intersectional.co.uk).

A scheduled GitHub Actions workflow fetches 67 public RSS/Atom feeds every 30 minutes, writes a static `docs/feed.json`, and GitHub Pages (from `main` / `/docs`) serves the page, the feed, and the custom domain. The feed stores **headlines, a short 200-character snippet, the source name, and the original URL only** — never full article text. No paid services, no API keys, and no third-party widget branding.

## 3-step setup

1. **Push this folder to the public GitHub repo** `dopple-droid/intersectional-news`. A recently generated `docs/feed.json` is already included. After the first push, run the **Update feed** workflow once from the Actions tab (`workflow_dispatch`) if you want a fresh fetch immediately.

2. **Enable GitHub Pages from `main` / `/docs`.** In the repo: Settings → Pages → Source: *Deploy from a branch* → Branch: `main`, folder: `/docs` → Save. The `docs/CNAME` file already points Pages at `news.intersectional.co.uk`. Add a matching DNS CNAME at the domain registrar (`news` → `dopple-droid.github.io`).

3. **The live page is `docs/index.html`.** It loads `./feed.json` from the same origin, so there are no CORS issues. The Shopify snippet in `shopify/global-news-hub.html` is an optional embed for intersectional.co.uk and is not required for the subdomain site. Do not publish anything on the shop until it has been signed off.

## What gets built

| Path | Role |
| --- | --- |
| `feeds.json` | The 67 source feeds, with category, optional default region, and an `editorial_label` on sources that should be flagged on the page (Times of Israel, Democracy Now, Truthout, Black Agenda Report, Middle East Eye). |
| `scripts/build_feed.py` | Pure Python 3, standard library only. Fetches feeds concurrently (12s timeout), parses RSS 2.0, Atom and RDF, deduplicates, caps any one source at 25 items, and keeps the newest 400. |
| `.github/workflows/update-feed.yml` | Runs every 30 minutes and on demand. Commits `docs/feed.json` and `docs/status.json` only when they change. Leaves `docs/index.html` and `docs/CNAME` untouched. Uses the standard `GITHUB_TOKEN` (`contents: write`). No secrets required. |
| `docs/index.html` | The standalone Global News & Crisis Hub page at news.intersectional.co.uk. |
| `docs/CNAME` | Custom domain: `news.intersectional.co.uk`. |
| `docs/feed.json` | The public JSON the page loads from the same origin. |
| `docs/status.json` | Fetch health: success/fail counts, failed feed errors, category and region tallies. |
| `shopify/global-news-hub.html` | Optional page snippet if the hub is later embedded on intersectional.co.uk. |
| `preview/index.html` | Local preview of the same UI, loading `../docs/feed.json`. |

## Local preview

From this directory:

```bash
python3 scripts/build_feed.py
python3 -m http.server 8000 --directory docs
```

Then open [http://localhost:8000/](http://localhost:8000/). Opening the page as a `file://` URL will not load the JSON in most browsers.

## Editorial notes

Times of Israel, Democracy Now, Truthout, Black Agenda Report and Middle East Eye are labelled **Editorial perspective** in the feed and on the page so readers can see that those outlets have a distinct editorial position. Headlines still link to the original article.

Some publishers (for example the Guardian, UNHCR, IMF) blocked datacentre IPs during the original feed audit and are not in `feeds.json`. They can be added later if a GitHub Actions fetch succeeds.

This package does not change any live Shopify theme or store. Publish an intersectional.co.uk embed only after sign-off.
