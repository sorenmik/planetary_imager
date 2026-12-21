# Shared helpers for scripts/run.sh, make_executable.sh and make_release.sh (sourced, not executed).
# Works in bash on Linux and in Git Bash / MSYS2 on Windows.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO_ROOT/.venv"

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

# windows | linux | macos
detect_os() {
    case "$(uname -s)" in
        MINGW*|MSYS*|CYGWIN*) echo windows ;;
        Linux*)               echo linux ;;
        Darwin*)              echo macos ;;
        *)                    echo unknown ;;
    esac
}

detect_arch() {
    case "$(uname -m)" in
        x86_64|amd64) echo x64 ;;
        aarch64|arm64) echo arm64 ;;
        armv7l) echo armv7 ;;
        *) uname -m ;;
    esac
}

venv_python() {
    if [ "$(detect_os)" = windows ]; then echo "$VENV/Scripts/python.exe"; else echo "$VENV/bin/python"; fi
}

# A system python >= 3.11 (the Windows Store "python3" stub is skipped because it fails --version checks).
find_python() {
    local c
    for c in python3.13 python3.12 python3.11 python3 python py; do
        if command -v "$c" >/dev/null 2>&1 &&
           "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
            echo "$c"; return 0
        fi
    done
    return 1
}

# ensure_venv "<extras>"  e.g. ensure_venv "gui"  or  ensure_venv "gui,build"
ensure_venv() {
    local extras="$1" py
    py="$(venv_python)"
    if [ ! -x "$py" ]; then
        info "Creating virtual environment in .venv"
        if command -v uv >/dev/null 2>&1; then
            uv venv "$VENV" >/dev/null || die "uv venv failed"
        else
            local sys_py
            sys_py="$(find_python)" || die "Python >= 3.11 not found. Install it (or uv) first."
            "$sys_py" -m venv "$VENV" || die "python -m venv failed"
        fi
    fi
    # install / update when the package or any requested extra is missing
    local check="import planetary_imager"
    case ",$extras," in *,gui,*)   check="$check, PySide6, pyqtgraph" ;; esac
    case ",$extras," in *,build,*) check="$check, PyInstaller" ;; esac
    check="$check; import sys; sys.platform != 'win32' or __import__('win32com.client')"  # ASCOM (pywin32)
    if ! "$py" -c "$check" >/dev/null 2>&1; then
        info "Installing planetary-imager[$extras] into .venv"
        if command -v uv >/dev/null 2>&1; then
            (cd "$REPO_ROOT" && uv pip install --python "$py" -q -e ".[$extras]") || die "install failed"
        else
            "$py" -m pip install -q --upgrade pip >/dev/null
            (cd "$REPO_ROOT" && "$py" -m pip install -q -e ".[$extras]") || die "install failed"
        fi
    fi
}

app_version() {
    sed -n 's/^__version__ = "\(.*\)"/\1/p' "$REPO_ROOT/src/planetary_imager/__init__.py"
}
