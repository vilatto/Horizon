# Horizon (personal fork)

Fork of [Thysrael/Horizon](https://github.com/Thysrael/Horizon). It collects news, scores it with a local LLM, writes a digest and posts it to Slack. Code and deployment changes go in this fork, not in an upstream clone.

This repository is **public**. Read the next section before committing anything.

## Never commit personal content

Personal configuration stays on the machine and is gitignored, as upstream does with `data/config.json`:

- `data/config.json` and its backups: source list, followed accounts, thresholds
- `data/user-profiles/`: personal scoring and writing rules
- `data/*.md`: personal notes
- `.env`, `data/*cookies*.json`: credentials
- `data/summaries/`, `docs/_posts/`: generated digests

Do not use `git add -f` on these or loosen their ignore rules. Do not copy their contents into docs, tests, commit messages or this file; use upstream's sample values instead. Before each push, read `git diff --stat origin/main` and check for personal content as well as secrets.

Configuration is backed up in a separate private repository, `vilatto/horizon-config`, cloned at `~/github/vilatto/horizon-config`. After changing configuration or profiles, run `~/github/vilatto/horizon-config/backup.sh`. It does not back up credentials.

## Commands

```bash
uv sync --extra dev --extra twitter          # both extras, or Playwright and pytest get removed
uv run --no-sync horizon                     # full run: posts to Slack, overwrites today's digest
uv run --no-sync horizon-webhook --dry-run   # preview the Slack message without sending
uv run --no-sync pytest -q -o addopts=''     # full test suite
node --check src/web/static/app.js
```

`horizon` has no dry run. Running it twice in a day scores everything again and posts again, so do not use it as a smoke test.

## Layout

| Path | Purpose |
|---|---|
| `src/orchestrator.py` | Pipeline: fetch, merge, score, filter, enrich, publish |
| `src/scrapers/` | One module per source |
| `src/services/webhook.py`, `slack.py` | Delivery; `slack.py` splits long digests |
| `src/web/` | Source management web UI (fork only) |
| `profiles/` | Upstream's built-in profiles; leave unchanged and use `data/user-profiles/` |

## Web UI

Edits sources, profiles, categories and extractors in `data/config.json`. It does not run the pipeline.

- Backend: `src/web/server.py` (HTTP, CSRF and origin checks), `src/web/source_service.py` (validation, atomic save), `src/web/rss_probe.py` (feed test button)
- Frontend: `src/web/static/` (plain HTML, CSS and JS, no build step)
- Tests: `tests/test_web_{api,probe,sources}.py`
- Design and limits: `docs/source-web-ui.md`
- Deployment: systemd user unit `horizon-ui.service`, launcher `~/apps/horizon-ui/start.sh`, port 8088 on the LAN address set in the launcher
- After changing Python code: `systemctl --user restart horizon-ui.service`

There is no login. Keep it on a trusted LAN address. Test writes against a temporary config, never the live one. Reload the page after editing the config by hand.

## Local services

- LLM: OpenAI-compatible server at `http://127.0.0.1:8082/v1`. To disable thinking, send both `enable_thinking: false` and `reasoning_effort: "off"`; sending the first with another effort value returns HTTP 500.
- RSSHub: `http://127.0.0.1:1200` and `http://127.0.0.1:1201`.
- `horizon-wizard` can reset the `ai` block. Back up the config first and check that block afterwards.

## Sources that need a login

Both use cookies exported from the owner's own browser session, as a JSON array of objects with `name`, `value` and `domain`. Set the files to mode 600. Never print the values or ask for them in chat.

- **X**: `data/x_cookies_1.json`, Playwright mode. If a run logs `no GraphQL data intercepted`, compare the page's request names with `_TIMELINE_OPERATIONS` before blaming the cookies: X has renamed the operation before.
- **Reddit**: `data/reddit_cookies.json`, set by `sources.reddit.cookie_file`. Without it, access is anonymous, and Reddit blocked every anonymous route when last tested. The cookie path has unit tests but has not yet been confirmed against live Reddit. Do not work around blocks with proxies or fingerprint spoofing.

## Slack

The `webhook` block in `data/config.json` calls `chat.postMessage`. `.env` holds `HORIZON_WEBHOOK_URL`, `SLACK_BOT_TOKEN` and `HORIZON_SLACK_CHANNEL`. The bot is shared with Hermes, so a rotated token must be updated in both places.

## Syncing from upstream

`origin` is this fork. `upstream` is Thysrael/Horizon, with push disabled.

```bash
git fetch upstream
git merge upstream/main
uv sync --extra dev --extra twitter
uv run --no-sync pytest -q -o addopts=''
git push origin main
systemctl --user restart horizon-ui.service
```

Merge rather than rebase, because `main` is published. Conflicts are most likely in `.gitignore`, `src/models.py`, `src/scrapers/reddit.py`, `src/scrapers/twitter_playwright.py` and `src/services/webhook.py`. If upstream fixes a problem we patched, prefer its version and keep our regression tests.
