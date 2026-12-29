"""Database layer (SQLAlchemy 2.x). It stores ONLY two things:
   users     - admin login accounts
   api_keys  - keys for other websites that send messages through /api/v1 (secret stored as a hash)
   send_log  - the Report (one row per client message attempt, with the day)
SQLite by default (zero setup). MySQL/MariaDB/PostgreSQL via DATABASE_URL."""
import calendar, os, re
from datetime import date

from sqlalchemy import (Boolean, Column, Integer, LargeBinary, MetaData, String, Table, case, create_engine, delete,
                        event, func, inspect, insert, or_, select, text, update)
from sqlalchemy.engine import make_url

from timeutil import now

md = MetaData()
users = Table(
    "users", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("is_active", Boolean, nullable=False, default=True),
    Column("created_at", String(19), default=""),
    Column("last_login", String(19), default=""),
    Column("permissions", String(400)),                         # "send,import,..." ; NULL = not set yet (old accounts)
)
api_keys = Table(
    "api_keys", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", String(32), nullable=False, unique=True),     # which website it is for, e.g. mysite
    Column("api_key", String(48), nullable=False, unique=True),  # public part, always visible to admins
    Column("secret_hash", String(64), nullable=False),           # SHA-256 of the secret (the secret itself is shown once)
    Column("is_active", Boolean, nullable=False, default=True),
    Column("created_at", String(19), default=""),
    Column("last_used", String(19), default=""),
    Column("created_by", String(64), default=""),
    Column("permissions", String(100)),                          # "send,clients"; NULL = "send" (keys made before permissions)
)
send_log = Table(
    "send_log", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", String(19), index=True),                       # 2026-11-09 14:24:20
    Column("day", String(10), index=True),                      # 2026-11-09  (report by day)
    Column("batch", String(20)),
    Column("user", String(190)),                                # client @username / ID
    Column("units", Integer),
    Column("plates", String(400)),
    Column("status", String(10), index=True),                   # sent / failed / skipped
    Column("reason", String(300)),
    Column("detail", String(500)),
    Column("sent_by", String(64)),                              # which admin pressed Send
)


send_unit_log = Table(                                          # the Report, one row per plate (for the Excel export)
    "send_unit_log", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", String(19), index=True),                       # date + time sent
    Column("day", String(10), index=True),
    Column("batch", String(20)),
    Column("user", String(190)),
    Column("name", String(190)),                                # e.g. WL112
    Column("plate", String(190)),
    Column("imei", String(64)),
    Column("expiry", String(32)),
    Column("status", String(10), index=True),                   # sent / failed / skipped
    Column("user_type", String(12)),                            # paid_off / rental
    Column("kind", String(8)),                                  # manual / auto
)

change_log = Table(                                             # what an admin changed (expiry date, Username/ID, import)
    "change_log", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", String(19), index=True),
    Column("day", String(10), index=True),
    Column("actor", String(64)),
    Column("action", String(12), index=True),                   # expiry / user / import
    Column("name", String(190)),
    Column("plate", String(190)),
    Column("old_value", String(190)),
    Column("new_value", String(190)),
)

app_files = Table(                                              # copy of the client list (so it survives a redeploy)
    "app_files", md,
    Column("name", String(64), primary_key=True),
    Column("data", LargeBinary(16_000_000)),                    # MEDIUMBLOB on MySQL, BYTEA on PostgreSQL
    Column("source_name", String(120)),
    Column("updated", String(19)),
)

RETENTION_MONTHS = 3                                            # the Report keeps only the last 3 months


def months_before(d, n=RETENTION_MONTHS):
    """Same calendar day n months earlier (clamped to the month's length)."""
    y, m = d.year, d.month - n
    while m < 1:
        m, y = m + 12, y - 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def data_dir(base):
    """Where files live. Default ./data ; on Render set DATA_DIR to the persistent disk mount (e.g. /var/data)."""
    return os.path.abspath(os.getenv("DATA_DIR") or os.path.join(base, "data"))


def database_url(base):
    url = (os.getenv("DATABASE_URL") or "").strip()
    for prefix in ("postgres://", "postgresql://"):  # Render/Heroku style -> the psycopg2 driver we ship
        if url.startswith(prefix):
            url = "postgresql+psycopg2://" + url[len(prefix):]
    if not url:
        return "sqlite:///" + os.path.join(data_dir(base), "app.sqlite3").replace("\\", "/")
    if url.startswith("sqlite:///") and not url.startswith("sqlite:////") and not re.match(r"sqlite:///[A-Za-z]:", url):
        return "sqlite:///" + os.path.join(base, url[len("sqlite:///"):]).replace("\\", "/")
    return url


