"""Web dashboard and JSON API (standard library only)."""
import csv
import gzip
import io
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import VERSION, compare, explain, report, windows

STATIC = os.path.join(os.path.dirname(__file__), "static")
TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
         ".json": "application/manifest+json", ".webmanifest": "application/manifest+json"}


def _safe_name(s):
    return re.sub(r"[^A-Za-z0-9_-]+", "-", s or "session").strip("-")[:60] or "session"


def make_handler(mon, store, token=None):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"netmon/{VERSION}"

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        # ------------------------------------------------------------ helpers
        def _authorized(self, qs):
            if not token:
                return True
            if qs.get("token", [None])[0] == token:
                return True
            cookie = self.headers.get("Cookie", "")
            return f"netmon_token={token}" in cookie

        def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, default=str).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json_body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(min(n, 65536)) or b"{}")
            except ValueError:
                return {}

        def _static(self, name):
            path = os.path.normpath(os.path.join(STATIC, name))
            if not path.startswith(STATIC) or not os.path.isfile(path):
                return self._send(404, {"error": "not found"})
            with open(path, "rb") as f:
                data = f.read()
            self._send(200, data, TYPES.get(os.path.splitext(path)[1], "application/octet-stream"))

        # ------------------------------------------------------------ routes
        def do_GET(self):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            p = u.path.rstrip("/") or "/"
            if not self._authorized(qs):
                return self._send(401, "<h1>Access token required</h1><p>Open the link with ?token=…</p>",
                                  "text/html; charset=utf-8")
            extra = {}
            if token and qs.get("token", [None])[0] == token:
                extra["Set-Cookie"] = f"netmon_token={token}; Path=/; Max-Age=31536000; SameSite=Lax"
            if p in ("/", "/index.html"):
                with open(os.path.join(STATIC, "index.html"), "rb") as f:
                    return self._send(200, f.read(), TYPES[".html"], extra)
            if p.startswith("/static/"):
                return self._static(p[len("/static/"):])
            if p == "/manifest.webmanifest":
                return self._static("manifest.webmanifest")
            if p == "/api/live":
                return self._send(200, mon.live(windows.parse_window(qs.get("window", [None])[0])))
            if p == "/api/sessions":
                rows = store.sessions()
                for r in rows:
                    r["running"] = r["id"] == mon.sid
                    t = store.query("SELECT COUNT(*) AS n FROM events WHERE session_id=? AND kind='outage'",
                                    (r["id"],))
                    r["outages"] = t[0]["n"]
                    meta = r.pop("meta", None) or {}
                    net = meta.get("net") or {}
                    r["connection"] = net.get("connection") or explain.connection_label(net)
                    r["imported"] = bool(meta.get("imported"))
                return self._send(200, rows)
            if p == "/api/settings":
                return self._send(200, settings(store))
            if p in ("/api/compare", "/api/compare/export.html"):
                try:
                    a, b = int(qs["a"][0]), int(qs["b"][0])
                except (KeyError, ValueError, IndexError):
                    return self._send(400, {"error": "choose two sessions"})
                cmp = compare.build(store, a, b)
                if not cmp:
                    return self._send(404, {"error": "no such session"})
                if p.endswith("export.html"):
                    return self._send(200, standalone_page(cmp, "renderCompare", "Connection comparison"),
                                      TYPES[".html"], {"Content-Disposition": 'attachment; filename="comparison-'
                                      + _safe_name(cmp["a"]["label"] + "-vs-" + cmp["b"]["label"]) + '.html"'})
                return self._send(200, cmp)
            m = re.fullmatch(r"/api/sessions/(\d+)/(report|export\.html|export\.csv|events\.csv|export\.json)", p)
            if m:
                sid, what = int(m.group(1)), m.group(2)
                if what == "report":
                    rep = report.build(store, sid)
                    return self._send(200, rep) if rep else self._send(404, {"error": "no such session"})
                if what == "export.html":
                    rep = report.build(store, sid)
                    if not rep:
                        return self._send(404, {"error": "no such session"})
                    name = _safe_name(rep["session"]["name"])
                    return self._send(200, standalone_report(rep), TYPES[".html"],
                                      {"Content-Disposition": f'attachment; filename="report-{name}.html"'})
                if what == "export.json":
                    data = store.export_session(sid)
                    if not data:
                        return self._send(404, {"error": "no such session"})
                    return self._send(200, json.dumps(data, separators=(",", ":"), default=str),
                                      "application/json; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="{export_filename(data)}"'})
                if what == "export.csv":
                    return self._send(200, ticks_csv(store, sid), "text/csv; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="session-{sid}-measurements.csv"'})
                if what == "events.csv":
                    return self._send(200, events_csv(store, sid), "text/csv; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="session-{sid}-incidents.csv"'})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if not self._authorized(qs):
                return self._send(401, {"error": "token required"})
            p = u.path.rstrip("/")
            if p == "/api/import":
                n = int(self.headers.get("Content-Length") or 0)
                if not n or n > 500 * 1024 * 1024:
                    return self._send(400, {"error": "empty or too large file"})
                raw = self.rfile.read(n)
                try:
                    if raw[:2] == b"\x1f\x8b":
                        raw = gzip.decompress(raw)
                    sid = store.import_session(json.loads(raw), qs.get("name", [None])[0])
                except (ValueError, KeyError, TypeError, OSError) as e:
                    return self._send(400, {"error": str(e) or "not a valid session file"})
                return self._send(200, {"ok": True, "session_id": sid})
            body = self._json_body()
            if p == "/api/start":
                sid = mon.start(body.get("name"))
                return self._send(200, {"ok": True, "session_id": sid})
            if p == "/api/stop":
                sid = mon.stop()
                return self._send(200, {"ok": True, "session_id": sid})
            if p == "/api/speedtest":
                ok = mon.run_speedtest()
                return self._send(200 if ok else 409, {"ok": ok})
            if p == "/api/settings":
                cur = settings(store)
                for k in DEFAULT_SETTINGS:
                    if k in body:
                        try:
                            cur[k] = float(body[k]) if body[k] not in (None, "") else None
                        except (TypeError, ValueError):
                            pass
                store.set_setting("settings", cur)
                return self._send(200, cur)
            m = re.fullmatch(r"/api/sessions/(\d+)/(delete|rename)", p)
            if m:
                sid = int(m.group(1))
                if m.group(2) == "delete":
                    if sid == mon.sid:
                        return self._send(409, {"error": "stop the session first"})
                    store.delete_session(sid)
                else:
                    store.rename_session(sid, (body.get("name") or "").strip()[:120] or "Session")
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})

    return Handler


DEFAULT_SETTINGS = {"speedtest_every_min": None, "plan_down_mbps": None, "plan_up_mbps": None}


def settings(store):
    s = dict(DEFAULT_SETTINGS)
    s.update(store.get_setting("settings", {}) or {})
    return s


def ticks_csv(store, sid):
    buf = io.StringIO()
    w = csv.writer(buf)
    sess = store.session(sid) or {"meta": {}}
    tg = (sess["meta"] or {}).get("targets") or {}
    names = {k: f"{v.get('label')} ({v.get('host')})" for k, v in tg.items()}
    cols = ["gw", "modem", "isp", "i1", "i2", "i3"]
    w.writerow(["time", "status", "has_ip"] + [f"ping ms: {names.get(c, c)}" for c in cols])
    for r in store.query("SELECT * FROM ticks WHERE session_id=? ORDER BY ts", (sid,)):
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), r["status"], r["has_ip"]]
                   + ["" if r[c] is None else r[c] for c in cols])
    return buf.getvalue()


