#!/usr/bin/env bash
# Build a self-contained AppImage for media-overlay-switchboard.
#
# Prerequisites:
#   - Python >= 3.10 with venv
#   - pip (within the venv)
#   - wget or curl and APPIMAGETOOL_SHA256 (only if appimagetool is absent)
#
# Usage:
#   ./build_appimage.sh [--arch x86_64] [--deps-only]
#
set -euo pipefail

ARCH="$(uname -m)"
DEPS_ONLY=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --arch)
            if [[ $# -lt 2 ]]; then
                echo "ERROR: --arch requires a value" >&2
                exit 2
            fi
            ARCH="$2"
            shift 2
            ;;
        --deps-only)
            DEPS_ONLY=1
            shift
            ;;
        --help|-h)
            sed -n '2,10p' "$0" | sed 's/^# \?//'
            exit 0
            ;;
        *)
            echo "ERROR: unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PROJECT="media-overlay-switchboard"
APP_ID="org.codeberg.marvin1099.MediaOverlaySwitchboard"
BUILD_DIR="${MOS_BUILD_DIR:-$SCRIPT_DIR/build/appimage}"
APP_DIR="$BUILD_DIR/AppDir"
VENV_DIR="$BUILD_DIR/venv"
PYINST_DIR="$BUILD_DIR/pyinstaller"
DIST_DIR="${MOS_DIST_DIR:-$SCRIPT_DIR/dist}"

if [[ -z "$BUILD_DIR" || "$BUILD_DIR" == "/" || "$BUILD_DIR" == "$SCRIPT_DIR" ]]; then
    echo "ERROR: unsafe build directory: $BUILD_DIR" >&2
    exit 2
fi
if [[ "$ARCH" != "$(uname -m)" ]]; then
    echo "ERROR: AppImage builds are native-only (host: $(uname -m), requested: $ARCH)" >&2
    exit 2
fi

echo "==> Build: $PROJECT  arch=$ARCH"
echo "    Build dir: $BUILD_DIR"
echo "    Dist  dir: $DIST_DIR"

mkdir -p "$BUILD_DIR" "$DIST_DIR"

# ------------------------------------------------------------------
# 1. Create / reuse a venv and install the package + build deps
# ------------------------------------------------------------------
if [ ! -d "$VENV_DIR" ]; then
    echo "==> Creating venv …"
    python3 -m venv "$VENV_DIR"
fi

echo "==> Installing package & dependencies …"
"$VENV_DIR/bin/pip" install --upgrade pip
"$VENV_DIR/bin/pip" install \
    pyinstaller \
    "${SCRIPT_DIR}[gui]"

if [[ "$DEPS_ONLY" == "1" ]]; then
    echo "==> Dependencies installed; --deps-only requested."
    exit 0
fi

# ------------------------------------------------------------------
# 2. Run PyInstaller
# ------------------------------------------------------------------
echo "==> Running PyInstaller …"
rm -rf "$PYINST_DIR"

"$VENV_DIR/bin/pyinstaller" \
    --distpath "$PYINST_DIR" \
    --workpath "$BUILD_DIR/pyibuild" \
    --specpath "$BUILD_DIR" \
    --onedir \
    --name mo-switchboard \
    --add-data "$SCRIPT_DIR/media_overlay_switchboard/resources:media_overlay_switchboard/resources" \
    --collect-all PIL \
    --hidden-import media_overlay_switchboard.cli \
    --hidden-import media_overlay_switchboard.gui_launcher \
    --hidden-import media_overlay_switchboard.gui \
    --hidden-import media_overlay_switchboard.server \
    --hidden-import media_overlay_switchboard.client \
    --hidden-import media_overlay_switchboard.config \
    --hidden-import media_overlay_switchboard.socket_utils \
    --hidden-import media_overlay_switchboard.defaults \
    "$SCRIPT_DIR/media_overlay_switchboard/__main__.py" 2>&1

# ------------------------------------------------------------------
# 3. Assemble AppDir
# ------------------------------------------------------------------
echo "==> Assembling AppDir …"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/usr/lib"
mkdir -p "$APP_DIR/usr/share/applications"
mkdir -p "$APP_DIR/usr/share/icons/hicolor/scalable/apps"
mkdir -p "$APP_DIR/usr/share/metainfo"
mkdir -p "$APP_DIR/usr/share/doc/$PROJECT"

# PyInstaller bundle
cp -a "$PYINST_DIR/mo-switchboard" "$APP_DIR/usr/lib/mo-switchboard"

# Desktop file
cp "$SCRIPT_DIR/media-overlay-switchboard.desktop" \
   "$APP_DIR/usr/share/applications/$APP_ID.desktop"
cp "$SCRIPT_DIR/media-overlay-switchboard.desktop" \
   "$APP_DIR/$APP_ID.desktop"
cp "$SCRIPT_DIR/org.codeberg.marvin1099.MediaOverlaySwitchboard.appdata.xml" \
   "$APP_DIR/usr/share/metainfo/$APP_ID.appdata.xml"

