"""SQLite storage for sessions and measurements."""
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT, device TEXT, started REAL, ended REAL, meta TEXT
);
CREATE TABLE IF NOT EXISTS ticks (
    session_id INTEGER, ts REAL, status TEXT, has_ip INTEGER,
    gw REAL, modem REAL, isp REAL, i1 REAL, i2 REAL, i3 REAL
);
CREATE INDEX IF NOT EXISTS ix_ticks ON ticks(session_id, ts);
CREATE TABLE IF NOT EXISTS dns (
    session_id INTEGER, ts REAL, server TEXT, role TEXT, name TEXT, ms REAL, result TEXT
);
CREATE INDEX IF NOT EXISTS ix_dns ON dns(session_id, ts);
CREATE TABLE IF NOT EXISTS http (
    session_id INTEGER, ts REAL, url TEXT, ok INTEGER, dns_ms REAL, connect_ms REAL,
    tls_ms REAL, ttfb_ms REAL, total_ms REAL, error TEXT
);
CREATE INDEX IF NOT EXISTS ix_http ON http(session_id, ts);
CREATE TABLE IF NOT EXISTS wifi (
    session_id INTEGER, ts REAL, connected INTEGER, ssid TEXT, bssid TEXT, rssi REAL, noise REAL,
    quality REAL, channel INTEGER, band TEXT, tx_rate REAL, rx_rate REAL, phy TEXT
);
CREATE INDEX IF NOT EXISTS ix_wifi ON wifi(session_id, ts);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, kind TEXT, severity TEXT,
    start REAL, end REAL, cause TEXT, title TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_events ON events(session_id, start);