def _migrate(eng):
    """Add columns that older databases lack. One short transaction per statement (never two connections at once),
    and a retry when the host drops the connection (Neon closes idle SSL connections)."""
    import time
    wanted = (("send_log", "day", "VARCHAR(10)"), ("send_log", "sent_by", "VARCHAR(64)"),
              ("send_unit_log", "user_type", "VARCHAR(12)"), ("send_unit_log", "kind", "VARCHAR(8)"),
              ("users", "permissions", "VARCHAR(400)"), ("api_keys", "permissions", "VARCHAR(100)"))
    for table, col, ddl in wanted:
        for attempt in range(4):
            try:
                have = {x["name"] for x in inspect(eng).get_columns(table)}
                if col in have:
                    break
                with eng.begin() as c:
                    c.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
                    if (table, col) == ("send_log", "day"):
                        c.execute(text("UPDATE send_log SET day=SUBSTR(ts,1,10)"))
                break
            except Exception:
                if attempt == 3:
                    raise
                eng.dispose()                                   # drop dead pooled connections, then try again
                time.sleep(1 + attempt)


def make_engine(url):
    kw = dict(pool_pre_ping=True)
    sqlite = url.startswith("sqlite")
    if sqlite:
        kw["connect_args"] = {"check_same_thread": False, "timeout": 30}
        db = make_url(url).database
        if db:
            os.makedirs(os.path.dirname(os.path.abspath(db)), exist_ok=True)
    else:
        kw["pool_recycle"] = 1800
        if url.startswith("postgresql"):                  # keep the SSL connection alive (Neon drops idle ones)
            kw["connect_args"] = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 5}
    eng = create_engine(url, **kw)
    if sqlite:
        @event.listens_for(eng, "connect")
        def _pragma(dbapi, _):  # WAL: readers don't block the sender thread
            cur = dbapi.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
    md.create_all(eng)
    _migrate(eng)
    return eng


def _stamp():
    return now().strftime("%Y-%m-%d %H:%M:%S")


class UserStore:
    """Admin login accounts."""
    def __init__(self, engine):
        self.e = engine

    def _one(self, where):
        with self.e.connect() as c:
            r = c.execute(select(users).where(where)).mappings().first()
            return dict(r) if r else None

    def get(self, uid):
        return self._one(users.c.id == uid)

    def get_by_name(self, name):
        return self._one(users.c.username == name)

    def count(self):
        with self.e.connect() as c:
            return c.execute(select(func.count()).select_from(users)).scalar()

    def list(self):
        with self.e.connect() as c:
            return [dict(r) for r in c.execute(select(users).order_by(users.c.id)).mappings()]

    def create(self, username, pw_hash, permissions=None):
        with self.e.begin() as c:
            return c.execute(insert(users).values(username=username, password_hash=pw_hash, is_active=True,
                                                  created_at=_stamp(), last_login="",
                                                  permissions=permissions)).inserted_primary_key[0]

    def _set(self, uid, **vals):
        with self.e.begin() as c:
            c.execute(update(users).where(users.c.id == uid).values(**vals))

    def set_password(self, uid, pw_hash): self._set(uid, password_hash=pw_hash)
    def set_active(self, uid, active): self._set(uid, is_active=bool(active))
    def touch_login(self, uid): self._set(uid, last_login=_stamp())
    def set_permissions(self, uid, perms): self._set(uid, permissions=perms)

    def delete(self, uid):
        with self.e.begin() as c:
            c.execute(delete(users).where(users.c.id == uid))


class ApiKeyStore:
    """API keys of other websites. Only the hash of the secret is stored."""
    def __init__(self, engine):
        self.e = engine

    def _one(self, where):
        with self.e.connect() as c:
            r = c.execute(select(api_keys).where(where)).mappings().first()
            return dict(r) if r else None

    def get(self, kid):
        return self._one(api_keys.c.id == kid)

    def get_by_key(self, api_key):
        return self._one(api_keys.c.api_key == api_key)

    def get_by_name(self, name):
        return self._one(api_keys.c.name == name)

    def list(self):
        with self.e.connect() as c:
            return [dict(r) for r in c.execute(select(api_keys).order_by(api_keys.c.id)).mappings()]

    def create(self, name, api_key, secret_hash, by="", permissions="send"):
        with self.e.begin() as c:
            return c.execute(insert(api_keys).values(name=name, api_key=api_key, secret_hash=secret_hash, is_active=True,
                                                     created_at=_stamp(), last_used="", created_by=by[:64],
                                                     permissions=permissions)).inserted_primary_key[0]

    def _set(self, kid, **vals):
        with self.e.begin() as c:
            c.execute(update(api_keys).where(api_keys.c.id == kid).values(**vals))

    def set_secret(self, kid, secret_hash): self._set(kid, secret_hash=secret_hash)
    def set_active(self, kid, active): self._set(kid, is_active=bool(active))
    def set_permissions(self, kid, permissions): self._set(kid, permissions=permissions)
    def touch(self, kid): self._set(kid, last_used=_stamp())

    def delete(self, kid):
        with self.e.begin() as c:
            c.execute(delete(api_keys).where(api_keys.c.id == kid))


