"""Command line entry point:  python3 -m netmon  (then open the printed address in a browser)."""
import argparse
import os
import re
import signal
import socket
import sys
import threading
import time

from . import VERSION, netinfo, report
from .explain import fmt_dur
from .monitor import Monitor, RealBackend
from .server import serve, start_scheduler
from .store import Store
from .util import data_dir


def parse_duration(s):
    if not s:
        return None
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", s.lower())
    if not m:
        raise argparse.ArgumentTypeError("use e.g. 90s, 30m, 2h, 1d")
    return float(m.group(1)) * {"": 60, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def print_report(store, sid):
    rep = report.build(store, sid)
    if not rep:
        print(f"No session {sid}")
        return
    s = rep["session"]
    print(f"\n=== {s['name']}  ({s['started_text']} → {s['ended_text']}, {fmt_dur(s['monitored'])} monitored)")
    print(f"Grade {rep['grade']} ({rep['score']}/100): {rep['headline']}\n")
    for f in rep["findings"]:
        mark = {"bad": "✖", "warn": "!", "info": "i", "good": "✓"}[f["level"]]
        print(f" {mark} {f['title']}\n   {f['text']}")
        if f["todo"]:
            print(f"   → {f['todo']}")
    print("\nKey numbers:")
    for k in rep["kpis"]:
        if k["value"] is not None:
            print(f"   {k['name']:<32} {k['value']} {k['unit']}  ({k['verdict']})")
    inc = [e for e in rep["incidents"] if e["severity"] in ("critical", "warning")]
    if inc:
        print("\nIncidents:")
        for e in inc:
            print(f"   {time.strftime('%d %b %H:%M:%S', time.localtime(e['start']))}  "
                  f"{fmt_dur(e['duration'] or 0):>10}  {e['title']}")
    print()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="netmon", description="Home Connection Monitor")
    ap.add_argument("--port", type=int, default=int(os.environ.get("NETMON_PORT", 8765)))
    ap.add_argument("--host", default=os.environ.get("NETMON_HOST", "0.0.0.0"),
                    help="address to listen on (default: all, so phones on your Wi-Fi can open it; "
                         "use 127.0.0.1 for this computer only)")
    ap.add_argument("--db", help="database file (default: ~/.netmon/netmon.db)")
    ap.add_argument("--token", default=os.environ.get("NETMON_TOKEN"),
                    help="require this access token in the dashboard link (?token=...)")
    ap.add_argument("--start", metavar="NAME", nargs="?", const="", help="start a session right away")
    ap.add_argument("--duration", type=parse_duration, help="with --start: stop automatically after e.g. 30m, 2h")
    ap.add_argument("--demo", nargs="?", const="wifi", choices=["wifi", "ethernet"],
                    help="simulated network with scripted problems, as a Wi-Fi (default) or Ethernet device")
    ap.add_argument("--no-isp-lookup", action="store_true", help="don't look up your provider's name online")
    ap.add_argument("--report", type=int, metavar="ID", help="print the report of a session and exit")
    ap.add_argument("--list", action="store_true", help="list sessions and exit")
    ap.add_argument("--version", action="version", version=f"netmon {VERSION}")
    a = ap.parse_args(argv)

    db = a.db or os.path.join(data_dir(), "netmon-demo.db" if a.demo else "netmon.db")
    store = Store(db)

    if a.list:
        for s in store.sessions():
            end = time.strftime("%d %b %H:%M", time.localtime(s["ended"])) if s["ended"] else "running"
            print(f"{s['id']:>4}  {time.strftime('%d %b %H:%M', time.localtime(s['started']))} → {end:<13} {s['name']}")
        return 0
    if a.report:
        print_report(store, a.report)
        return 0

    if a.demo:
        from .simulate import SimBackend
        backend = SimBackend(a.demo)
    else:
        backend = RealBackend(lookup_isp=not a.no_isp_lookup)
    mon = Monitor(store, backend, device_name=("demo-pi" if a.demo == "ethernet" else "demo-laptop") if a.demo else None)

    try:
        httpd = serve(mon, store, a.host, a.port, a.token)
    except OSError as e:
        print(f"Cannot listen on port {a.port}: {e}.")
        print("The monitor is probably already running in another window (maybe an older version).")
        print("Close that window first (or end python.exe in Task Manager), then start this again.")
        return 1
    stop_event = threading.Event()
    start_scheduler(mon, store, stop_event)

    ip = netinfo.local_ip()
    tok = f"/?token={a.token}" if a.token else ""
    print(f"Home Connection Monitor {VERSION}{'  (DEMO: simulated network)' if a.demo else ''}")
    print(f"  Dashboard on this computer:   http://localhost:{a.port}{tok}")
    if a.host in ("0.0.0.0", "") and ip:
        print(f"  From your phone / other PCs:  http://{ip}:{a.port}{tok}")
        print(f"                           or:  http://{socket.gethostname().split('.')[0]}.local:{a.port}{tok}")
    print(f"  Ping method: {backend.ping_method}.  Data: {db}")
    print("  Press Ctrl+C to quit.\n")

    def finish(*_):
        stop_event.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, finish)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, finish)

    if a.start is not None:
        mon.start(a.start)
        print(f"Session started: {a.start or 'unnamed'}")
        if a.duration:
            def auto_stop():
                if not stop_event.wait(a.duration):
                    sid = mon.stop()
                    print(f"Session finished after {fmt_dur(a.duration)}.")
                    print_report(store, sid)
            threading.Thread(target=auto_stop, daemon=True).start()

    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        was = mon.sid
        mon.shutdown()
        if was:
            print_report(store, was)
        store.commit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