# Icon (PNG for best compatibility with appimagetool)
cp "$SCRIPT_DIR/media_overlay_switchboard/resources/Lavers.svg" \
   "$APP_DIR/media-overlay-switchboard.svg"
cp "$SCRIPT_DIR/media_overlay_switchboard/resources/Lavers.svg" \
   "$APP_DIR/usr/share/icons/hicolor/scalable/apps/media-overlay-switchboard.svg"

# AppRun
cp "$SCRIPT_DIR/AppRun" "$APP_DIR/AppRun"
chmod +x "$APP_DIR/AppRun"

# Also create aliases for both installed entry points.
mkdir -p "$APP_DIR/usr/bin"
ln -sf ../../AppRun "$APP_DIR/usr/bin/mo-switchboard-cli"
ln -sf ../../AppRun "$APP_DIR/usr/bin/mo-switchboard-gui"

# AppImage desktop launchers execute AppRun, which starts the GUI by default.
sed -i 's|^Exec=.*|Exec=AppRun|' \
    "$APP_DIR/$APP_ID.desktop" \
    "$APP_DIR/usr/share/applications/$APP_ID.desktop"
cp "$SCRIPT_DIR/LICENSE" "$APP_DIR/usr/share/doc/$PROJECT/LICENSE"
cp "$SCRIPT_DIR/THIRD_PARTY_NOTICES.md" \
   "$APP_DIR/usr/share/doc/$PROJECT/THIRD_PARTY_NOTICES.md"
cp "$SCRIPT_DIR/README.md" "$APP_DIR/usr/share/doc/$PROJECT/README.md"

# ------------------------------------------------------------------
# 4. Find or download appimagetool
# ------------------------------------------------------------------
APPIMAGETOOL="${APPIMAGETOOL_PATH:-}"
if [[ -z "$APPIMAGETOOL" ]]; then
    APPIMAGETOOL="$(command -v appimagetool 2>/dev/null || true)"
fi
if [[ -z "$APPIMAGETOOL" ]]; then
    if [[ -z "${APPIMAGETOOL_SHA256:-}" ]]; then
        echo "ERROR: install appimagetool, set APPIMAGETOOL_PATH, or provide APPIMAGETOOL_SHA256 for a verified download." >&2
        exit 1
    fi
    APPIMAGETOOL="$BUILD_DIR/appimagetool"
    DOWNLOAD="$APPIMAGETOOL.download"
    URL="${APPIMAGETOOL_URL:-https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-$ARCH.AppImage}"
    echo "==> Downloading appimagetool …"
    if command -v wget &>/dev/null; then
        wget -qO "$DOWNLOAD" "$URL"
    elif command -v curl &>/dev/null; then
        curl -fsSLo "$DOWNLOAD" "$URL"
    else
        echo "ERROR: need wget or curl to download appimagetool" >&2
        exit 1
    fi
    ACTUAL_SHA256="$(sha256sum "$DOWNLOAD" | cut -d ' ' -f 1)"
    if [[ "$ACTUAL_SHA256" != "${APPIMAGETOOL_SHA256,,}" ]]; then
        rm -f "$DOWNLOAD"
        echo "ERROR: appimagetool SHA-256 mismatch (got $ACTUAL_SHA256)" >&2
        exit 1
    fi
    mv "$DOWNLOAD" "$APPIMAGETOOL"
    chmod +x "$APPIMAGETOOL"
fi
if [[ ! -x "$APPIMAGETOOL" ]]; then
    echo "ERROR: appimagetool is not executable: $APPIMAGETOOL" >&2
    exit 1
fi

# ------------------------------------------------------------------
# 5. Build the AppImage
# ------------------------------------------------------------------
echo "==> Building AppImage …"
APPIMAGETOOL_APPIMAGE="$APPIMAGETOOL"
# If appimagetool is an AppImage and we're root, extract it first
if [[ "$(id -u)" == "0" ]] && [[ "$APPIMAGETOOL" == *.AppImage ]]; then
    APPIMAGE_EXTRACT=1 "$APPIMAGETOOL" --version 2>/dev/null || true
    EXTRACTED="$BUILD_DIR/appimagetool-extracted"
    if [ ! -d "$EXTRACTED" ]; then
        (cd "$BUILD_DIR" && "$APPIMAGETOOL" --appimage-extract 2>/dev/null) || true
        mv "$BUILD_DIR/squashfs-root" "$EXTRACTED" 2>/dev/null || true
    fi
    if [ -f "$EXTRACTED/AppRun" ]; then
        APPIMAGETOOL_APPIMAGE="$EXTRACTED/AppRun"
    fi
fi

VERSION="$("$VENV_DIR/bin/python" -c \
    "from importlib.metadata import version; print(version('$PROJECT'))")"
export VERSION ARCH
"$APPIMAGETOOL_APPIMAGE" \
    "$APP_DIR" \
    "$DIST_DIR/$PROJECT-$VERSION-$ARCH.AppImage"

echo ""
echo "==> SUCCESS: $DIST_DIR/$PROJECT-$VERSION-$ARCH.AppImage"
