#!/usr/bin/env bash
# Start Planetary Imager in simulation or hardware mode.
#
#   scripts/run.sh              ask which mode
#   scripts/run.sh sim          simulated camera + mount (no hardware needed)
#   scripts/run.sh hardware     first ZWO camera + OnStep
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
    echo "  1) Simulation  - simulated ZWO camera, OnStep mount and sky (no hardware needed)"
    echo "  2) Hardware    - real ZWO camera, OnStep mount"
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
    # helpful hints only - the program itself reports what it cannot find
    if [ -z "${ZWO_ASI_LIB:-}" ]; then
        case "$(detect_os)" in
            windows) command -v ASICamera2.dll >/dev/null 2>&1 ||
                     warn "ASICamera2.dll not on PATH and ZWO_ASI_LIB not set - the ZWO camera will not be found." ;;
            linux)   ldconfig -p 2>/dev/null | grep -q libASICamera2 ||
                     warn "libASICamera2.so not found by ldconfig and ZWO_ASI_LIB not set - see README." ;;
        esac
    fi
    if [ "$(detect_os)" = linux ] && ! id -nG 2>/dev/null | grep -qw dialout; then
        warn "user is not in the 'dialout' group - OnStep over USB serial may be refused (sudo usermod -aG dialout \$USER)."
    fi
fi

info "Starting Planetary Imager $(app_version) in $MODE mode"
exec "$PY" -m planetary_imager "--$MODE" "$@"
