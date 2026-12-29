"""API for OTHER websites: they already have the customer data and only ask this app to send Telegram messages.

    POST /api/v1/messages        plain text:  {"messages":[{"to":"@username","text":"...","ref":"your-id"}]}   -> 202 {job_id, ...}
                                 like the Dashboard (table image + message): {"clients":[{"userid":"@username","units":[{"plate":..,"imei":..,"expiry_date":"2027-01-08","user":"WL112"}]}]}
    GET  /api/v1/messages/<id>   progress and the result of every message                      (permission: send)
    GET  /api/v1/clients         the client list, paged and filtered                              (permission: clients)

Every request needs the two headers  X-API-Key: pk_...  and  X-API-Secret: sk_...  Admins make them in the Users tab (API keys);
only a hash of the secret is stored. Older keys from the API_KEYS setting still work as  Authorization: Bearer <key>.
No cookies, so no CSRF; no CORS on purpose (call it from a server, never from a browser page)."""
import hashlib
import hmac
import re
import threading
import time
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request

from timeutil import today as today_local
from .config import API_KEYS, API_MAX_BATCH, API_MAX_PER_DAY
from .clientlist import build_data, filt_args, thresholds
from .permissions import key_perms
from .services import API_THROTTLE, api_keys, bot

bp = Blueprint("api", __name__, url_prefix="/api/v1")

TO_RE = re.compile(r"^(@?[A-Za-z0-9_]{3,32}|\d{5,15})$")
REF_RE = re.compile(r"^[\w.:@ -]{1,64}$")
IDEM_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,64}$")
IMEI_RE = re.compile(r"^[0-9A-Za-z-]{1,32}$")
PHONE_RE = re.compile(r"^[0-9+ -]{3,32}$")
MAX_TEXT, MAX_BODY = 4000, 256 * 1024          # Telegram allows 4096 characters
MAX_TEMPLATE, MAX_UNITS_PER_CLIENT, MAX_UNITS = 2000, 200, 400
_used, _used_lock = {}, threading.Lock()   # (key name, date) -> messages accepted today
_touched = {}                                # key id -> last time `last_used` was written (at most once a minute)


def reply(data, code=200):
    r = jsonify(data)
    r.status_code = code
    r.headers["Cache-Control"] = "no-store"
    return r


def fail(code, msg, **extra):
    return reply(dict(error=msg, **extra), code)


def find_key():
    """The key's name when the credentials are right (what it may do goes to g.api_perms), else None."""
    key, secret = request.headers.get("X-API-Key", "").strip(), request.headers.get("X-API-Secret", "").strip()
    if key or secret:
        given = hashlib.sha256(secret.encode()).hexdigest()
        row = api_keys.get_by_key(key[:48]) if key else None
        good = hmac.compare_digest(row["secret_hash"] if row else "0" * 64, given)   # compared even for an unknown key
        if row and good and row["is_active"]:
            if time.time() - _touched.get(row["id"], 0) > 60:
                _touched[row["id"]] = time.time()
                try:
                    api_keys.touch(row["id"])
                except Exception:
                    pass
            g.api_perms = key_perms(row)
            return row["name"]
        return None
    head = request.headers.get("Authorization", "")                     # older keys: API_KEYS setting
    given = hashlib.sha256(head[7:].strip().encode()).hexdigest() if head[:7].lower() == "bearer " else ""
    found = None
    for name, h in API_KEYS.items():                                    # compare with every key: same time whatever the key
        if hmac.compare_digest(h, given):
            found, g.api_perms = name, {"send"}                         # older keys can send only
    return found


def authenticate():
    """Returns the key's name, or a ready error response."""
    ip = request.remote_addr or "?"
    wait = API_THROTTLE.wait(ip)
    if wait:
        r = fail(429, "Too many wrong keys. Try again later.")
        r.headers["Retry-After"] = str(wait)
        return r
    try:
        found = find_key()
    except Exception:
        return fail(503, "Key check is not available right now. Try again.")
    if not found:
        API_THROTTLE.fail(ip)
        r = fail(401, "Missing or wrong API key / secret.")
        r.headers["WWW-Authenticate"] = 'Bearer realm="api"'
        return r
    API_THROTTLE.ok(ip)
    return found


