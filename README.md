# GPS Expiry Notifier (Web)

Secure, browser-based version: Flask UI + pandas/openpyxl + Telethon (background thread). Khmer/UTF-8 safe.

## Setup
```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # Windows: copy
python -c "import secrets;print(secrets.token_hex(32))"   # -> SECRET_KEY
python app.py hash                                     # -> ADMIN_PASSWORD_HASH (paste into .env)
playwright install chromium                            # renders the table image (Khmer-safe)
python scripts/make_sample.py                          # optional sample Excel
python scripts/login_telegram.py                       # one-time Telegram login (app must be stopped)
python app.py                                          # open http://127.0.0.1:5000
```
Excel format: the first sheet, header in row 1, with ALL 7 columns `user, type, plate, imei, expiry_date, status, sent_at` (use the template button). Other columns are ignored; a file missing any of the 7 is rejected. Layout (like `clients_template.xlsx`): `userid` (Telegram Username/ID, may be empty), `type`, `user_type`, `plate`, `imei`, `expiry_date`, `user` (the client Name, e.g. WL112), `status`, `sent_at`. Older files with `user` = Telegram ID and a `name` column still import. Optional: `user_type` (`paid_off` or `rental`, empty = paid_off). Send rule: paid_off = Normal 7 / Company 14 days before expiry, rental = 30 days (1 month). Permissions per user are set by an admin in the Users tab; the account named by `ADMIN_USER` always has every permission.

## Project structure (where to change what)

```
app.py              starts the app only (config, register blueprints, run server)
web/
  config.py         settings from .env
  services.py       database, client list, Telegram bot, log, first-admin bootstrap
  permissions.py    permission list + who has what
  auth.py           sign in/out, CSRF, security headers, @login_required / @need
  clientlist.py     Dashboard logic: filters, units to send, rows + stats
  changelog.py      admin change log
  dashboard.py      Dashboard pages + API (send, import, fill ID, update expiry)
  report.py         Report API (master / detail / changes / export)
  users.py          Users + permissions API
static/js/          core, table, live, tools, report, users, main (loaded in this order)
static/css/         base, layout, components, login, responsive, tools, features
```

Other modules (`excel_manager.py`, `database.py`, `telegram_bot.py`, `security.py`, `timeutil.py`) are unchanged.
New Dashboard feature -> `web/dashboard.py` + `static/js/live.js`; Report -> `web/report.py` + `static/js/report.js`; Users -> `web/users.py` + `static/js/users.js`.

