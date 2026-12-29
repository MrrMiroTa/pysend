"""API keys for other websites (Users tab). Admins see the API key any time; the secret is shown once when it is made."""
import hashlib
import re
import secrets

from flask import Blueprint, g, jsonify, request

from .auth import login_required, need
from .config import API_KEYS
from .permissions import API_PERMS, clean_key_perms, key_perms
from .services import api_keys, logs

bp = Blueprint("apikeys", __name__)
NAME_RE = re.compile(r"^[a-z0-9_-]{2,32}$")


def public(k):
    return dict(id=k["id"], name=k["name"], api_key=k["api_key"], active=bool(k["is_active"]), created_at=k["created_at"],
                last_used=k["last_used"] or "", created_by=k["created_by"] or "",
                permissions=sorted(key_perms(k), key=API_PERMS.index))


def new_secret():
    secret = "sk_" + secrets.token_urlsafe(32)
    return secret, hashlib.sha256(secret.encode()).hexdigest()


def once(data):                       # the secret must never be cached
    r = jsonify(data)
    r.headers["Cache-Control"] = "no-store"
    return r


@bp.get("/api/apikeys")
@login_required
@need("users")
def keys_list():
    return jsonify(keys=[public(k) for k in api_keys.list()], legacy=sorted(API_KEYS))


@bp.post("/api/apikeys")
@login_required
@need("users")
def keys_add():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "")).strip().lower()
    perms = clean_key_perms(body.get("permissions", ["send"]))
    if not NAME_RE.match(name):
        return jsonify(error="Name: 2-32 characters, letters, numbers, _ - only (for example mysite)."), 400
    if not perms:
        return jsonify(error="Choose at least one permission."), 400
    if api_keys.get_by_name(name) or name in API_KEYS:
        return jsonify(error="That name already exists."), 409
    key = "pk_" + secrets.token_hex(12)
    secret, h = new_secret()
    api_keys.create(name, key, h, g.user["username"], ",".join(perms))
    logs.add("info", f"{g.user['username']} created API key '{name}' ({', '.join(perms)}).")
    return once(dict(ok=True, name=name, api_key=key, api_secret=secret))


@bp.post("/api/apikeys/<int:kid>/secret")
@login_required
@need("users")
def keys_new_secret(kid):
    k = api_keys.get(kid)
    if not k:
        return jsonify(error="Unknown key."), 404
    secret, h = new_secret()
    api_keys.set_secret(kid, h)
    logs.add("info", f"{g.user['username']} made a new secret for API key '{k['name']}'.")
    return once(dict(ok=True, name=k["name"], api_key=k["api_key"], api_secret=secret))


@bp.post("/api/apikeys/<int:kid>/permissions")
@login_required
@need("users")
def keys_permissions(kid):
    k = api_keys.get(kid)
    if not k:
        return jsonify(error="Unknown key."), 404
    perms = clean_key_perms((request.get_json(silent=True) or {}).get("permissions"))
    if not perms:
        return jsonify(error="Choose at least one permission. To stop a key, disable it."), 400
    api_keys.set_permissions(kid, ",".join(perms))
    logs.add("info", f"{g.user['username']} set API key '{k['name']}' to: {', '.join(perms)}.")
    return jsonify(ok=True)


@bp.post("/api/apikeys/<int:kid>/active")
@login_required
@need("users")
def keys_active(kid):
    k = api_keys.get(kid)
    if not k:
        return jsonify(error="Unknown key."), 404
    on = bool((request.get_json(silent=True) or {}).get("active"))
    api_keys.set_active(kid, on)
    logs.add("info", f"{g.user['username']} {'enabled' if on else 'disabled'} API key '{k['name']}'.")
    return jsonify(ok=True)


@bp.delete("/api/apikeys/<int:kid>")
@login_required
@need("users")
def keys_delete(kid):
    k = api_keys.get(kid)
    if not k:
        return jsonify(error="Unknown key."), 404
    api_keys.delete(kid)
    logs.add("info", f"{g.user['username']} deleted API key '{k['name']}'.")
    return jsonify(ok=True)