def forbidden(perm):
    """None when this key has the permission, else a ready 403 response."""
    if perm in g.api_perms:
        return None
    return fail(403, f"This API key is not allowed to do this (needs the '{perm}' permission). Ask the admin.")


def parse_clients(body):
    """Dashboard-style messages: one message per client = table image of their units + the message text."""
    clients = body.get("clients")
    if not isinstance(clients, list) or not clients:
        return None, 'Send JSON like {"clients":[{"userid":"@username","units":[{"plate":"...","imei":"...","expiry_date":"2027-01-08"}]}]}.'
    if len(clients) > API_MAX_BATCH:
        return None, f"At most {API_MAX_BATCH} clients per request."
    template, phone = body.get("template"), body.get("phone")
    if template is not None and not (isinstance(template, str) and template.strip() and len(template) <= MAX_TEMPLATE):
        return None, f"'template' must be 1-{MAX_TEMPLATE} characters. It may use {{user}} {{count}} {{expiry_date}} {{phone}}."
    if phone is not None and not (isinstance(phone, str) and PHONE_RE.fullmatch(phone.strip())):
        return None, "'phone' must be a phone number (digits, + and spaces)."
    out, total = [], 0
    for n, c in enumerate(clients, 1):
        if not isinstance(c, dict):
            return None, f"Client {n}: must be an object."
        to, units, ref = c.get("userid", c.get("to")), c.get("units"), c.get("ref")
        if not isinstance(to, str) or not TO_RE.fullmatch(to.strip()):
            return None, f"Client {n}: 'userid' must be @username or a numeric Telegram ID."
        if not isinstance(units, list) or not units or len(units) > MAX_UNITS_PER_CLIENT:
            return None, f"Client {n}: 'units' must list 1-{MAX_UNITS_PER_CLIENT} units."
        if ref is not None and not (isinstance(ref, str) and REF_RE.fullmatch(ref)):
            return None, f"Client {n}: 'ref' must be up to 64 letters, numbers or . : @ _ -"
        clean = []
        for k, u in enumerate(units, 1):
            if not isinstance(u, dict):
                return None, f"Client {n}, unit {k}: must be an object."
            plate, imei, exp = u.get("plate"), u.get("imei"), u.get("expiry_date")
            name = u.get("user", u.get("name"))
            if not isinstance(plate, str) or not 1 <= len(plate.strip()) <= 100:
                return None, f"Client {n}, unit {k}: 'plate' must be 1-100 characters."
            if not isinstance(imei, str) or not IMEI_RE.fullmatch(imei.strip()):
                return None, f"Client {n}, unit {k}: 'imei' must be 1-32 letters, numbers or -."
            try:
                datetime.strptime(exp, "%Y-%m-%d")
            except (TypeError, ValueError):
                return None, f"Client {n}, unit {k}: 'expiry_date' must be a date like 2027-01-08."
            if name is not None and not (isinstance(name, str) and len(name.strip()) <= 64):
                return None, f"Client {n}, unit {k}: 'user' must be up to 64 characters."
            clean.append(dict(user=to.strip(), name=(name or "").strip(), plate=plate.strip(), imei=imei.strip(), expiry=exp, state="", id=None))
        total += len(clean)
        if total > MAX_UNITS:
            return None, f"At most {MAX_UNITS} units per request."
        out.append(dict(to=to.strip(), units=clean, template=template, phone=phone.strip() if phone else None, ref=ref))
    return out, None


