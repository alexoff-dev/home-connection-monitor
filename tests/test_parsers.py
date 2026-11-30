"""Parser tests using real-world command output samples (run: python3 -m unittest discover tests)."""
import json
import unittest
from unittest import mock

from netmon import netinfo, probes

NETSH_EN = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6 AX201 160MHz
    GUID                   : 1234abcd-0000-0000-0000-000000000000
    Physical address       : aa:bb:cc:dd:ee:ff
    Interface type         : Primary
    State                  : connected
    SSID                   : HomeNet
    AP BSSID               : 11:22:33:44:55:66
    Band                   : 5 GHz
    Channel                : 44
    Connected Akm-cipher   : [ akm = 00-0f-ac:02, cipher = 00-0f-ac:04 ]
    Network type           : Infrastructure
    Radio type             : 802.11ax
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Connection mode        : Auto Connect
    Receive rate (Mbps)    : 1201
    Transmit rate (Mbps)   : 960
    Signal                 : 88%
    Profile                : HomeNet

    Hosted network status  : Not available
"""

NETSH_OLD = NETSH_EN.replace("AP BSSID", "BSSID").replace("    Band                   : 5 GHz\n", "")

IW_LINK = """Connected to 4c:ed:fb:aa:bb:cc (on wlan0)
	SSID: HomeNet
	freq: 5180
	RX: 123456 bytes (789 packets)
	TX: 23456 bytes (123 packets)
	signal: -61 dBm
	rx bitrate: 390.0 MBit/s VHT-MCS 8 80MHz short GI VHT-NSS 1
	tx bitrate: 433.3 MBit/s VHT-MCS 9 80MHz short GI VHT-NSS 1
	bss flags:	short-slot-time
	dtim period:	1
	beacon int:	100
"""

MAC_SP = json.dumps({"SPAirPortDataType": [{"spairport_airport_interfaces": [
    {"_name": "en0", "spairport_current_network_information": {
        "_name": "HomeNet", "spairport_network_channel": "149 (5GHz, 80MHz)",
        "spairport_network_phymode": "802.11ax", "spairport_network_rate": 1200,
        "spairport_signal_noise": "-54 dBm / -95 dBm"}},
    {"_name": "awdl0"}]}]})


class WifiParsers(unittest.TestCase):
    def test_windows_english(self):
        with mock.patch.object(netinfo, "run", return_value=NETSH_EN):
            w = netinfo._wifi_win()
        self.assertTrue(w["connected"])
        self.assertEqual(w["ssid"], "HomeNet")
        self.assertEqual(w["bssid"], "11:22:33:44:55:66")
        self.assertEqual(w["channel"], 44)
        self.assertEqual(w["band"], "5 GHz")
        self.assertEqual(w["quality"], 88)
        self.assertEqual(w["rssi"], -56)
        self.assertEqual(w["rx_rate"], 1201)
        self.assertEqual(w["phy"], "Wi-Fi 6")

    def test_windows_older_without_band(self):
        with mock.patch.object(netinfo, "run", return_value=NETSH_OLD):
            w = netinfo._wifi_win()
        self.assertEqual(w["bssid"], "11:22:33:44:55:66")
        self.assertEqual(w["band"], "5 GHz")

    def test_windows_disconnected(self):
        out = "    Name : Wi-Fi\n    State : disconnected\n"
        with mock.patch.object(netinfo, "run", return_value=out):
            self.assertFalse(netinfo._wifi_win()["connected"])

    def test_linux_iw(self):
        with mock.patch.object(netinfo, "run", return_value=IW_LINK), \
                mock.patch.object(netinfo.os.path, "isdir", return_value=True):
            w = netinfo._wifi_linux("wlan0")
        self.assertEqual(w["rssi"], -61)
        self.assertEqual(w["channel"], 36)
        self.assertEqual(w["band"], "5 GHz")
        self.assertEqual(w["tx_rate"], 433.3)
        self.assertEqual(w["phy"], "Wi-Fi 5")
        self.assertEqual(w["bssid"], "4c:ed:fb:aa:bb:cc")

    def test_linux_not_connected(self):
        with mock.patch.object(netinfo, "run", return_value="Not connected."), \
                mock.patch.object(netinfo.os.path, "isdir", return_value=True):
            self.assertFalse(netinfo._wifi_linux("wlan0")["connected"])

    def test_mac(self):
        with mock.patch.object(netinfo, "run", return_value=MAC_SP):
            w = netinfo._wifi_mac()
        self.assertEqual((w["rssi"], w["noise"], w["channel"], w["band"]), (-54, -95, 149, "5 GHz"))
        self.assertEqual(w["phy"], "Wi-Fi 6")


class PingParsing(unittest.TestCase):
    def _ping(self, out, rc=0, system="linux"):
        p = probes.Pinger.__new__(probes.Pinger)
        with mock.patch.object(probes, "run_rc", return_value=(rc, out)), \
                mock.patch.object(probes, "IS_WIN", system == "win"), mock.patch.object(probes, "IS_MAC", system == "mac"):
            return p._ping_cmd("1.1.1.1", 1.0)

    def test_linux(self):
        self.assertEqual(self._ping("64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=14.2 ms"), 14.2)

    def test_windows(self):
        self.assertEqual(self._ping("Reply from 1.1.1.1: bytes=32 time=15ms TTL=57", system="win"), 15)
        self.assertEqual(self._ping("Reply from 192.168.1.1: bytes=32 time<1ms TTL=64", system="win"), 0.5)

    def test_windows_unreachable_rc0(self):
        self.assertIsNone(self._ping("Reply from 192.168.1.23: Destination host unreachable.", system="win"))

    def test_loss(self):
        self.assertIsNone(self._ping("1 packets transmitted, 0 received", rc=1))


class Grades(unittest.TestCase):
    def test_bufferbloat(self):
        self.assertEqual(probes.bufferbloat_grade(20, 22, 24)[1], "A+")
        self.assertEqual(probes.bufferbloat_grade(20, 45, 30)[1], "A")
        self.assertEqual(probes.bufferbloat_grade(20, 300, 30)[1], "D")
        self.assertEqual(probes.bufferbloat_grade(None, 300, 30), (None, None))

    def test_channels(self):
        self.assertEqual(netinfo.freq_to_channel_band(2437), (6, "2.4 GHz"))
        self.assertEqual(netinfo.freq_to_channel_band(5975)[1], "6 GHz")


if __name__ == "__main__":
    unittest.main()
