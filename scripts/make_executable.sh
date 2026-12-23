#!/usr/bin/env bash
# Build a stand-alone executable with PyInstaller for the current OS (Windows or Linux) and processor (x64 or ARM64).
# PyInstaller cannot cross-compile: run this on Windows for the .exe, on Linux for the Linux build, on ARM64 Linux for that one.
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
    --collect-submodules planetary_imager.hardware.cameras  # the camera drivers are imported by name
)
# the Moon maps (from NASA, public domain): into lunar/data, which goes into the build as it is
"$PY" scripts/make_moon_maps.py || die "could not make the Moon maps"
# the camera makers' SDK libraries for this platform, each with its maker's licence (fetched from the SDK
# repository's releases as pinned in src/planetary_imager/sdk/manifest.json; never committed)
"$PY" scripts/fetch_sdks.py --platform "$OS-$ARCH" || die "could not fetch the camera SDK libraries"
"$PY" scripts/fetch_sdks.py --platform "$OS-$ARCH" --check >/dev/null ||
    die "camera SDK libraries missing for $OS-$ARCH (scripts/fetch_sdks.py --check)"
SDK_SRC="src/planetary_imager/sdk"
ARGS+=(--add-data "$SDK_SRC/manifest.json:planetary_imager/sdk")
# only the makers the manifest lists (a local folder of another, e.g. one on hold, never goes into a build)
for vendor in $("$PY" -c 'import json, sys; print(" ".join(json.load(open(sys.argv[1]))["sdks"]))' \
                "$SDK_SRC/manifest.json"); do
    d="$SDK_SRC/$vendor/$OS-$ARCH"
    [ -d "$d" ] && ARGS+=(--add-data "$d:planetary_imager/sdk/$vendor/$OS-$ARCH")
done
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

if [ "$OS" = windows ]; then
    # Python's own DLLs (OpenSSL above all) first: PyInstaller takes a DLL from the first PATH folder that has one,
    # and other programs put older copies on PATH (HP One Agent's OpenSSL 3.3 broke HTTPS in a build)
    PYDLLS="$("$PY" -c 'import os, sys; print(os.path.join(sys.base_prefix, "DLLs"))')"
    PATH="$(cygpath -u "$PYDLLS" 2>/dev/null || echo "$PYDLLS"):$PATH"
fi
# offscreen: PyInstaller imports pyqtgraph's examples to list its modules, and one opens a Qt application, which
# aborts on a Linux machine without a screen (GitHub's)
QT_QPA_PLATFORM=offscreen "$PY" -m PyInstaller "${ARGS[@]}" packaging/entry.py

# --- locate the result -------------------------------------------------------------
if [ $ONEFILE = 1 ]; then
    EXE="dist/$NAME"; [ "$OS" = windows ] && EXE="dist/$NAME.exe"
    PAYLOAD="$EXE"
else
    EXE="dist/$NAME/$NAME"; [ "$OS" = windows ] && EXE="dist/$NAME/$NAME.exe"
    PAYLOAD="dist/$NAME"
fi
[ -f "$EXE" ] || die "PyInstaller did not produce $EXE"

# --- leave out what the program never uses (about 75 MB) -------------------------------
# OpenCV's video I/O plugin (the SER writer is the program's own), Qt's software OpenGL, and the Qt Quick / QML /
# PDF / virtual keyboard libraries that only the PDF image plugin and the virtual keyboard input plugin pull in.
# The smoke test below starts the trimmed program, so anything still needed shows up there.
if [ $ONEFILE = 0 ]; then
    INT="dist/$NAME/_internal"
    for f in "$INT"/cv2/opencv_videoio_ffmpeg*.dll \
             "$INT"/PySide6/opengl32sw.dll \
             "$INT"/PySide6/plugins/imageformats/qpdf.dll "$INT"/PySide6/plugins/imageformats/libqpdf.so \
             "$INT"/PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll \
             "$INT"/PySide6/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so \
             "$INT"/PySide6/Qt6Pdf.dll "$INT"/PySide6/Qt6VirtualKeyboard.dll "$INT"/PySide6/Qt6Quick.dll \
             "$INT"/PySide6/Qt6Qml.dll "$INT"/PySide6/Qt6QmlMeta.dll "$INT"/PySide6/Qt6QmlModels.dll \
             "$INT"/PySide6/Qt6QmlWorkerScript.dll \
             "$INT"/PySide6/Qt/lib/libQt6Pdf.so.6 "$INT"/PySide6/Qt/lib/libQt6VirtualKeyboard.so.6 \
             "$INT"/PySide6/Qt/lib/libQt6Quick.so.6 "$INT"/PySide6/Qt/lib/libQt6Qml.so.6 \
             "$INT"/PySide6/Qt/lib/libQt6QmlMeta.so.6 "$INT"/PySide6/Qt/lib/libQt6QmlModels.so.6 \
             "$INT"/PySide6/Qt/lib/libQt6QmlWorkerScript.so.6; do
        [ -e "$f" ] && rm -f "$f"
    done