def parse_messages(body):
    """(clean list, None) or (None, error text)."""
    if isinstance(body, dict) and "clients" in body:
        if "messages" in body:
            return None, "Send either 'messages' or 'clients', not both."
        return parse_clients(body)
    msgs = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(msgs, list) or not msgs:
        return None, 'Send JSON like {"messages":[{"to":"@username","text":"..."}]} or {"clients":[...]}.'
    if len(msgs) > API_MAX_BATCH:
        return None, f"At most {API_MAX_BATCH} messages per request."
    out = []
    for n, m in enumerate(msgs, 1):
        if not isinstance(m, dict):
            return None, f"Message {n}: must be an object."
        to, text, ref = m.get("to"), m.get("text"), m.get("ref")
        if not isinstance(to, str) or not TO_RE.fullmatch(to.strip()):
            return None, f"Message {n}: 'to' must be @username or a numeric Telegram ID."
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            return None, f"Message {n}: 'text' must be 1-{MAX_TEXT} characters."
        if ref is not None and not (isinstance(ref, str) and REF_RE.fullmatch(ref)):
            return None, f"Message {n}: 'ref' must be up to 64 letters, numbers or . : @ _ -"
        out.append(dict(to=to.strip(), text=text, ref=ref))
    return out, None


@bp.route("/messages", methods=["POST"])
def send_messages():
    who = authenticate()
    if not isinstance(who, str):
        return who
    denied = forbidden("send")
    if denied:
        return denied
    if (request.content_length or 0) > MAX_BODY:
        return fail(413, "Request too large.")
    idem = request.headers.get("Idempotency-Key", "").strip() or None
    if idem and not IDEM_RE.fullmatch(idem):
        return fail(400, "Idempotency-Key must be 8-64 letters, numbers or . : _ -")
    items, err = parse_messages(request.get_json(silent=True))
    if err:
        return fail(400, err)
    # a repeated Idempotency-Key returns the first job and sends nothing new (and is not counted again)
    day = (who, today_local())
    with _used_lock:
        for k in [k for k in _used if k[1] < today_local() - timedelta(days=1)]:
            del _used[k]
        left = API_MAX_PER_DAY - _used.get(day, 0)
        dup = bot.find_job(who, idem) if idem else None
        if not dup and len(items) > left:
            return fail(429, f"Daily limit reached ({API_MAX_PER_DAY} messages per key per day). Left today: {max(left, 0)}.", left=max(left, 0))
        if not dup:
            _used[day] = _used.get(day, 0) + len(items)
    job, created = bot.submit_plain(items, who, idem)
    if job is None:
        with _used_lock:
            _used[day] = max(0, _used.get(day, 0) - len(items))
        r = fail(429, "Too many jobs are waiting. Try again in a few minutes.")
        r.headers["Retry-After"] = "120"
        return r
    return reply(dict(job_id=job["id"], status=job["status"], accepted=len(job["results"]), duplicate=not created,
                      status_url=f"/api/v1/messages/{job['id']}"), 202 if created else 200)


@bp.route("/messages/<job_id>")
def message_status(job_id):
    who = authenticate()
    if not isinstance(who, str):
        return who
    denied = forbidden("send")
    if denied:
        return denied
    job = bot.get_job(job_id, who)
    if not job:
        return fail(404, "Unknown job.")
    res = job["results"]
    count = lambda s: sum(1 for r in res if r["status"] == s)
    return reply(dict(job_id=job["id"], status=job["status"], total=len(res), sent=count("sent"), failed=count("failed"),
                      skipped=count("skipped"), results=[dict(to=r["to"], ref=r["ref"], status=r["status"], error=r["error"]) for r in res]))


@bp.route("/clients")
def clients():
    """Read the client list (permission 'clients'). Query: page, size (10-500), filter, utype, dmin, dmax, q, sort, dir."""
    who = authenticate()
    if not isinstance(who, str):
        return who
    denied = forbidden("clients")
    if denied:
        return denied
    a = request.args
    d = build_data(thresholds(), filt_args(a), a.get("q"), a.get("page"), a.get("size"), a.get("sort"), a.get("dir", "asc"))
    st = d["stats"]
    return reply(dict(
        total=d["total"], page=d["page"], pages=d["pages"], size=d["size"],
        stats={k: st[k] for k in ("units", "users", "safe", "approaching", "due", "expired", "sent", "ready", "no_user")},
        items=[dict(userid=r["user"], name=r["name"], type=r["type"], user_type=r["user_type"], plate=r["plate"], imei=r["imei"],
                    expiry_date=r["expiry"], days_left=r["days"], status=r["state"], sent_at=r["sent_at"]) for r in d["rows"]]))
