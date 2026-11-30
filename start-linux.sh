#!/bin/bash
# Start Home Connection Monitor on Linux (for 24/7 on a Raspberry Pi use deploy/install-pi.sh instead).
cd "$(dirname "$0")"
exec python3 -m netmon "$@"
