#!/bin/bash
# Double-click in Finder to start Home Connection Monitor on macOS.
cd "$(dirname "$0")"
( sleep 2; open http://localhost:8765 ) &
# caffeinate keeps the Mac awake while the monitor runs, so sessions are not interrupted by sleep.
exec caffeinate -i python3 -m netmon
