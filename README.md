# watcher

Polls public Binance traders about every 10 minutes and sends a phone push when a position is opened, increased, decreased, or closed. Each push is titled with the trader's name.

Current traders:

- **电鱼哥实盘** (`5193051957037235200`) — Binance Smart Money open positions, same as before.
- **熬鹰资本** (`5075281354358777856`) — the public Binance Copy Trading lead portfolio whose bio links X `@thankUcrypto`. Live positions are hidden on Binance, so this watcher reconstructs them from public copy-trading order history. That lead account is not the same as his private book.

Each Actions run polls six times in one job (about 10 minutes apart), stores state on disk between polls, writes it to the Actions cache at the end, and then dispatches the next run so monitoring continues without depending on GitHub cron. A scheduled trigger is kept as a backup; if a loop is already in progress or queued, the scheduled run exits early.

Previous state is stored in the Actions cache, not in this repository. API credentials and the push topic are repository secrets. The first run after adding a trader seeds state and does not notify.

Required secrets:

- `KOPYON_KEY`
- `NTFY_TOPIC`

A monthly `keepalive` workflow commits a timestamp so GitHub does not disable the backup schedule after 60 days of repository inactivity.

Manual run: Actions → watch → Run workflow. Enable "Send a one-time ntfy test push" only when you want a test notification. Cancelling a run stops that job from dispatching the next one, which breaks the chain until you start it again or a backup schedule fires.

Local dry run (no push): `DRY_RUN=1 STATE_PATH=/tmp/watcher-state.json python3 watch.py`