## Security built in
- Hashed admin password (scrypt), login throttling (5 fails -> 5 min lock), 30-min idle logout, new session on login
- CSRF token on every POST; HttpOnly + SameSite=Strict cookies (+Secure when `COOKIE_SECURE=1`)
- Strict CSP (no inline/external scripts), no-store caching, nosniff, frame denial, HSTS over HTTPS
- UI renders data with `textContent` (no XSS); Excel exports neutralise `=+-@` formula injection
- Uploads: .xlsx only, 5 MB cap, fully validated before replacing the live file; atomic writes
- Fixed Excel path from `.env` (browser can't choose server paths); `MAX_PER_RUN` is a hard server-side cap
- Message templates only substitute whitelisted placeholders; Telegram flood-wait stops the batch
- Binds to 127.0.0.1 by default. For internet access, put Caddy/Nginx with HTTPS in front and set `COOKIE_SECURE=1`
- Keep `.env` and `sessions/` private (the `.session` file = your Telegram login)

Run a single process only (one worker owns the Telegram session).

## API for other websites (send Telegram messages)

Another website that already has its own customer data can ask this app to send a Telegram message. It sends plain text through the same Telegram account, with the same delay between messages.

**1. Make a key:** sign in as an admin, open the **Users** tab, section **API keys**, press **New API key** and type the website's name. A window shows the **API key** (`pk_...`) and the **API secret** (`sk_...`). Copy the secret now: only its hash is stored, so it cannot be shown again (use **New secret** if it is lost; the old secret stops working at once). The API key stays visible in the list. **Disable** or **Delete** stops a key.

**2. Send** (from the other website's **server**, never from browser JavaScript, because the secret must stay private):

```
curl -X POST https://YOUR-APP/api/v1/messages \
  -H "X-API-Key: pk_xxxxxxxx" \
  -H "X-API-Secret: sk_xxxxxxxx" \
  -H "Idempotency-Key: order-1001-reminder" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"to":"@username","text":"Your GPS expires in 5 days","ref":"cust-77"}]}'
```

- `to`: `@username` or a numeric Telegram ID. `text`: 1-4000 characters. `ref`: your own id (optional, returned in the result).
- Answer `202 {"job_id": "...", "status_url": "/api/v1/messages/<job_id>"}`. Sending happens in the background.
- `Idempotency-Key` (recommended): if your request is retried with the same key, nothing is sent twice.

**Same message as the Dashboard (table image + Khmer message).** Send `clients` instead of `messages`, with the same columns as the Excel file. One client = one message listing all of their units:

```
curl -X POST https://YOUR-APP/api/v1/messages \
  -H "X-API-Key: pk_xxxxxxxx" -H "X-API-Secret: sk_xxxxxxxx" -H "Content-Type: application/json" \
  -d '{"clients":[{"userid":"@username","ref":"cust-77","units":[
        {"plate":"ភ្នំពេញ 2A-1234","imei":"862012345678901","expiry_date":"2027-01-08","user":"WL112"},
        {"plate":"សៀមរាប 1C-4321","imei":"862012345678902","expiry_date":"2027-02-09"}]}]}'
```

- `userid`: `@username` or numeric Telegram ID. Per unit: `plate`, `imei`, `expiry_date` (`YYYY-MM-DD`) are required; `user` (the Name, e.g. WL112) is optional and adds a Name column to the image.
- Optional at the top level: `template` (your own message text, may use `{user} {count} {expiry_date} {phone}`; default is the Dashboard's Khmer message) and `phone` (contact number in the message; default `CONTACT_PHONE`).
- Up to `API_MAX_BATCH` clients and 400 units per request, 200 units per client. One client counts as one message for the daily limit. These rows are only used to build the message: they are **not** added to the client list and do not change any "Sent" mark. If the table image cannot be made (for example `DISABLE_IMAGE=1`) a text list is sent instead.
- `type`, `user_type`, `status`, `sent_at` and `note` from the Excel file are not needed here.

**Permissions per key.** When an admin makes a key (or presses **Permissions** on it) he chooses what it may do:

| Permission | Allows |
|---|---|
| Send messages (`send`) | `POST /api/v1/messages` (plain text or clients/units) and `GET /api/v1/messages/<job_id>` |
| View client data (`clients`) | `GET /api/v1/clients` |

A key without the permission gets `403`. A change applies at once (no restart). Keys made before permissions existed, and older keys from `API_KEYS`, keep `send` only.

**Read the client list** (permission `clients`): `GET /api/v1/clients?filter=due&q=bob&size=100&page=1` with the same two headers. Query (all optional): `filter` (`all`, `safe`, `approaching`, `due`, `expired`, `sent`, `ready`, `no_user`), `utype` (`paid_off` / `rental`), `dmin` / `dmax` (days left), `q` (search name, userid, plate, IMEI), `sort` and `dir` (`asc` / `desc`), `page`, `size` (10-500). Answer: `total`, `page`, `pages`, `size`, `stats` (units, users, safe, approaching, due, expired, sent, ready, no_user) and `items` with `userid, name, type, user_type, plate, imei, expiry_date, days_left, status, sent_at`. Notes and internal ids are not included. It is read-only.

**3. Check the result:** `GET /api/v1/messages/<job_id>` with the same key gives `status` (`queued`, `running`, `done`) and, per message, `sent` / `failed` (with the reason) / `skipped`.

Limits (settings): `API_MAX_BATCH` messages per request (default 20), `API_MAX_PER_DAY` per key per day (default 300), 5 jobs waiting at most. A job waits while the Dashboard is sending. Wrong keys lock the address for 5 minutes after 10 tries. Older keys from the `API_KEYS` setting (`python app.py apikey <name>`, sent as `Authorization: Bearer`) still work. Messages sent through the API are written in the console log, not in the Report tab. Jobs and daily counters are kept in memory (lost on restart). On Render Free the app sleeps after 15 minutes, so the first call can take a minute: use a long timeout and retry with the same `Idempotency-Key`.

## Message format
Each client gets ONE message: a table image (Plate / IMEI / Expiration) of all their due units, with the Khmer text as caption. If Chromium is missing, a text list is sent instead. On Linux servers install a Khmer font: `sudo apt install fonts-khmeros`.

## Report
The **Report** tab keeps a permanent history in `data/history.sqlite3` (no database server needed): time, client, units, plates, status (Sent / Failed / Skipped) and a plain-language reason for every failure (e.g. username does not exist, privacy settings, flood-wait). Hover a reason to see the technical detail. If a batch stops (flood-wait or Stop button), the clients not reached are listed as Skipped with the reason. Filter by run or status and use **Export report** for an Excel copy.

## Database (Users + Report only)
The database stores exactly two things: `users` (admin logins) and `send_log` (the Report, one row per message with its day, status, reason and who sent it). The client list is not in the database; load it with **Browse file**.
- Default: SQLite file `data/app.sqlite3` (no setup). For a server use MySQL/MariaDB via `DATABASE_URL` (see `.env.example`).
- First start creates the first admin from `ADMIN_USER` / `ADMIN_PASSWORD_HASH`. Then manage users in the **Users** tab, or `python scripts/create_user.py <name> [--reset]` (also the way back in if you forget a password).
- **Report** tab: filter by day range (Today / 7 / 30 / All or any From-To) and by status (Success / Failed / Skipped); a by-day table (click a day for details), summary cards and Excel export. Days use `TIMEZONE` (default Asia/Phnom_Penh).
- `python scripts/init_db.py [--old-history]` creates tables / copies the old `data/history.sqlite3` report.
- Deploy guide in Khmer: `deploy/DEPLOY_KM.md`. Health check: `/healthz`.

## Large lists (tens of thousands of units)
Measured with 20,000 units: upload ~2 s, every page/filter/search ~10-50 ms, 'Sent' marks are instant (written to the Excel file in the background and at the end of each batch). The table is paged (50-500 rows) so the browser stays fast; use **Select all matching** to select across pages. A client with many units gets several table images (40 units each). Uploads up to 10 MB. Sending speed is limited on purpose by `MIN_DELAY`/`MAX_DELAY` and `MAX_PER_RUN` to protect the Telegram account.

## Render
See `deploy/DEPLOY_RENDER.md`, `render.yaml` and `Dockerfile`. Env vars: `DATA_DIR` (persistent disk path), `TELEGRAM_SESSION_STRING`, `DATABASE_URL` (optional Postgres), `HOST=0.0.0.0` (set by the Dockerfile).

## Interface
Sidebar layout (Dashboard / Report / Users), expiry donut, daily results chart, live sending progress, light and dark themes, phone layout. Fonts and icons are bundled (Inter - OFL, KhmerOS Siemreap - GPL, Lucide icons - ISC; licenses in `static/fonts/`) so the strict Content-Security-Policy needs no external sites.

## Updating an existing install
After copying new files run `python -m pip install -r requirements.txt` (with the virtual environment active), then `python app.py`. `psycopg2-binary` is optional (PostgreSQL only): `pip install -r requirements-postgres.txt`.
