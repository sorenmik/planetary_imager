#!/usr/bin/env bash
# Build a stand-alone executable with PyInstaller for the current OS (Windows or Linux).
# PyInstaller cannot cross-compile: run this on Windows for the .exe, on Linux for the Linux build.
#
#   scripts/make_executable.sh                 one-folder build + archive in dist/
#   scripts/make_executable.sh --onefile       single-file executable (slower start-up)
#   scripts/make_executable.sh --console       keep a console window on Windows (shows log output)
#
# Output: dist/planetary-imager-<version>-<os>-<arch>.zip (Windows) or .tar.gz (Linux).
# The last line printed is the path of the archive (used by make_release.sh).
set -euo pipefail
source "$(dirname "$0")/common.sh"

ONEFILE=0
CONSOLE=0
for a in "$@"; do
    case "$a" in
        --onefile) ONEFILE=1 ;;
        --console) CONSOLE=1 ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) die "unknown option: $a" ;;
    esac
done

OS="$(detect_os)"
ARCH="$(detect_arch)"
[ "$OS" = windows ] || [ "$OS" = linux ] || warn "untested platform: $OS"

ensure_venv "gui,build"
PY="$(venv_python)"
VERSION="$(app_version)"
NAME="planetary-imager"
STEM="$NAME-$VERSION-$OS-$ARCH"
cd "$REPO_ROOT"

info "Building $NAME $VERSION for $OS/$ARCH"
rm -rf build "dist/$NAME" "dist/$NAME.exe"

ARGS=(
    --noconfirm --clean
    --name "$NAME"
    --paths src
    --collect-submodules pyqtgraph          # pyqtgraph imports parts of itself lazily
    --collect-data pyqtgraph
    --add-data "src/planetary_imager/gui/icons:planetary_imager/gui/icons"  # theme arrows
    --add-data "src/planetary_imager/lunar/data:planetary_imager/lunar/data"  # IAU lunar feature names
    --add-data "src/planetary_imager/bodies/data:planetary_imager/bodies/data"  # fitted orbits of moons
    --exclude-module tkinter
    --exclude-module matplotlib
    --exclude-module PySide6.QtWebEngineCore  # not used; keeps the bundle smaller
    --exclude-module PySide6.Qt3DCore
)
# bundled ZWO SDK library for this platform, plus its licence (and udev rules on Linux)
SDK_SRC="src/planetary_imager/hardware/zwo/sdk"
SDK_DST="planetary_imager/hardware/zwo/sdk"
case "$OS-$ARCH" in
    windows-x64) SDK_SUB=windows-x64 ;;
    linux-x64)   SDK_SUB=linux-x64 ;;
    linux-arm64) SDK_SUB=linux-arm64 ;;
    linux-armv7) SDK_SUB=linux-armv7 ;;
    *)           SDK_SUB="" ;;
esac
if [ -n "$SDK_SUB" ] && [ -d "$SDK_SRC/$SDK_SUB" ]; then
    ARGS+=(--add-binary "$SDK_SRC/$SDK_SUB:$SDK_DST/$SDK_SUB"
           --add-data "$SDK_SRC/LICENSE-ZWO.txt:$SDK_DST"
           --add-data "$SDK_SRC/asi.rules:$SDK_DST")
else
    warn "no bundled ZWO SDK library for $OS/$ARCH - the build will need ZWO_ASI_LIB"
fi
if [ "$OS" = windows ]; then  # ASCOM mount drivers are reached through COM (pywin32)
    ARGS+=(--hidden-import win32com.client --hidden-import pythoncom --hidden-import pywintypes)
fi
if [ "$OS" = windows ]; then  # the version in the .exe's Properties → Details (and in crash reports)
    mkdir -p build
    "$PY" - "$VERSION" build/version_info.txt <<'PYEOF'
import re, sys
version, path = sys.argv[1:]
nums = tuple(int(n) for n in re.match(r"(\d+)\.(\d+)\.(\d+)", version).groups()) + (0,)
strings = {"CompanyName": "", "FileDescription": "Planetary Imager", "FileVersion": version,
           "InternalName": "planetary-imager", "LegalCopyright": "MIT licence",
           "OriginalFilename": "planetary-imager.exe", "ProductName": "Planetary Imager", "ProductVersion": version}
table = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in strings.items())
open(path, "w", encoding="utf-8").write(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [{table}])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
""")
PYEOF
    ARGS+=(--version-file build/version_info.txt)
fi
[ $ONEFILE = 1 ] && ARGS+=(--onefile) || ARGS+=(--onedir)
if [ "$OS" = windows ] && [ $CONSOLE = 0 ]; then
    ARGS+=(--windowed)
fi

"$PY" -m PyInstaller "${ARGS[@]}" packaging/entry.py

# --- locate the result -------------------------------------------------------------
if [ $ONEFILE = 1 ]; then
    EXE="dist/$NAME"; [ "$OS" = windows ] && EXE="dist/$NAME.exe"
    PAYLOAD="$EXE"
else
    EXE="dist/$NAME/$NAME"; [ "$OS" = windows ] && EXE="dist/$NAME/$NAME.exe"
    PAYLOAD="dist/$NAME"
fi
[ -f "$EXE" ] || die "PyInstaller did not produce $EXE"

# --- smoke test: the frozen app must start and report its version --------------------
info "Smoke test: $EXE --version"
if [ "$OS" = windows ] && [ $CONSOLE = 0 ]; then
    # windowed build has no console; output goes to config/app.log next to the .exe
    "$EXE" --version || die "frozen executable failed to start"
else
    out="$("$EXE" --version)" || die "frozen executable failed to start"
    echo "    $out"
    [[ "$out" == *"$VERSION"* ]] || die "unexpected version output: $out"
fi

# --- archive -----------------------------------------------------------------------
README_TXT="$(mktemp)"
cat > "$README_TXT" <<EOF
Planetary Imager $VERSION ($OS/$ARCH)

Start: $( [ "$OS" = windows ] && echo "$NAME.exe" || echo "./$NAME" )   (add --sim for simulation mode, --hardware for ZWO + OnStep)

The ZWO ASI SDK library is included (MIT licence: LICENSE-ZWO.txt).
$( [ "$OS" = windows ] && echo "Install the ZWO camera driver from zwoastro.com before connecting the camera." \
                        || echo "To open the camera without root: sudo install asi.rules /etc/udev/rules.d/ and reconnect it." )
Settings: config/settings.json next to the program. Captures: images/<target>/<date>/.
EOF

mkdir -p dist
if [ "$OS" = windows ]; then
    ARCHIVE="dist/$STEM.zip"
else
    ARCHIVE="dist/$STEM.tar.gz"
fi
rm -f "$ARCHIVE"
# python's shutil keeps executable bits in tar and works the same on both OSes
"$PY" - "$PAYLOAD" "$ARCHIVE" "$STEM" "$README_TXT" <<'PYEOF'
import os, sys, tarfile, zipfile
payload, archive, stem, readme = sys.argv[1:]
def items():
    if os.path.isdir(payload):
        for root, _, files in os.walk(payload):
            for f in files:
                p = os.path.join(root, f)
                yield p, os.path.join(stem, os.path.relpath(p, payload))
    else:
        yield payload, os.path.join(stem, os.path.basename(payload))
    yield readme, os.path.join(stem, "README.txt")
    yield "LICENSE", os.path.join(stem, "LICENSE.txt")
    sdk = "src/planetary_imager/hardware/zwo/sdk"
    yield os.path.join(sdk, "LICENSE-ZWO.txt"), os.path.join(stem, "LICENSE-ZWO.txt")
    if os.name != "nt":
        yield os.path.join(sdk, "asi.rules"), os.path.join(stem, "asi.rules")
if archive.endswith(".zip"):
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for src, arc in items():
            z.write(src, arc)
else:
    with tarfile.open(archive, "w:gz") as t:
        for src, arc in items():
            t.add(src, arc)
PYEOF
rm -f "$README_TXT"

SIZE="$(du -h "$ARCHIVE" | cut -f1)"
info "Done: $ARCHIVE ($SIZE)"
echo "$ARCHIVE"
