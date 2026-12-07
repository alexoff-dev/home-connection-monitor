"""Discover the local network: default gateway, interface type, Wi-Fi details, DNS servers.

Everything here is best effort: every function returns partial data rather than raising.
"""
import json
import os
import re
import socket
import struct

from .util import IS_LINUX, IS_MAC, IS_WIN, run

IPV4 = r"(?:\d{1,3}\.){3}\d{1,3}"
MAC = r"(?:[0-9A-Fa-f]{1,2}[:-]){5}[0-9A-Fa-f]{1,2}"


def local_ip():
    """The address this device uses to reach the internet, or None if there is no route."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("1.1.1.1", 53))  # no packet is sent for UDP connect
        ip = s.getsockname()[0]
        return None if ip.startswith("0.") else ip
    except OSError:
        return None
    finally:
        s.close()


# --------------------------------------------------------------------------- gateway

def default_route():
    """Return dict(gateway, iface, iface_type, iface_desc). iface_type: 'wifi' | 'ethernet' | 'unknown'."""
    try:
        if IS_LINUX:
            return _route_linux()
        if IS_MAC:
            return _route_mac()
        if IS_WIN:
            return _route_win()
    except Exception:  # noqa: BLE001 - never let discovery crash the monitor
        pass
    return {"gateway": None, "iface": None, "iface_type": "unknown", "iface_desc": None}


def _route_linux():
    best = None
    with open("/proc/net/route") as f:
        for line in f.readlines()[1:]:
            p = line.split()
            if len(p) < 8 or p[1] != "00000000" or not int(p[3], 16) & 2:
                continue
            metric = int(p[6])
            if best is None or metric < best[2]:
                gw = socket.inet_ntoa(struct.pack("<L", int(p[2], 16)))
                best = (p[0], gw, metric)
    if not best:
        return {"gateway": None, "iface": None, "iface_type": "unknown", "iface_desc": None}
    iface = best[0]
    if os.path.isdir(f"/sys/class/net/{iface}/wireless") or os.path.exists(f"/sys/class/net/{iface}/phy80211"):
        kind = "wifi"
    elif iface.startswith(("eth", "en", "usb")):
        kind = "ethernet"
    else:
        kind = "unknown"
    return {"gateway": best[1], "iface": iface, "iface_type": kind, "iface_desc": iface}


def _mac_hardware_ports():
    ports = {}
    name = None
    for line in run(["networksetup", "-listallhardwareports"]).splitlines():
        if line.startswith("Hardware Port:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Device:") and name:
            ports[line.split(":", 1)[1].strip()] = name
    return ports


_mac_ports_cache = None


def _route_mac():
    global _mac_ports_cache
    out = run(["route", "-n", "get", "default"])
    gw = re.search(r"gateway:\s*(" + IPV4 + ")", out)
    iface = re.search(r"interface:\s*(\S+)", out)
    iface = iface.group(1) if iface else None
    if _mac_ports_cache is None:
        _mac_ports_cache = _mac_hardware_ports()
    port = _mac_ports_cache.get(iface or "", "")
    if "Wi-Fi" in port or "AirPort" in port:
        kind = "wifi"
    elif port:
        kind = "ethernet"
    else:
        kind = "unknown"
    return {"gateway": gw.group(1) if gw else None, "iface": iface, "iface_type": kind, "iface_desc": port or iface}


def _route_win():
    ps = (
        "$r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | "
        "Sort-Object {$_.RouteMetric + $_.InterfaceMetric} | Select-Object -First 1; "
        "if ($r) { $a = Get-NetAdapter -InterfaceIndex $r.InterfaceIndex; "
        "'{0}|{1}|{2}|{3}' -f $r.NextHop,$a.Name,$a.PhysicalMediaType,$a.InterfaceDescription }"
    )
    out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=12).strip()
    if "|" in out:
        gw, name, media, desc = (out.splitlines()[-1].split("|") + ["", "", "", ""])[:4]
        low = (media + " " + desc).lower()
        if "802.11" in low or "wireless" in low or "wi-fi" in low or "wifi" in low:
            kind = "wifi"
        elif "802.3" in low or "ethernet" in low:
            kind = "ethernet"
        else:
            kind = "unknown"
        return {"gateway": gw if re.match(IPV4, gw) and gw != "0.0.0.0" else None,
                "iface": name, "iface_type": kind, "iface_desc": desc}
    # Fallback: route print
    best = None
    for line in run(["route", "print", "-4", "0.0.0.0"]).splitlines():
        p = line.split()
        if len(p) >= 5 and p[0] == "0.0.0.0" and p[1] == "0.0.0.0" and re.match(IPV4, p[2]):
            try:
                metric = int(p[-1])
            except ValueError:
                metric = 9999
            if best is None or metric < best[1]:
                best = (p[2], metric)
    return {"gateway": best[0] if best else None, "iface": None, "iface_type": "unknown", "iface_desc": None}


# --------------------------------------------------------------------------- DNS servers

def dns_servers():
    servers = []
    try:
        if IS_WIN:
            # Only the DNS servers of the adapter that carries internet traffic: inactive VPN or
            # virtual adapters often list DNS servers that are unreachable.
            ps = ("$r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | "
                  "Sort-Object {$_.RouteMetric + $_.InterfaceMetric} | Select-Object -First 1; "
                  "$d = if ($r) { Get-DnsClientServerAddress -InterfaceIndex $r.InterfaceIndex -AddressFamily IPv4 "
                  "-ErrorAction SilentlyContinue } ; "
                  "if (-not ($d.ServerAddresses)) { $d = Get-DnsClientServerAddress -AddressFamily IPv4 } ; "
                  "$d | Where-Object {$_.ServerAddresses} | ForEach-Object {$_.ServerAddresses}")
            servers = re.findall(IPV4, run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=12))
        else:
            if os.path.exists("/etc/resolv.conf"):
                with open("/etc/resolv.conf") as f:
                    servers = re.findall(r"^\s*nameserver\s+(" + IPV4 + ")", f.read(), re.M)
            if IS_MAC and not servers:
                servers = re.findall(r"nameserver\[\d+\]\s*:\s*(" + IPV4 + ")", run(["scutil", "--dns"]))
            if IS_LINUX and servers == ["127.0.0.53"]:
                up = re.findall(IPV4, run(["resolvectl", "dns"]))
                if up:
                    servers = up + servers
    except Exception:  # noqa: BLE001
        pass
    seen, out = set(), []
    for s in servers:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out[:3]


# --------------------------------------------------------------------------- Wi-Fi

def freq_to_channel_band(freq):
    try:
        f = int(float(freq))
    except (TypeError, ValueError):
        return None, None
    if 2412 <= f <= 2484:
        return (14 if f == 2484 else (f - 2407) // 5), "2.4 GHz"
    if 5160 <= f <= 5885:
        return (f - 5000) // 5, "5 GHz"
    if 5925 <= f <= 7125:
        return (f - 5950) // 5, "6 GHz"
    return None, None


def channel_to_band(ch):
    try:
        ch = int(ch)
    except (TypeError, ValueError):
        return None
    if 1 <= ch <= 14:
        return "2.4 GHz"
    if 32 <= ch <= 177:
        return "5 GHz"
    return None


def wifi_info(iface=None):
    """Return a dict describing the current Wi-Fi link, or {'connected': False} / None if not available.

    Keys: connected, ssid, bssid, rssi (dBm), noise (dBm), quality (%), channel, band, freq,
    tx_rate, rx_rate (Mbit/s), phy, iface
    """
    try:
        if IS_LINUX:
            return _wifi_linux(iface)
        if IS_MAC:
            return _wifi_mac()
        if IS_WIN:
            return _wifi_win()
    except Exception:  # noqa: BLE001
        pass
    return None


def _linux_wifi_ifaces():
    try:
        return [i for i in os.listdir("/sys/class/net") if os.path.isdir(f"/sys/class/net/{i}/wireless")]
    except OSError:
        return []


def _wifi_linux(iface):
    ifaces = [iface] if iface and os.path.isdir(f"/sys/class/net/{iface}/wireless") else _linux_wifi_ifaces()
    if not ifaces:
        return None
    iface = ifaces[0]
    info = {"iface": iface, "connected": False}
    out = run(["iw", "dev", iface, "link"])
    if out:
        if "Not connected" in out:
            return info
        m = re.search(r"Connected to (" + MAC + ")", out)
        if m:
            info["connected"] = True
            info["bssid"] = m.group(1).lower()
        for key, pat in (("ssid", r"SSID:\s*(.+)"), ("freq", r"freq:\s*([\d.]+)"),
                         ("rssi", r"signal:\s*(-?\d+)"), ("tx_rate", r"tx bitrate:\s*([\d.]+)"),
                         ("rx_rate", r"rx bitrate:\s*([\d.]+)")):
            mm = re.search(pat, out)
            if mm:
                v = mm.group(1).strip()
                info[key] = v if key == "ssid" else float(v)
        tx = re.search(r"tx bitrate:.*?\b(HE|EHT|VHT|HT)-MCS", out)
        if tx:
            info["phy"] = {"HT": "Wi-Fi 4", "VHT": "Wi-Fi 5", "HE": "Wi-Fi 6", "EHT": "Wi-Fi 7"}[tx.group(1)]
    else:
        # nmcli fallback
        nm = run(["nmcli", "-t", "-f", "ACTIVE,SSID,BSSID,SIGNAL,CHAN,FREQ,RATE", "dev", "wifi"])
        for line in nm.splitlines():
            if line.startswith("yes:"):
                parts = re.split(r"(?<!\\):", line)
                info["connected"] = True
                info["ssid"] = parts[1]
                info["bssid"] = parts[2].replace("\\", "").lower() if len(parts) > 2 else None
                if len(parts) > 3 and parts[3].isdigit():
                    info["quality"] = int(parts[3])
                    info["rssi"] = int(parts[3]) / 2 - 100
                if len(parts) > 4 and parts[4].isdigit():
                    info["channel"] = int(parts[4])
                fm = re.search(r"\d+", parts[5]) if len(parts) > 5 else None
                if fm:
                    info["freq"] = int(fm.group())
                rm = re.search(r"[\d.]+", parts[6]) if len(parts) > 6 else None
                if rm:
                    info["tx_rate"] = float(rm.group())
                break
        if not info["connected"]:
            # /proc/net/wireless gives signal even without iw/nmcli
            try:
                with open("/proc/net/wireless") as f:
                    for line in f.readlines()[2:]:
                        if line.strip().startswith(iface + ":"):
                            p = line.split()
                            info["connected"] = True
                            info["rssi"] = float(p[3].rstrip("."))
            except OSError:
                pass
    if info.get("freq") and not info.get("channel"):
        info["channel"], info["band"] = freq_to_channel_band(info["freq"])
    elif info.get("freq"):
        info["band"] = freq_to_channel_band(info["freq"])[1]
    if info.get("rssi") is not None and info.get("quality") is None:
        info["quality"] = int(max(0, min(100, 2 * (info["rssi"] + 100))))
    return info


def _wifi_mac():
    out = run(["system_profiler", "SPAirPortDataType", "-json"], timeout=20)
    if not out:
        return None
    data = json.loads(out)
    for top in data.get("SPAirPortDataType", []):
        for itf in top.get("spairport_airport_interfaces", []):
            cur = itf.get("spairport_current_network_information")
            if not itf.get("_name", "").startswith("en"):
                continue
            info = {"iface": itf.get("_name"), "connected": bool(cur)}
            if not cur:
                return info
            info["ssid"] = cur.get("_name")
            if info["ssid"] and "redacted" in info["ssid"].lower():
                info["ssid"] = None
            sn = cur.get("spairport_signal_noise", "")
            m = re.findall(r"-?\d+", sn)
            if m:
                info["rssi"] = int(m[0])
                if len(m) > 1:
                    info["noise"] = int(m[1])
            ch = str(cur.get("spairport_network_channel", ""))
            m = re.match(r"(\d+)", ch)
            if m:
                info["channel"] = int(m.group(1))
            if "2GHz" in ch or "2.4" in ch:
                info["band"] = "2.4 GHz"
            elif "6GHz" in ch:
                info["band"] = "6 GHz"
            elif "5GHz" in ch:
                info["band"] = "5 GHz"
            else:
                info["band"] = channel_to_band(info.get("channel"))
            rate = cur.get("spairport_network_rate")
            if rate:
                info["tx_rate"] = float(rate)
            phy = cur.get("spairport_network_phymode", "")
            info["phy"] = {"802.11n": "Wi-Fi 4", "802.11ac": "Wi-Fi 5", "802.11ax": "Wi-Fi 6",
                           "802.11be": "Wi-Fi 7"}.get(phy, phy or None)
            if info.get("rssi") is not None:
                info["quality"] = int(max(0, min(100, 2 * (info["rssi"] + 100))))
            return info
    return None


def _wifi_win():
    out = run(["netsh", "wlan", "show", "interfaces"], timeout=8)
    if not out.strip():
        return None
    info = {"connected": False}
    pairs = []
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            pairs.append((k.strip().lower(), v.strip()))
    keys = dict(pairs)
    # English keys first, then language independent heuristics.
    state = keys.get("state", "")
    info["iface"] = keys.get("name")
    for k, v in pairs:
        if re.fullmatch(r"\d{1,3}\s*%", v):
            info["quality"] = int(v.rstrip("% "))
            info["rssi"] = info["quality"] / 2 - 100
        elif re.fullmatch(MAC, v) and k.replace(" ", "") in ("bssid", "apbssid") or (
                re.fullmatch(MAC, v) and "bssid" in k):
            info["bssid"] = v.lower()
        elif k == "ssid":
            info["ssid"] = v
        elif k in ("channel", "канал"):
            try:
                info["channel"] = int(v)
            except ValueError:
                pass
        elif k.startswith("receive rate") or k.startswith("скорост на приемане"):
            try:
                info["rx_rate"] = float(v.replace(",", "."))
            except ValueError:
                pass
        elif k.startswith("transmit rate") or k.startswith("скорост на предаване"):
            try:
                info["tx_rate"] = float(v.replace(",", "."))
            except ValueError:
                pass
        elif k == "radio type":
            info["phy"] = {"802.11n": "Wi-Fi 4", "802.11ac": "Wi-Fi 5", "802.11ax": "Wi-Fi 6",
                           "802.11be": "Wi-Fi 7"}.get(v, v)
        elif k == "band":
            info["band"] = v.replace("Hz", " Hz").replace("  ", " ").replace("G Hz", "GHz").strip()
        elif "rssi" in k and re.fullmatch(r"-\d{2,3}", v):
            info["rssi_dbm"] = int(v)
    # Newer Windows 11 builds print the real signal in dBm ("Rssi : -58"). Older ones only give a percentage,
    # which Windows itself maps as 100% = -50 dBm or better, so the estimate can never read above -50 dBm.
    if info.get("rssi_dbm") is not None:
        info["rssi"] = float(info.pop("rssi_dbm"))
    elif info.get("rssi") is not None:
        info["rssi_estimated"] = True
    info["connected"] = state.startswith("connected") or ("bssid" in info and "quality" in info)
    if info.get("band"):
        b = info["band"].lower()
        info["band"] = "2.4 GHz" if "2.4" in b else "6 GHz" if b.startswith("6") else "5 GHz" if "5" in b else info["band"]
    else:
        info["band"] = channel_to_band(info.get("channel"))
    return info


def snapshot():
    """One call that gathers everything (slow on some systems: run in a background thread)."""
    r = default_route()
    r["local_ip"] = local_ip()
    r["dns_servers"] = dns_servers()
    r["hostname"] = socket.gethostname()
    return r
