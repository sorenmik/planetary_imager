#!/usr/bin/env bash
# Start Planetary Imager in simulation or hardware mode.
#
#   scripts/run.sh              ask which mode
#   scripts/run.sh sim          simulated camera + mount (no hardware needed)
#   scripts/run.sh hardware     first real camera + your mount
#   scripts/run.sh sim -v       extra arguments are passed to the program
set -euo pipefail
source "$(dirname "$0")/common.sh"

usage() {
    echo "usage: $0 [sim|hardware] [program options...]"
    exit "${1:-0}"
}

MODE=""
if [ $# -gt 0 ]; then
    case "$1" in
        sim|simulation|--sim|-s)    MODE=sim; shift ;;
        hw|hardware|--hardware|-H)  MODE=hardware; shift ;;
        -h|--help)                  usage 0 ;;
        -*)                         ;;  # program option, ask for the mode
        *)                          usage 1 ;;
    esac
fi

if [ -z "$MODE" ]; then
    echo
    echo "  Planetary Imager"
    echo "  ----------------"
    echo "  1) Simulation  - simulated camera, mount and sky (no hardware needed)"
    echo "  2) Hardware    - your camera and mount"
    echo
    while true; do
        read -r -p "  Select mode [1/2] (default 1): " choice
        case "${choice:-1}" in
            1|s|sim|simulation) MODE=sim; break ;;
            2|h|hw|hardware)    MODE=hardware; break ;;
            *) echo "  Please answer 1 or 2." ;;
        esac
    done
fi

ensure_venv "gui"
PY="$(venv_python)"

if [ "$MODE" = hardware ]; then
    # the camera libraries that come with the app (ZWO): fetched once, then only when updated
    "$PY" scripts/fetch_sdks.py ||
        warn "could not fetch the camera libraries (scripts/fetch_sdks.py) - ZWO cameras may not be found."
    if [ "$(detect_os)" = linux ] && ! id -nG 2>/dev/null | grep -qw dialout; then
        warn "user is not in the 'dialout' group - a mount over USB serial may be refused (sudo usermod -aG dialout \$USER)."
    fi
fi

info "Starting Planetary Imager $(app_version) in $MODE mode"
exec "$PY" -m planetary_imager "--$MODE" "$@"
