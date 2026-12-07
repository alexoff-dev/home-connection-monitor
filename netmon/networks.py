"""Which network a device is on (home Wi-Fi, a phone hotspot, a cable...) and when it switched.

A laptop that sometimes moves to the phone's hotspot must not mix the two in one set of numbers: the hotspot's
drops are the mobile network's, not your home line's. Each stretch of time on one network is a "segment"."""
import re

# iPhone Personal Hotspot always hands out addresses in 172.20.10.0/28 with the phone at 172.20.10.1.
# Android's classic hotspot uses 192.168.43.1. Names are a second clue.
HOTSPOT_GATEWAY_PREFIXES = ("172.20.10.",)
HOTSPOT_GATEWAYS = ("192.168.43.1",)
PHONE_WORDS = re.compile(r"iphone|ipad|android|galaxy|pixel|redmi|xiaomi|huawei|oneplus|motorola|nokia|oppo|"
                         r"vivo|honor|realme|hotspot|mobile ?wifi|mifi", re.I)


def kind(gateway=None, ssid=None, iface_type=None):
    """'hotspot', 'wifi', 'ethernet' or 'other'."""
    gw = gateway or ""
    if gw.startswith(HOTSPOT_GATEWAY_PREFIXES) or gw in HOTSPOT_GATEWAYS or (ssid and PHONE_WORDS.search(ssid)):
        return "hotspot"
    if iface_type == "ethernet":
        return "ethernet"
    if iface_type == "wifi" or ssid:
        return "wifi"
    return "other"


def label(k, ssid=None):
    if k == "hotspot":
        return f"Phone hotspot ({ssid})" if ssid else "Phone hotspot"
    if k == "ethernet":
        return "Cable (Ethernet)"
    if k == "wifi":
        return f"Wi-Fi {ssid}" if ssid else "Wi-Fi"
    return "Network"


def describe(gateway=None, ssid=None, iface_type=None):
    """{'kind', 'label', 'key'}: key identifies one network (a phone hotspot's access point address changes
    every time it is turned on, so networks are told apart by name and router address, not access point)."""
    k = kind(gateway, ssid, iface_type)
    return {"kind": k, "label": label(k, ssid if k != "ethernet" else None),
            "key": f"{k}|{ssid or ''}|{gateway or '' if k != 'hotspot' else ''}"}


def reconstruct(start, end, events, wifi_rows, net):
    """Rebuild the network segments of a session from what was saved (works for sessions recorded before
    segments existed): gateway changes, interface changes and the Wi-Fi name seen every few seconds."""
    net = net or {}
    changes = []
    for e in events:
        if e.get("kind") != "network_change":
            continue
        v = e.get("values") or {}
        changes.append((e["start"], "event", v))
    for w in wifi_rows or []:
        if w.get("connected") and w.get("ssid"):
            changes.append((w["ts"], "wifi", w["ssid"]))
    changes.sort(key=lambda c: c[0])

    # Starting state: the "from" side of the first change, otherwise what the session saved.
    gateway, iface = net.get("gateway"), net.get("iface_type")
    first_gw = next((v for _, typ, v in changes if typ == "event" and v.get("what") in ("gateway", "network")), None)
    if first_gw:
        gateway = first_gw.get("gateway_from") or first_gw.get("from") if first_gw.get("what") == "gateway" \
            else first_gw.get("gateway_from") or gateway
    first_if = next((v for _, typ, v in changes if typ == "event" and v.get("what") == "interface"), None)
    if first_if:
        iface = first_if.get("from") or iface
    ssid = next((v for _, typ, v in changes if typ == "wifi"), None) if iface != "ethernet" else None

    segs = []

    def push(ts):
        d = describe(gateway, ssid if iface != "ethernet" else None, iface)
        if segs and segs[-1]["key"] == d["key"]:
            return
        if segs:
            segs[-1]["end"] = ts
        segs.append(dict(d, start=ts, end=None, ssid=ssid if iface != "ethernet" else None, gateway=gateway))

    push(start)
    for ts, typ, v in changes:
        if typ == "wifi":
            if iface == "ethernet":
                continue
            ssid = v
        elif v.get("what") == "gateway":
            gateway = v.get("to") or gateway
        elif v.get("what") == "network":
            gateway = v.get("gateway_to") or gateway
            ssid = v.get("ssid_to") if v.get("ssid_to") is not None else ssid
            iface = v.get("iface_to") or iface
        elif v.get("what") == "interface":
            iface = v.get("to") or iface
            if iface == "ethernet":
                ssid = None
        push(max(ts, start))
    if segs:
        segs[-1]["end"] = end
    return _tidy(segs)


def _tidy(segs, min_len=30):
    """Drop the few-second slivers seen mid-switch (the new Wi-Fi name arrives a moment before the new router
    address), then join neighbours that are the same network."""
    keep = []
    for i, s in enumerate(segs):
        short = s["end"] - s["start"] < min_len
        if short and keep and i < len(segs) - 1:
            keep[-1]["end"] = s["end"]
            continue
        if keep and keep[-1]["key"] == s["key"]:
            keep[-1]["end"] = s["end"]
            continue
        keep.append(dict(s))
    return keep


def at(segments, ts):
    """The segment a moment belongs to (the last one that started at or before it)."""
    found = segments[0] if segments else None
    for s in segments:
        if s["start"] <= ts:
            found = s
        else:
            break
    return found


def tag_events(events, segments):
    """Mark each event with the network it happened on, if it has no mark yet."""
    if not segments:
        return
    for e in events:
        if e.get("net_kind") is None:
            s = at(segments, e.get("start") or 0)
            if s:
                e["net_kind"], e["network"] = s["kind"], s["label"]


def fmt_list(names):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

