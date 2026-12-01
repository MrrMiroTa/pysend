"""ExcelManager: all spreadsheet reading/writing. Thread-safe and crash-safe."""
import atexit, io, os, re, tempfile, threading, time
from datetime import date, datetime, timedelta
import numpy as np
import pandas as pd
from timeutil import now as now_local, today as today_local

COLUMNS = ["type", "plate", "imei", "expiry_date", "status", "sent_at"]            # required
OPTIONAL = ["user", "name", "note", "user_type"]   # user = Telegram Username/ID (filled later); name = e.g. WL112; note = renewal note; user_type = rental / paid_off
ALL_COLS = ["user", "type", "user_type", "plate", "imei", "expiry_date", "status", "sent_at", "name", "note"]
# Header names we accept (compared lower-case, ignoring spaces / _ / - / "/"). Khmer headers too.
SYNONYMS = {
    "user": "user userid username userorid useridorusername telegram telegramid telegramuser telegramusername chatid client clientid contact",
    "type": "type clienttype customertype category ប្រភេទ",
    "plate": "plate platenumber platenum plateno licenseplate licenceplate vehicle vehicleplate ស្លាកលេខ",
    "imei": "imei imeino imeinumber deviceimei uid",
    "expiry_date": "expirydate expirationdate expiry expire expiredate expiration expdate enddate duedate ថ្ងៃផុតកំណត់",
    "status": "status", "sent_at": "sentat",
    "name": "name devicename unitname vehiclename trackername gpsname creator ឈ្មោះ",
    "note": "note renewalnote",
    "user_type": "usertype rentaltype paymenttype contracttype",
}
SYN = {k: canon for canon, words in SYNONYMS.items() for k in words.split()}


def _key(name):
    return re.sub(r"[^0-9a-zA-Z\u1780-\u17ff]+", "", str(name)).lower()
DUE_MAX = 6          # days left: 0..6  -> "Due" (red)            (display only)
APPROACH_MAX = 29    # days left: 7..29 -> "Approaching" (amber)   >= 30 -> "Safe" (green)
RENTAL_DEFAULT = 30  # rental units get their message this many days (1 month) before expiry


def norm_utype(v):
    """user_type cell -> 'rental' or 'paid_off' (empty / anything else = paid_off)."""
    s = str(v or "").strip()
    return "rental" if re.sub(r"[^a-z]", "", s.lower()).startswith("rent") or "ជួល" in s else "paid_off"


