#!/usr/bin/env bash
# Installs Home Connection Monitor as a service on Raspberry Pi OS / Debian / Ubuntu.
# Usage:  bash deploy/install-pi.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${SUDO_USER:-$USER}"

echo "Installing helper tools (iw for Wi-Fi details, ping)..."
sudo apt-get update -qq && sudo apt-get install -y -qq python3 iw iputils-ping >/dev/null || true

# Let ordinary users send ping packets without root (needed for the fast built-in pinger).
if [ -f /proc/sys/net/ipv4/ping_group_range ]; then
  echo 'net.ipv4.ping_group_range = 0 2147483647' | sudo tee /etc/sysctl.d/99-netmon-ping.conf >/dev/null
  sudo sysctl -q -p /etc/sysctl.d/99-netmon-ping.conf || true
fi

sed -e "s#__USER__#${USER_NAME}#" -e "s#__DIR__#${DIR}#" "$DIR/deploy/netmon.service" | sudo tee /etc/systemd/system/netmon.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now netmon.service

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo "Done. The monitor is running and will start again after every reboot."
echo "Open the dashboard from your phone or computer:"
echo "   http://${IP:-<pi-address>}:8765"
echo "   http://$(hostname).local:8765"
echo
echo "Useful commands:  sudo systemctl status netmon   |   journalctl -u netmon -f   |   sudo systemctl stop netmon"