def events_csv(store, sid):
    rep = report.build(store, sid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["start", "end", "duration_s", "type", "severity", "cause", "title", "what happened", "what to do"])
    for e in (rep or {}).get("incidents", []):
        fmt = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else ""
        w.writerow([fmt(e["start"]), fmt(e["end"]), e["duration"], e["kind"], e["severity"], e["cause"],
                    e["title"], e["what"], e["todo"]])
    return buf.getvalue()


def export_filename(data):
    """e.g. raspberrypi_Ethernet_2026-11-30_1850.netmon.json  or  LAPTOP_Wi-Fi-HomeNet_2026-11-30_1850.netmon.json"""
    s = data["session"]
    conn = (s.get("meta") or {}).get("net", {}).get("connection") or explain.connection_label(
        (s.get("meta") or {}).get("net") or {})
    when = time.strftime("%Y-%m-%d_%H%M", time.localtime(s.get("started") or time.time()))
    return f"{_safe_name(s.get('device'))}_{_safe_name(conn)}_{when}.netmon.json"


def standalone_page(data, renderer, title):
    with open(os.path.join(STATIC, "style.css"), encoding="utf-8") as f:
        css = f.read()
    with open(os.path.join(STATIC, "report.js"), encoding="utf-8") as f:
        js = f.read()
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>{css}</style></head><body class="standalone"><main id="report" class="report"></main>
<script>{js}</script><script>{renderer}(document.getElementById('report'), {payload}, {{standalone:true}});</script>
</body></html>"""


def standalone_report(rep):
    """A single HTML file with the report baked in: opens offline, easy to email to your provider."""
    with open(os.path.join(STATIC, "style.css"), encoding="utf-8") as f:
        css = f.read()
    with open(os.path.join(STATIC, "report.js"), encoding="utf-8") as f:
        js = f.read()
    data = json.dumps(rep, default=str).replace("</", "<\\/")
    title = f"Connection report: {rep['session']['name']}"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>{css}</style></head><body class="standalone"><main id="report" class="report"></main>
<script>{js}</script><script>window.NETMON_REPORT={data};renderReport(document.getElementById('report'), window.NETMON_REPORT, {{standalone:true}});</script>
</body></html>"""


def start_scheduler(mon, store, stop_event):
    """Runs scheduled speed tests while a session is active."""
    def loop():
        last = 0.0
        while not stop_event.wait(30):
            every = settings(store).get("speedtest_every_min")
            if not every or not mon.running or mon.preparing:
                continue
            if time.time() - last >= every * 60 and mon.last_status == "up":
                if mon.run_speedtest():
                    last = time.time()
    t = threading.Thread(target=loop, name="scheduler", daemon=True)
    t.start()
    return t


class _Server(ThreadingHTTPServer):
    """On Windows, the usual "reuse address" option lets a second copy of the program open the same port while
    the first is still running. The browser then keeps talking to the old copy (for example after an update),
    which shows the new page with the old program's data. Claim the port exclusively so a second copy fails
    with a clear message instead."""
    if os.name == "nt":
        allow_reuse_address = False

        def server_bind(self):
            import socket
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()


def serve(mon, store, host="0.0.0.0", port=8765, token=None):
    httpd = _Server((host, port), make_handler(mon, store, token))
    httpd.daemon_threads = True
    return httpd