def _read(path):
    """Read the FIRST sheet (header in row 1). The required columns + the optional "user" and "name" columns are
    kept; every other column (notes, etc.) is ignored. If a required column is missing the whole file is rejected."""
    if path.lower().endswith(".csv"):
        df = pd.read_csv(path, dtype=str, encoding="utf-8-sig").fillna("")  # utf-8-sig: Excel-saved CSV with Khmer
    else:
        df = pd.read_excel(path, dtype=str, engine="openpyxl").fillna("")  # str keeps IMEI & Khmer intact
    found = [str(c).strip() for c in df.columns]
    keys = [_key(c) for c in found]
    if "plate" not in keys and "name" in keys and "uid" in keys and "imei" not in keys:
        # Layout "userid | type | user_type | Name | UID | expiration_date | Creator | ...":
        # Name = plate number, UID = IMEI, Creator = the client's name (e.g. WL112)
        found[keys.index("name")] = "plate"
        keys[keys.index("name")] = "plate"
        df.columns = found
    if "userid" in keys and "user" in keys and "name" not in keys:
        # Layout "userid | ... | user":  userid = Telegram Username/ID, user = the client's name (e.g. WL112)
        found[keys.index("user")] = "name"
        keys[keys.index("user")] = "name"
        df.columns = found
    picked = {}                                    # required column -> position in the file
    for canon in COLUMNS + ["user"]:               # 1st: exact names (type, plate, imei, expiry_date, status, sent_at, user)
        if _key(canon) in keys:
            picked[canon] = keys.index(_key(canon))
    for pos, k in enumerate(keys):                 # 2nd: friendly alternative names, only for what is still missing
        canon = SYN.get(k)
        if canon and canon not in picked and pos not in picked.values():
            picked[canon] = pos
    if "user" not in picked and "id" in keys:      # a bare "ID" column = last resort for user
        picked["user"] = keys.index("id")
    for canon in OPTIONAL:                         # optional columns: exact name first, then friendly names
        if canon in picked:
            continue
        for pos, k in enumerate(keys):
            if pos not in picked.values() and (k == _key(canon) or SYN.get(k) == canon):
                picked[canon] = pos
                break
    missing = [c for c in COLUMNS if c not in picked]
    if missing:
        raise ValueError(
            f"Missing column(s): {', '.join(missing)}. The file must contain: {', '.join(COLUMNS)} "
            f"(optional: user, name; other columns are ignored). Columns found: {', '.join(found[:15]) or 'none'}. "
            "Use the template button to get a correct file. "
            "ឯកសារត្រូវមាន column ដែលចាំបាច់ ទើប import បាន (user និង name អាចទុកចោលបាន)។")
    have = [c for c in ALL_COLS if c in picked]
    df = df.iloc[:, [picked[c] for c in have]].copy()      # keep ONLY the known columns, in this order
    df.columns = have
    for col in OPTIONAL:
        if col not in df.columns:
            df[col] = ""                                   # old files without the optional column still import
    df = df[ALL_COLS]
    for col in ALL_COLS:
        df[col] = df[col].astype(str).str.strip()
    blank = (df[["user", "type", "plate", "imei", "expiry_date"]] == "").all(axis=1)  # empty/formatted-only rows
    df = df[~blank]
    rows_xl = (df.index + 2).tolist()              # row numbers as Excel shows them (row 1 = header)
    df = df.reset_index(drop=True)
    raw = df["expiry_date"]
    d = pd.to_datetime(raw, format="ISO8601", errors="coerce")        # 2026-11-10 / Excel date cells
    rest = d.isna() & (raw != "")
    if rest.any():                                                     # 10-11-2026 or 10/11/2026 = day first
        d[rest] = pd.to_datetime(raw[rest], dayfirst=True, errors="coerce", format="mixed")
    df["expiry_date"] = d.dt.strftime("%Y-%m-%d").fillna("")
    df["type"] = df["type"].replace("", "Normal")
    df["user_type"] = df["user_type"].map(norm_utype)
    df["status"] = df["status"].map(lambda v: "Sent" if v.lower() == "sent" else "")
    warns = []
    for label, mask in (("have no valid expiry date", df["expiry_date"] == ""),):   # no Username/ID is allowed: the admin fills it in
        idx = [rows_xl[k] for k in mask[mask].index]
        if idx:
            warns.append(f"{len(idx)} row(s) {label} (Excel rows {', '.join(map(str, idx[:8]))}{'…' if len(idx) > 8 else ''})")
    df.attrs["warnings"] = warns
    return df


def imei_key(v):
    """IMEI compared without spaces/dashes/'.0' and case, so '8620 1234…' and '862012345…0' count as the same device."""
    return re.sub(r"[^0-9a-z]", "", re.sub(r"\.0+$", "", str(v or "").strip()).lower())