fi

# --- smoke test: the frozen app must start and report its version --------------------
# (with settings and a log of its own, not those of the person who builds)
SMOKE_DIR="$(mktemp -d)"
export PLANETARY_IMAGER_DIR="$SMOKE_DIR"
[ "$OS" = windows ] && PLANETARY_IMAGER_DIR="$(cygpath -w "$SMOKE_DIR")"
SMOKE_LOG="$SMOKE_DIR/config/app.log"   # (a windowed build has no console)
info "Smoke test: $EXE --version"
if [ "$OS" = windows ] && [ $CONSOLE = 0 ]; then
    "$EXE" --version || die "frozen executable failed to start"
else
    out="$("$EXE" --version)" || die "frozen executable failed to start"
    echo "    $out"
    [[ "$out" == *"$VERSION"* ]] || die "unexpected version output: $out"
fi
# ... and open its window, connect the simulated camera and get frames (offscreen, no window shown)
info "Smoke test: $EXE --smoke-test"
QT_QPA_PLATFORM=offscreen "$EXE" --smoke-test || {
    cat "$SMOKE_LOG" 2>/dev/null || true
    die "frozen executable failed the smoke test"
}
unset PLANETARY_IMAGER_DIR
rm -rf "$SMOKE_DIR"
if [ $ONEFILE = 0 ]; then   # recordings and settings in the program's folder would be lost with the next version
    for d in config data images; do
        [ ! -e "dist/$NAME/$d" ] || die "the program wrote into its own folder: dist/$NAME/$d"
    done
fi

# --- archive -----------------------------------------------------------------------
README_TXT="$(mktemp)"
cat > "$README_TXT" <<EOF
Planetary Imager $VERSION ($OS/$ARCH)

Start: $( [ "$OS" = windows ] && echo "$NAME.exe" || echo "./$NAME" )   (add --sim for simulation mode, --hardware for the first camera found)

The camera makers' SDK libraries are included, each under its maker's licence: see THIRD-PARTY-NOTICES.txt.
$( [ "$OS" = windows ] && echo "Install your camera maker's driver (from the maker's website) before connecting the camera." \
                        || echo "To open the camera without root: sudo cp udev/*.rules /etc/udev/rules.d/ and reconnect it." )
$( [ "$OS" = windows ] && echo "Recordings: Planetary Imager in your Videos folder. Settings and log: %LOCALAPPDATA%\\Planetary Imager\\config." \
                        || echo "Recordings: Planetary Imager in your Videos folder. Settings and log: ~/.local/share/planetary-imager/config." )
This folder can be deleted when you have a newer version: nothing of yours is kept in it.
EOF

mkdir -p dist
if [ "$OS" = windows ]; then
    ARCHIVE="dist/$STEM.zip"
else
    ARCHIVE="dist/$STEM.tar.gz"
fi
rm -f "$ARCHIVE"
# python's shutil keeps executable bits in tar and works the same on both OSes
SDK_PLATFORM="$OS-$ARCH" "$PY" - "$PAYLOAD" "$ARCHIVE" "$STEM" "$README_TXT" <<'PYEOF'
import os, sys, tarfile, zipfile
import glob, json
payload, archive, stem, readme = sys.argv[1:]
plat = os.environ["SDK_PLATFORM"]
sdk = "src/planetary_imager/sdk"
manifest = json.load(open(os.path.join(sdk, "manifest.json"), encoding="utf-8"))
# every SDK in the build: maker, version, licence, and the licence text itself
parts = ["Planetary Imager includes the camera makers' SDK libraries listed below, unchanged, each under its "
         "maker's licence.\n"]
for vendor, e in sorted(manifest.get("sdks", {}).items()):
    folder = os.path.join(sdk, vendor, plat)
    if not os.path.isdir(folder):
        continue
    # a platform may pin its own version, licence and source (see sdk_store.for_platform)
    e = {**e, **{k: v for k, v in e.get("platforms", {}).get(plat, {}).items()
                 if k in ("version", "tag", "licence", "licence_source", "source")}}
    parts.append("=" * 78 + f"\n{vendor} SDK {e['version']} - {e['licence']} ({e['source']})\n" + "=" * 78)
    for lic in sorted(glob.glob(os.path.join(folder, "LICENSE*"))):
        parts.append(open(lic, encoding="utf-8", errors="replace").read().strip() + "\n")
notices = os.path.join(os.path.dirname(readme), "THIRD-PARTY-NOTICES.txt")
open(notices, "w", encoding="utf-8").write("\n".join(parts))
rules = sorted(glob.glob(os.path.join(sdk, "*", plat, "*.rules")))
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
    yield notices, os.path.join(stem, "THIRD-PARTY-NOTICES.txt")
    for r in rules:  # Linux: the makers' udev rules, to open the cameras without root
        yield r, os.path.join(stem, "udev", os.path.basename(r))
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