CREATE TABLE IF NOT EXISTS speedtests (
    session_id INTEGER, ts REAL, down_mbps REAL, up_mbps REAL, idle_ms REAL,
    down_loaded_ms REAL, up_loaded_ms REAL, bloat_ms REAL, grade TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self._pending = 0
        self._last_commit = time.time()
        self.db.execute("BEGIN")

    # ----------------------------------------------------------------- writes
    def _exec(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self._pending += 1
            if self._pending > 200 or time.time() - self._last_commit > 2:
                self.commit()
            return cur

    def commit(self):
        with self.lock:
            try:
                self.db.execute("COMMIT")
            except sqlite3.OperationalError:
                pass
            self.db.execute("BEGIN")
            self._pending = 0
            self._last_commit = time.time()

    def new_session(self, name, device, meta):
        cur = self._exec("INSERT INTO sessions(name, device, started, meta) VALUES (?,?,?,?)",
                         (name, device, time.time(), json.dumps(meta)))
        self.commit()
        return cur.lastrowid

    def update_session_meta(self, sid, meta):
        self._exec("UPDATE sessions SET meta=? WHERE id=?", (json.dumps(meta), sid))

    def end_session(self, sid, ts=None):
        self._exec("UPDATE sessions SET ended=? WHERE id=?", (ts or time.time(), sid))
        self.commit()

    def rename_session(self, sid, name):
        self._exec("UPDATE sessions SET name=? WHERE id=?", (name, sid))
        self.commit()

    def delete_session(self, sid):
        with self.lock:
            for t in ("ticks", "dns", "http", "wifi", "events", "speedtests"):
                self.db.execute(f"DELETE FROM {t} WHERE session_id=?", (sid,))
            self.db.execute("DELETE FROM sessions WHERE id=?", (sid,))
            self.commit()

    def add_tick(self, sid, ts, status, has_ip, v):
        self._exec("INSERT INTO ticks VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (sid, ts, status, int(has_ip), v.get("gw"), v.get("modem"), v.get("isp"),
                    v.get("i1"), v.get("i2"), v.get("i3")))

    def add_dns(self, sid, ts, server, role, name, ms, result):
        self._exec("INSERT INTO dns VALUES (?,?,?,?,?,?,?)", (sid, ts, server, role, name, ms, result))

    def add_http(self, sid, ts, r):
        self._exec("INSERT INTO http VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (sid, ts, r.get("url"), int(r.get("ok", False)), r.get("dns_ms"), r.get("connect_ms"),
                    r.get("tls_ms"), r.get("ttfb_ms"), r.get("total_ms"), r.get("error")))

    def add_wifi(self, sid, ts, w):
        self._exec("INSERT INTO wifi VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sid, ts, int(bool(w.get("connected"))), w.get("ssid"), w.get("bssid"), w.get("rssi"),
                    w.get("noise"), w.get("quality"), w.get("channel"), w.get("band"), w.get("tx_rate"),
                    w.get("rx_rate"), w.get("phy")))

    def add_event(self, sid, kind, severity, start, end, cause, title, detail):
        cur = self._exec("INSERT INTO events(session_id, kind, severity, start, end, cause, title, detail) "
                         "VALUES (?,?,?,?,?,?,?,?)",
                         (sid, kind, severity, start, end, cause, title, json.dumps(detail or {})))
        self.commit()
        return cur.lastrowid

    def update_event(self, eid, end=None, cause=None, title=None, detail=None, severity=None):
        sets, args = [], []
        for col, val in (("end", end), ("cause", cause), ("title", title), ("severity", severity)):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(val)
        if detail is not None:
            sets.append("detail=?")
            args.append(json.dumps(detail))
        if sets:
            self._exec(f"UPDATE events SET {', '.join(sets)} WHERE id=?", (*args, eid))

    def reopen_event(self, eid):
        """Mark a finished event as ongoing again (a slowdown that came back after a short pause)."""
        self._exec("UPDATE events SET end=NULL WHERE id=?", (eid,))

    def add_speedtest(self, sid, ts, r):
        self._exec("INSERT INTO speedtests VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (sid, ts, r.get("down_mbps"), r.get("up_mbps"), r.get("idle_ms"), r.get("down_loaded_ms"),
                    r.get("up_loaded_ms"), r.get("bloat_ms"), r.get("grade"), json.dumps(r)))
        self.commit()

    def get_setting(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        self._exec("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))
        self.commit()

    # ----------------------------------------------------------------- reads
    def query(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def session(self, sid):
        rows = self.query("SELECT * FROM sessions WHERE id=?", (sid,))
        if not rows:
            return None
        s = rows[0]
        s["meta"] = json.loads(s["meta"] or "{}")
        return s

    def sessions(self):
        rows = self.query("SELECT * FROM sessions ORDER BY started DESC")
        for s in rows:
            s["meta"] = json.loads(s["meta"] or "{}")
        return rows

    def close_dangling_sessions(self):
        """Sessions left open by a crash or power cut are closed at their last measurement."""
        for s in self.query("SELECT id, started FROM sessions WHERE ended IS NULL"):
            last = self.query("SELECT MAX(ts) AS t FROM ticks WHERE session_id=?", (s["id"],))[0]["t"]
            self.end_session(s["id"], last or s["started"])
            self.query("UPDATE events SET end=? WHERE session_id=? AND end IS NULL",
                       (last or s["started"], s["id"]))
        self.commit()

    # ----------------------------------------------------------------- export / import
    EXPORT_TABLES = {
        "ticks": ["ts", "status", "has_ip", "gw", "modem", "isp", "i1", "i2", "i3"],
        "dns": ["ts", "server", "role", "name", "ms", "result"],
        "http": ["ts", "url", "ok", "dns_ms", "connect_ms", "tls_ms", "ttfb_ms", "total_ms", "error"],
        "wifi": ["ts", "connected", "ssid", "bssid", "rssi", "noise", "quality", "channel", "band", "tx_rate",
                 "rx_rate", "phy"],
        "events": ["kind", "severity", "start", "end", "cause", "title", "detail"],
        "speedtests": ["ts", "down_mbps", "up_mbps", "idle_ms", "down_loaded_ms", "up_loaded_ms", "bloat_ms",
                       "grade", "detail"],
    }

    def export_session(self, sid):
        """Everything about one session as a JSON-ready dict (compact: columns + rows)."""
        s = self.session(sid)
        if not s:
            return None
        out = {"format": "netmon-session", "version": 1, "exported": time.time(),
               "session": {k: s[k] for k in ("name", "device", "started", "ended", "meta")}, "tables": {}}
        for table, cols in self.EXPORT_TABLES.items():
            order = "start" if table == "events" else "ts"
            with self.lock:
                rows = self.db.execute(f"SELECT {', '.join(cols)} FROM {table} WHERE session_id=? ORDER BY {order}",
                                       (sid,)).fetchall()
            out["tables"][table] = {"columns": cols, "rows": [list(r) for r in rows]}
        return out

    def import_session(self, data, source=None):
        """Add a session exported from another device. Returns the new session id."""
        if not isinstance(data, dict) or data.get("format") != "netmon-session":
            raise ValueError("This is not a Connection Monitor session file.")
        s = data["session"]
        meta = dict(s.get("meta") or {})
        meta["imported"] = {"at": time.time(), "file": source}
        with self.lock:
            cur = self.db.execute("INSERT INTO sessions(name, device, started, ended, meta) VALUES (?,?,?,?,?)",
                                  (s.get("name"), s.get("device"), s.get("started"),
                                   s.get("ended") or s.get("started"), json.dumps(meta)))
            sid = cur.lastrowid
            for table, cols in self.EXPORT_TABLES.items():
                t = (data.get("tables") or {}).get(table)
                if not t:
                    continue
                src_cols = t["columns"]
                use = [c for c in cols if c in src_cols]
                idx = [src_cols.index(c) for c in use]
                sql = f"INSERT INTO {table}(session_id, {', '.join(use)}) VALUES (?{', ?' * len(use)})"
                self.db.executemany(sql, ([sid] + [row[i] for i in idx] for row in t["rows"]))
            self.commit()
        return sid