def safe_cell(v):
    """Neutralise spreadsheet formula injection (=,+,-,@) in exported cells."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


class ExcelManager:
    """The client list. Built for tens of thousands of units:
       * the sheet is read from disk ONCE and kept in memory (no re-reading Excel on every click),
       * 'Sent' marks are applied in memory instantly and written to the file in the background
         (at most every few seconds, and always at the end of a batch / on shutdown),
       * the computed list is cached until something changes."""
    FLUSH_DELAY = 3.0

    STORE_KEY = "clients_working"

    def __init__(self, path, store=None):
        self.path = path
        self.store = store          # optional FileStore: a copy of the file lives in the database
        self.lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._name_file = os.path.join(os.path.dirname(os.path.abspath(path)), "source_name.txt")
        self._df, self._version, self._dirty, self._timer = None, 0, False, None
        self._cache = {}
        self.save_error = ""
        self.last_warnings = []
        atexit.register(self._flush_quiet)

    @property
    def source_name(self):
        try:
            return open(self._name_file, encoding="utf-8").read().strip() or os.path.basename(self.path)
        except OSError:
            return os.path.basename(self.path)

    # ---- disk ----
    def _save(self, df):
        path = self.path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=os.path.dirname(os.path.abspath(path)))
        os.close(fd)
        df.to_excel(tmp, index=False, engine="openpyxl")
        for attempt in range(6):  # Windows: antivirus/Excel can hold the file for a moment
            try:
                os.replace(tmp, path)  # atomic: never leaves a half-written file
                return
            except PermissionError:
                if attempt == 5:
                    try: os.remove(tmp)
                    except OSError: pass
                    raise PermissionError(f"Cannot write {path}. Close it in Excel / check folder permissions.")
                time.sleep(1)

    def _push_to_store(self):
        if self.store is None or not os.path.exists(self.path):
            return
        with open(self.path, "rb") as f:
            self.store.save(self.STORE_KEY, f.read(), self.source_name)

    def restore_if_missing(self):
        """Fresh container (redeploy / restart on a host without disk): bring the client list back from the database."""
        if self.store is None or os.path.exists(self.path):
            return False
        try:
            row = self.store.load(self.STORE_KEY)
        except Exception as e:
            self.save_error = f"Could not read the saved client list from the database ({type(e).__name__})"
            return False
        if not row:
            return False
        data, name = row
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with open(self.path, "wb") as f:
            f.write(data)
        if name:
            with open(self._name_file, "w", encoding="utf-8") as f:
                f.write(name)
        return True

    def _load(self):  # lock held
        if self._df is None:
            self.restore_if_missing()
            self._df = _read(self.path) if os.path.exists(self.path) else pd.DataFrame(columns=ALL_COLS)
        return self._df

    def _changed(self):  # lock held
        self._version += 1
        self._cache.clear()
        self._dirty = True
        if self._timer is None:
            self._timer = threading.Timer(self.FLUSH_DELAY, self._flush_quiet)
            self._timer.daemon = True
            self._timer.start()

    def flush(self, raise_errors=False):
        """Write pending changes to the Excel file now."""
        with self.lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if not self._dirty or self._df is None:
                return
            snap, self._dirty = self._df.copy(), False
        try:
            with self._save_lock:
                self._save(snap)
                self._push_to_store()                       # database copy; on error it is retried like the file
            self.save_error = ""
        except Exception as e:
            self.save_error = f"{type(e).__name__}: {e}"
            with self.lock:
                self._dirty = True
                if self._timer is None:  # try again in 10 s
                    self._timer = threading.Timer(10, self._flush_quiet)
                    self._timer.daemon = True
                    self._timer.start()
            if raise_errors:
                raise

    def _flush_quiet(self):
        try:
            self.flush()
        except Exception:
            pass

    # ---- data ----
    def records(self, normal_days, company_days, rental_days=RENTAL_DEFAULT, today=None):
        today = today or today_local()
        key = (normal_days, company_days, rental_days, today)
        with self.lock:
            hit = self._cache.get(key)
            if hit is not None:
                return hit
            df = self._load()
            exp = pd.to_datetime(df["expiry_date"], errors="coerce")
            days = (exp - pd.Timestamp(today)).dt.days
            utype = (df["user_type"] if "user_type" in df.columns else pd.Series([""] * len(df))).map(norm_utype)
            is_rental = (utype == "rental").to_numpy()
            # WHEN a message is sent: paid_off = Normal / Company days, rental = 1 month before expiry
            thr = np.where(is_rental, rental_days, np.where(df["type"].str.lower().str.startswith("comp"), company_days, normal_days))
            sent = (df["status"].str.lower() == "sent").to_numpy()
            d = days.to_numpy(dtype="float64", na_value=np.nan)
            # WHAT the dashboard shows: Due 0..6, Approaching 7..29, Safe >= 30 (same for everybody)
            state = np.select([sent, np.isnan(d), d < 0, d <= DUE_MAX, d <= APPROACH_MAX],
                              ["sent", "invalid", "expired", "due", "approaching"], default="safe")
            ok = ~sent & ~np.isnan(d) & (d >= 0) & (d <= thr)                    # eligible for sending now
            names = df["name"] if "name" in df.columns else [""] * len(df)  # working file saved before "name" existed
            notes = df["note"] if "note" in df.columns else [""] * len(df)
            out = [dict(id=i, user=u, name=nm, type=t or "Normal", user_type=ut, plate=p, imei=m, expiry=e,
                        days=(None if x != x else int(x)), state=s, sent_at=a, note=no, thr=int(th), eligible=bool(o))
                   for i, u, nm, no, t, ut, p, m, e, x, s, a, th, o in zip(
                       range(len(df)), df["user"], names, notes, df["type"], utype, df["plate"], df["imei"],
                       df["expiry_date"], d.tolist(), state.tolist(), df["sent_at"], thr.tolist(), ok.tolist())]
            self._cache = {key: out}
            return out

    def mark_sent(self, ids):
        """Instant (in memory). The file is written in the background, or by flush()."""
        with self.lock:
            df = self._load()
            ok = [int(i) for i in ids if 0 <= int(i) < len(df)]
            if ok:
                df.loc[ok, "status"] = "Sent"
                df.loc[ok, "sent_at"] = now_local().strftime("%Y-%m-%d %H:%M")
                self._changed()

    @property
    def version(self):
        return self._version

    @staticmethod
    def dmy(iso):
        try:
            return date.fromisoformat(str(iso)[:10]).strftime("%d-%m-%Y")
        except ValueError:
            return str(iso or "")

    def update_expiry(self, ids, iso_date, actor=""):
        """The customer renewed: set the new expiry date, write a note with the day it was updated, and clear 'Sent',
        so the plate shows up again (Approaching / Due) when the new date gets close. Returns what changed."""
        changes, stamp = [], now_local().strftime("%d-%m-%Y")
        with self.lock:
            df = self._load()
            ok = sorted({int(i) for i in ids if 0 <= int(i) < len(df)})
            for i in ok:
                old = str(df.at[i, "expiry_date"])
                changes.append(dict(name=df.at[i, "name"], plate=df.at[i, "plate"], old_value=old, new_value=iso_date))
                df.at[i, "note"] = f"Updated {stamp} · was {self.dmy(old)}" + (f" · by {actor}" if actor else "")
            if ok:
                df.loc[ok, "expiry_date"] = iso_date
                df.loc[ok, "status"] = ""
                df.loc[ok, "sent_at"] = ""
                self._changed()
        if ok:
            self.flush(raise_errors=True)          # also copies it to the database right away
        return changes

    @staticmethod
    def clean_user(v):
        """@username, username, t.me/username or a numeric Telegram ID -> the form the bot sends to."""
        s = re.sub(r"^(https?://)?(www\.)?t\.me/", "@", str(v or "").strip())
        if re.fullmatch(r"-?\d{5,15}", s) or re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{4,31}", s):
            return s
        raise ValueError("Username/ID is not valid. Use @username (5-32 letters, digits, _) or a numeric Telegram ID.")

    def set_user(self, name, user):
        """Apply one Username/ID to EVERY plate that has this Name (e.g. WL012 with 10 plates)."""
        key, user = str(name or "").strip().lower(), self.clean_user(user)
        if not key:
            raise ValueError("Name is empty.")
        with self.lock:
            df = self._load()
            m = df["name"].str.strip().str.lower() == key
            changes = [dict(name=r["name"], plate=r["plate"], old_value=r["user"], new_value=user) for _, r in df[m].iterrows()]
            if changes:
                df.loc[m, "user"] = user
                self._changed()
        if changes:
            self.flush(raise_errors=True)
        return changes

    def names(self, limit=5000):
        """[(name, plates, plates_with_user)] for the Fill Username/ID box."""
        with self.lock:
            df = self._load()
            d = df[df["name"].str.strip() != ""]
            if d.empty:
                return []
            g = d.assign(has=(d["user"].str.strip() != "")).groupby("name").agg(plates=("plate", "size"), with_user=("has", "sum"))
            ids = {n: sorted({u.strip() for u in grp["user"] if u.strip()}) for n, grp in d.groupby("name")}   # current Username/ID(s)
            return [dict(name=n, plates=int(r.plates), with_user=int(r.with_user), ids=ids.get(n, []))
                    for n, r in g.iterrows()][:limit]

    def merge_from_upload(self, file_storage):
        """Add the rows of a new file to the CURRENT list. A row whose IMEI is already in the list (or appears
        earlier in the new file) is skipped; rows without an IMEI cannot be checked, so they are skipped too.
        The old rows and their 'Sent' marks are not touched."""
        ext = ".csv" if file_storage.filename.lower().endswith(".csv") else ".xlsx"
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=ext, dir=os.path.dirname(os.path.abspath(self.path)))
        os.close(fd)
        try:
            file_storage.save(tmp)
            new = _read(tmp)                                   # raises on bad format / missing columns
            self.last_warnings = list(new.attrs.get("warnings", []))
            with self.lock:
                cur = self._load()
                keys = new["imei"].map(imei_key)
                empty = keys == ""
                dup_old = keys.isin({imei_key(x) for x in cur["imei"]} - {""}) & ~empty
                dup_file = keys.duplicated(keep="first") & ~empty & ~dup_old       # the same IMEI twice in the new file
                add = new[~(empty | dup_old | dup_file)]
                if len(add):
                    if cur.empty:
                        open(self._name_file, "w", encoding="utf-8").write(
                            os.path.basename(file_storage.filename.replace("\\", "/"))[:80])
                    self._df = pd.concat([cur, add], ignore_index=True)
                    self._changed()
                skipped = new[dup_old | dup_file]["imei"].tolist()
                result = dict(total=len(new), added=len(add), duplicates=int((dup_old | dup_file).sum()),
                              no_imei=int(empty.sum()), dup_imeis=skipped[:8])
            if result["added"]:
                self.flush(raise_errors=True)                  # also copies it to the database right away
            return result
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def replace_from_upload(self, file_storage):
        """Validate an uploaded workbook fully before it replaces the current list."""
        ext = ".csv" if file_storage.filename.lower().endswith(".csv") else ".xlsx"
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=ext, dir=os.path.dirname(os.path.abspath(self.path)))
        os.close(fd)
        try:
            file_storage.save(tmp)
            df = _read(tmp)  # raises on bad format / missing columns
            self.last_warnings = list(df.attrs.get("warnings", []))
            with self.lock:
                self._df = df
                self._changed()
                open(self._name_file, "w", encoding="utf-8").write(
                    os.path.basename(file_storage.filename.replace("\\", "/"))[:80])
            self.flush(raise_errors=True)
            return len(df)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    @staticmethod
    def export(rows):
        """Same columns the importer needs (so the file can be imported again) + info columns that import ignores."""
        df = pd.DataFrame([{"user": safe_cell(r["user"]), "name": safe_cell(r.get("name", "")), "type": safe_cell(r["type"]),
                            "user_type": r.get("user_type", "paid_off"), "plate": safe_cell(r["plate"]),
                            "imei": safe_cell(r["imei"]), "expiry_date": r["expiry"],
                            "status": "Sent" if r["state"] == "sent" else "", "sent_at": safe_cell(r["sent_at"]),
                            "days_remaining": r["days"], "state": r["state"]} for r in rows],
                          columns=ALL_COLS + ["days_remaining", "state"])
        return ExcelManager._xlsx(df)

    @staticmethod
    def _xlsx(df):
        """Write in the layout of the client file: userid = Telegram Username/ID, user = the Name (WL112)."""
        df = df.rename(columns={"user": "userid", "name": "user"})
        first = ["userid", "type", "user_type", "plate", "imei", "expiry_date", "user", "status", "sent_at"]
        df = df[first + [c for c in df.columns if c not in first]]
        buf = io.BytesIO()
        df.to_excel(buf, index=False, engine="openpyxl")
        buf.seek(0)
        return buf

    @staticmethod
    def template():
        nxt = (today_local() + timedelta(days=10)).isoformat()
        df = pd.DataFrame([["@username", "Normal", "paid_off", "ភ្នំពេញ 2A-1234", "862012345678901", nxt, "", "", "WL112", ""],
                           ["123456789", "Company", "paid_off", "សៀមរាប 1C-4321", "862012345678902", nxt, "", "", "WL113", ""],
                           ["", "Normal", "rental", "កណ្តាល 3B-5555", "862012345678903", nxt, "", "", "WL114", ""]], columns=ALL_COLS)
        return ExcelManager._xlsx(df)