class FileStore:
    """Keeps small files (the client list .xlsx, a few hundred KB) in the database, one row per name."""

    def __init__(self, engine):
        self.e = engine

    def save(self, name, data, source_name=""):
        with self.e.begin() as c:                                # delete + insert = works on SQLite/MySQL/PostgreSQL
            c.execute(delete(app_files).where(app_files.c.name == name))
            c.execute(insert(app_files).values(name=name, data=data, source_name=(source_name or "")[:120], updated=_stamp()))

    def load(self, name):
        """-> (bytes, source_name) or None."""
        with self.e.connect() as c:
            r = c.execute(select(app_files.c.data, app_files.c.source_name).where(app_files.c.name == name)).first()
        return (bytes(r[0]), r[1] or "") if r and r[0] else None


class History:
    """The Report. Every filter takes an optional day range (YYYY-MM-DD strings, inclusive)."""
    def __init__(self, engine):
        self.e = engine

    def add(self, ts, batch, user, units, plates, status, reason="", detail="", sent_by="", unit_rows=(), kind="manual"):
        with self.e.begin() as c:
            c.execute(insert(send_log).values(
                ts=ts, day=ts[:10], batch=batch, user=user[:190], units=units, plates=plates[:400], status=status,
                reason=(reason or "")[:300], detail=(detail or "")[:500], sent_by=(sent_by or "")[:64]))
            if unit_rows:
                c.execute(insert(send_unit_log), [dict(
                    ts=ts, day=ts[:10], batch=batch, user=user[:190], name=(u.get("name") or "")[:190],
                    plate=(u.get("plate") or "")[:190], imei=(u.get("imei") or "")[:64],
                    expiry=(u.get("expiry") or "")[:32], status=status,
                    user_type=(u.get("user_type") or "paid_off")[:12], kind=kind[:8]) for u in unit_rows])
        try:
            self.purge(date.fromisoformat(ts[:10]))                 # every new day pushes the oldest day out
        except Exception:
            pass                                                    # never lose a report row because cleanup failed

    @staticmethod
    def keep_from(today):
        """First day that is still kept: today minus 3 months (on 02-04 the data of 01-01 is gone)."""
        return months_before(today).isoformat()

    def purge(self, today):
        cut = self.keep_from(today)
        with self.e.begin() as c:
            n = c.execute(delete(send_log).where(send_log.c.day < cut)).rowcount or 0
            n += c.execute(delete(send_unit_log).where(send_unit_log.c.day < cut)).rowcount or 0
            n += c.execute(delete(change_log).where(change_log.c.day < cut)).rowcount or 0
        return n

    def add_changes(self, ts, actor, rows):
        """rows: dicts with action, name, plate, old_value, new_value (one per plate changed by the admin)."""
        if not rows:
            return
        with self.e.begin() as c:
            c.execute(insert(change_log), [dict(
                ts=ts, day=ts[:10], actor=(actor or "")[:64], action=r["action"], name=(r.get("name") or "")[:190],
                plate=(r.get("plate") or "")[:190], old_value=(r.get("old_value") or "")[:190],
                new_value=(r.get("new_value") or "")[:190]) for r in rows])
        try:
            self.purge(date.fromisoformat(ts[:10]))
        except Exception:
            pass

    def changes(self, action="all", d_from=None, d_to=None, q="", limit=5000):
        s = select(change_log).order_by(change_log.c.id.desc()).limit(limit)
        if action in ("expiry", "user", "import"):
            s = s.where(change_log.c.action == action)
        if d_from:
            s = s.where(change_log.c.day >= d_from)
        if d_to:
            s = s.where(change_log.c.day <= d_to)
        q = re.sub(r"[%_\\]", "", (q or "").strip())[:80]
        if q:
            like = f"%{q}%"
            s = s.where(or_(change_log.c.name.ilike(like), change_log.c.plate.ilike(like), change_log.c.actor.ilike(like),
                            change_log.c.new_value.ilike(like)))
        with self.e.connect() as c:
            return [dict(r) for r in c.execute(s).mappings()]

    def change_detail(self, ts, actor, action, limit=5000):
        """Every plate of ONE admin change (same time, admin and action)."""
        s = (select(change_log).where(change_log.c.ts == ts, change_log.c.actor == actor, change_log.c.action == action)
             .order_by(change_log.c.id).limit(limit))
        with self.e.connect() as c:
            return [dict(r) for r in c.execute(s).mappings()]

    @staticmethod
    def _unit_where(q, d_from, d_to, imei="", user=""):
        if d_from:
            q = q.where(send_unit_log.c.day >= d_from)
        if d_to:
            q = q.where(send_unit_log.c.day <= d_to)
        imei = re.sub(r"[%_\\\s]", "", (imei or ""))[:40]
        if imei:
            q = q.where(send_unit_log.c.imei.ilike(f"%{imei}%"))
        user = re.sub(r"[%_\\]", "", (user or "").strip())[:80]
        if user:
            like = f"%{user}%"
            q = q.where(or_(send_unit_log.c.name.ilike(like), send_unit_log.c.user.ilike(like), send_unit_log.c.plate.ilike(like)))
        return q

    def batches(self, d_from=None, d_to=None, imei="", user="", limit=100000):
        """Report master: one entry per send run (batch). Plates/clients are counted from the units that match the filter."""
        q = self._unit_where(select(send_unit_log).order_by(send_unit_log.c.id.desc()).limit(limit), d_from, d_to, imei, user)
        with self.e.connect() as c:
            rows = [dict(r) for r in c.execute(q).mappings()]
        out = {}
        for r in rows:
            b = out.setdefault((r["day"], r["batch"]), dict(day=r["day"], batch=r["batch"], ts=r["ts"], kind=r.get("kind") or "manual",
                                                            sent=0, failed=0, skipped=0, paid_off=0, rental=0, clients=set(), lo=None, hi=None))
            b[r["status"]] = b.get(r["status"], 0) + 1
            b["ts"] = min(b["ts"], r["ts"])
            if r["status"] == "sent":
                b["clients"].add(r["user"])
                b["rental" if r.get("user_type") == "rental" else "paid_off"] += 1
            try:
                d = (date.fromisoformat(r["expiry"][:10]) - date.fromisoformat(r["day"])).days
                b["lo"] = d if b["lo"] is None else min(b["lo"], d)
                b["hi"] = d if b["hi"] is None else max(b["hi"], d)
            except (ValueError, TypeError):
                pass
        res = []
        for b in sorted(out.values(), key=lambda x: x["ts"], reverse=True):
            b["clients"] = len(b["clients"])
            res.append(b)
        return res

    def batch_units(self, day, batch, imei="", user=""):
        """Report detail of one send run."""
        q = select(send_unit_log).where(send_unit_log.c.day == day, send_unit_log.c.batch == batch).order_by(send_unit_log.c.id)
        q = self._unit_where(q, None, None, imei, user)
        with self.e.connect() as c:
            return [dict(r) for r in c.execute(q).mappings()]

    def unit_rows(self, status="all", d_from=None, d_to=None, limit=100000):
        q = select(send_unit_log).order_by(send_unit_log.c.id.desc()).limit(limit)
        if status in ("sent", "failed", "skipped"):
            q = q.where(send_unit_log.c.status == status)
        if d_from:
            q = q.where(send_unit_log.c.day >= d_from)
        if d_to:
            q = q.where(send_unit_log.c.day <= d_to)
        with self.e.connect() as c:
            return [dict(r) for r in c.execute(q).mappings()]

    @staticmethod
    def _count(status):
        return func.coalesce(func.sum(case((send_log.c.status == status, 1), else_=0)), 0)

    @staticmethod
    def _range(q, d_from, d_to):
        if d_from:
            q = q.where(send_log.c.day >= d_from)
        if d_to:
            q = q.where(send_log.c.day <= d_to)
        return q

    def days(self, d_from=None, d_to=None, limit=400):
        q = select(send_log.c.day, func.count().label("total"), self._count("sent").label("sent"),
                   self._count("failed").label("failed"), self._count("skipped").label("skipped"))
        q = self._range(q, d_from, d_to).group_by(send_log.c.day).order_by(send_log.c.day.desc()).limit(limit)
        with self.e.connect() as c:
            return [{k: (v if k == "day" else int(v)) for k, v in r.items()} for r in c.execute(q).mappings()]

    def rows(self, status="all", d_from=None, d_to=None, limit=1000):
        q = select(send_log).order_by(send_log.c.id.desc()).limit(limit)
        if status in ("sent", "failed", "skipped"):
            q = q.where(send_log.c.status == status)
        with self.e.connect() as c:
            return [dict(r) for r in c.execute(self._range(q, d_from, d_to)).mappings()]

    def summary(self, d_from=None, d_to=None):
        q = select(func.count().label("total"), self._count("sent").label("sent"),
                   self._count("failed").label("failed"), self._count("skipped").label("skipped"),
                   func.count(func.distinct(case((send_log.c.status == "sent", send_log.c.user)))).label("clients_sent"))
        with self.e.connect() as c:
            return {k: int(v) for k, v in c.execute(self._range(q, d_from, d_to)).mappings().one().items()}
