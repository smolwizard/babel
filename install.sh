#!/bin/bash
# Babel installer.   Unzip, then in Terminal:   cd ~/Downloads/Babel && bash install.sh
#
# Run it again any time to update (history, settings and the speech engine are kept).
#   bash install.sh --repair      also downloads the speech engine again
#   bash install.sh --code-only   used by the updater: only copies the app's code when
#                                 nothing else changed, otherwise exits with code 3
#                                 ("run the full installer") without touching anything.
#   bash install.sh --status      changes nothing; says whether a full install would
#                                 rebuild the app (resets permissions) or the speech engine.
#
# Installed from a git checkout, Babel remembers it (~/.babel/app/source-dir) and
# can update itself from it: Babel > Settings > Updates, or app/update.sh. Installed
# from a release zip (tools/release.sh), it updates from that zip's download site.
#
# Note: written for macOS's built-in bash 3.2. Variables are always written as
# ${NAME} so a character right after them can't be read as part of the name.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="${HERE}/app"
LABEL="com.local.babel"
BUNDLE_ID="com.local.babel"
BABEL_HOME="${HOME}/.babel"
BUILD_STAMP="${BABEL_HOME}/app/.bundle-inputs"
SETUP_STAMP="${BABEL_HOME}/app/.setup-inputs"
MODE="full"
case "${1:-}" in
  --code-only) MODE="code" ;;
  --status) MODE="status" ;;
  --repair) MODE="repair" ;;
  "") ;;
  *) echo "Unknown option: ${1}   (use --repair, --status, or nothing)"; exit 2 ;;
esac

bold() { printf "\033[1m%s\033[0m\n" "$1"; }
fail() { printf "\n\033[31m✗ %s\033[0m\n" "$1"; exit 1; }

echo
bold "Babel installer"

# ---------------------------------------------------------------- checks
[[ "$(uname -m)" == "arm64" ]] || fail "Babel needs a Mac with Apple silicon (M1 or newer)."
macos_major="$(sw_vers -productVersion | cut -d. -f1)"
[[ "${macos_major}" -ge 13 ]] || fail "Babel needs macOS 13 (Ventura) or newer."
for f in babel.py setup.sh update.sh launcher.m AppIcon.icns; do
  [[ -f "${SRC}/${f}" ]] || fail "The download is incomplete (app/${f} is missing). Unzip the whole Babel folder again."
done

# Where to install: /Applications, or your own Applications folder if that's not allowed.
DEST_DIR="/Applications"
[[ -w "${DEST_DIR}" ]] || { DEST_DIR="${HOME}/Applications"; mkdir -p "${DEST_DIR}"; }
APP="${DEST_DIR}/Babel.app"

info_plist() {
  cat <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Babel</string>
  <key>CFBundleDisplayName</key><string>Babel</string>
  <key>CFBundleIdentifier</key><string>${BUNDLE_ID}</string>
  <key>CFBundleExecutable</key><string>Babel</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>3</string>
  <key>CFBundleShortVersionString</key><string>3</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSHumanReadableCopyright</key><string>Speech: Cohere Transcribe 2 Nano (Apache 2.0), Underdog Bark 3.0 by Conway Research (CC BY 4.0). Speakers: pyannote community-1 (CC BY 4.0).</string>
  <key>NSMicrophoneUsageDescription</key>
  <string>Babel listens while you hold your shortcut key and turns your speech into text on this Mac.</string>
  <key>NSAudioCaptureUsageDescription</key>
  <string>When you transcribe a meeting, Babel records the call's sound so the other people's words are in the transcript. It stays on this Mac.</string>
</dict>
</plist>
PLIST
}
INFO_PLIST="$(info_plist)"

# The app shell only needs rebuilding when its own parts change (rarely). Keeping
# it unchanged means macOS keeps Babel's Microphone and Accessibility permissions.
inputs="$( { cat "${SRC}/launcher.m" "${SRC}/AppIcon.icns"; printf "%s" "${INFO_PLIST}"; } | shasum -a 256 | cut -d' ' -f1)"
need_build=1
if [[ -x "${APP}/Contents/MacOS/Babel" && -f "${BUILD_STAMP}" && "$(cat "${BUILD_STAMP}")" == "${inputs}" ]]; then
  need_build=0
fi

# The speech engine (setup.sh) is set up again when setup.sh changes, e.g. a new package.
setup_sum="$(shasum -a 256 "${SRC}/setup.sh" | cut -d' ' -f1)"
if [[ -f "${BABEL_HOME}/runtime/READY" && ! -f "${SETUP_STAMP}" && -f "${BABEL_HOME}/app/setup.sh" ]]; then
  # Installed before this check existed: the setup.sh in use is the one that set it up.
  shasum -a 256 "${BABEL_HOME}/app/setup.sh" | cut -d' ' -f1 > "${SETUP_STAMP}"
fi
need_setup=0
if [[ ! -f "${BABEL_HOME}/runtime/READY" || "${MODE}" == "repair" ]]; then
  need_setup=1
elif [[ -f "${SETUP_STAMP}" && "$(cat "${SETUP_STAMP}")" != "${setup_sum}" ]]; then
  need_setup=2   # set up before, but setup.sh changed
fi

# Where this copy came from: a git checkout can be updated from (app/update.sh).
write_source_info() {
  # (xcode-select first: without the Command Line Tools, /usr/bin/git only pops up an installer)
  if [[ -d "${HERE}/.git" ]] && xcode-select -p >/dev/null 2>&1 && git -C "${HERE}" rev-parse HEAD >/dev/null 2>&1; then
    printf "%s\n" "${HERE}" > "${BABEL_HOME}/app/source-dir"
    dirty=0
    [[ -n "$(git -C "${HERE}" status --porcelain --untracked-files=no 2>/dev/null)" ]] && dirty=1
    {
      echo "commit=$(git -C "${HERE}" rev-parse HEAD)"
      echo "branch=$(git -C "${HERE}" symbolic-ref --short -q HEAD || echo detached)"
      echo "date=$(git -C "${HERE}" log -1 --format=%cI HEAD)"
      echo "dirty=${dirty}"
      echo "installed=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } > "${BABEL_HOME}/app/BUILD"
    rm -f "${BABEL_HOME}/app/feed.conf"
  elif [[ -f "${HERE}/feed.conf" && -f "${HERE}/BUILD" ]]; then
    # A release zip (tools/release.sh): updates come from its download site.
    rm -f "${BABEL_HOME}/app/source-dir"
    install -m 600 "${HERE}/feed.conf" "${BABEL_HOME}/app/feed.conf"
    { cat "${HERE}/BUILD"; echo "installed=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; } > "${BABEL_HOME}/app/BUILD"
  else
    # Installed from a plain download: nothing to update from.
    rm -f "${BABEL_HOME}/app/source-dir" "${BABEL_HOME}/app/BUILD" "${BABEL_HOME}/app/feed.conf"
  fi
}

install_code() {
  mkdir -p "${BABEL_HOME}/app"
  install -m 644 "${SRC}/babel.py" "${BABEL_HOME}/app/babel.py"
  install -m 755 "${SRC}/setup.sh" "${BABEL_HOME}/app/setup.sh"
  install -m 755 "${SRC}/update.sh" "${BABEL_HOME}/app/update.sh"
  # The key release updates must be signed with. A release can replace it, because that
  # release was itself checked against the key installed before it.
  if [[ -f "${SRC}/release-key.pub" ]]; then
    install -m 644 "${SRC}/release-key.pub" "${BABEL_HOME}/app/release-key.pub"
  fi
  install_metal
  write_source_info
}

# The fast engine (app/metal): babel-metal and its kernels come built in a release zip; a git
# checkout has only the sources, and Babel then uses its PyTorch engine. Babel exports the model
# for it on first use (into ~/.babel/model-metal, kept across updates).
install_metal() {
  local M="${BABEL_HOME}/app/metal"
  rm -rf "${M}.new"
  mkdir -p "${M}.new"
  for f in export.py REVISION LICENSE; do
    [[ -f "${SRC}/metal/${f}" ]] && install -m 644 "${SRC}/metal/${f}" "${M}.new/${f}"
  done
  if [[ -x "${SRC}/metal/babel-metal" && -d "${SRC}/metal/cohere-metal_CohereMetal.bundle" ]]; then
    install -m 755 "${SRC}/metal/babel-metal" "${M}.new/babel-metal"
    cp -R "${SRC}/metal/cohere-metal_CohereMetal.bundle" "${M}.new/"
    # Babel's own program, from the release it just checked: a zip downloaded in a browser
    # marks it as from the internet, and macOS would then refuse to start it.
    xattr -dr com.apple.quarantine "${M}.new" >/dev/null 2>&1 || true
  fi
  rm -rf "${M}"
  mv "${M}.new" "${M}"
}

if [[ "${MODE}" == "status" ]]; then
  echo "app=${APP}"
  echo "bundle_inputs=${inputs}"
  echo "need_build=${need_build}    # 1: the app shell is rebuilt and permissions must be granted again"
  echo "need_setup=${need_setup}    # 1: not set up yet, 2: setup.sh changed (engine set up again)"
  exit 0
fi

# ---------------------------------------------------------------- code-only update (from Babel)
if [[ "${MODE}" == "code" ]]; then
  if [[ "${need_build}" == 1 || "${need_setup}" != 0 ]]; then
    [[ "${need_build}" == 1 ]] && echo "reason=app"
    [[ "${need_setup}" != 0 ]] && echo "reason=engine"
    exit 3
  fi
  install_code
  echo "Babel's code is updated. Restart Babel to use it."
  exit 0
fi

# ---------------------------------------------------------------- build tools (only if building)
if [[ "${need_build}" == 1 ]]; then
  if ! xcode-select -p >/dev/null 2>&1; then
    echo
    bold "Babel needs Apple's free Command Line Tools to finish installing (one time)."
    echo "A window will appear: click \"Install\" and wait until it's done (a few minutes)."
    xcode-select --install >/dev/null 2>&1 || true
    printf "Waiting for the Command Line Tools"
    waited=0
    until xcode-select -p >/dev/null 2>&1; do
      sleep 5; waited=$((waited + 5)); printf "."
      if [[ "${waited}" -ge 3600 ]]; then
        fail "The Command Line Tools didn't finish installing. Install them, then run this command again."
      fi
    done
    echo " done."
  fi
fi

# ---------------------------------------------------------------- stop a running copy
launchctl bootout "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || true
pkill -x Babel >/dev/null 2>&1 || true
pkill -f "Bark Dictation.app/Contents/MacOS" >/dev/null 2>&1 || true
sleep 1
if [[ -d "${HOME}/Applications/Bark Dictation.app" ]]; then
  rm -rf "${HOME}/Applications/Bark Dictation.app"
  echo "Removed the old \"Bark Dictation\" app (your history moves over to Babel)."
fi

# ---------------------------------------------------------------- app code
install_code

# ---------------------------------------------------------------- app shell
if [[ "${need_build}" == 1 ]]; then
  echo "Building Babel…"
  TMP="$(mktemp -d)"
  B="${TMP}/Babel.app"
  mkdir -p "${B}/Contents/MacOS" "${B}/Contents/Resources"
  if ! clang -fobjc-arc -O2 -arch arm64 -mmacosx-version-min=13.0 -framework Cocoa \
         -o "${B}/Contents/MacOS/Babel" "${SRC}/launcher.m" 2>"${TMP}/build.log"; then
    cat "${TMP}/build.log"
    fail "Building Babel failed (details above)."
  fi
  cp "${SRC}/AppIcon.icns" "${B}/Contents/Resources/AppIcon.icns"
  printf "%s\n" "${INFO_PLIST}" > "${B}/Contents/Info.plist"
  xattr -cr "${B}" 2>/dev/null || true
  codesign --force --sign - "${B}" >/dev/null 2>&1 || fail "Couldn't sign Babel."

  had_app=0
  [[ -d "${APP}" ]] && had_app=1
  rm -rf "${APP}"
  ditto "${B}" "${APP}" || fail "Couldn't copy Babel into ${DEST_DIR}."
  rm -rf "${TMP}"
  echo "${inputs}" > "${BUILD_STAMP}"
  if [[ "${had_app}" == 1 ]]; then
    # The app shell changed, so old permission entries no longer match it.
    tccutil reset Accessibility "${BUNDLE_ID}" >/dev/null 2>&1 || true
    tccutil reset Microphone "${BUNDLE_ID}" >/dev/null 2>&1 || true
    PERMS_RESET=1
  fi
  NEW_APP=1
else
  echo "Babel app is up to date (permissions kept)."
fi

# ---------------------------------------------------------------- speech engine (one time)
if [[ "${need_setup}" == 0 ]]; then
  echo "Speech engine already installed."
else
  rm -f "${BABEL_HOME}/runtime/READY"
  echo
  [[ "${need_setup}" == 2 ]] && echo "This version changes the speech engine, so it is set up again."
  bold "Downloading the speech engine (about 2.2 GB, 5-20 minutes)"
  echo "You can leave this window open and do something else."
  echo
  trap 'printf "\n"; fail "Cancelled. Run the same command again to continue."' INT
  BABEL_HOME="${BABEL_HOME}" BABEL_APP_SCRIPT="${BABEL_HOME}/app/babel.py" bash "${BABEL_HOME}/app/setup.sh" |
  while IFS= read -r line; do
    case "${line}" in
      "@@ ERR "*)
        printf "\r\033[K\033[31m✗ %s\033[0m\n" "${line#@@ ERR }" ;;
      "@@ "*)
        rest="${line#@@ }"; pct="${rest%% *}"; msg="${rest#* }"
        [[ "${pct}" =~ ^[0-9]+$ ]] || continue
        filled=$((pct * 28 / 100)); bar=""
        i=0
        while [[ "${i}" -lt 28 ]]; do
          if [[ "${i}" -lt "${filled}" ]]; then bar="${bar}█"; else bar="${bar}░"; fi
          i=$((i + 1))
        done
        printf "\r\033[K%s %3d%%  %s" "${bar}" "${pct}" "${msg:0:60}" ;;
    esac
  done
  status=${PIPESTATUS[0]}
  trap - INT
  printf "\n"
  if [[ "${status}" -ne 0 ]]; then
    echo
    echo "Last lines of the setup log (${BABEL_HOME}/setup.log):"
    tail -n 15 "${BABEL_HOME}/setup.log" 2>/dev/null | sed 's/^/   /'
    fail "Setup didn't finish. Run the same command again to retry (it continues where it stopped)."
  fi
  echo "${setup_sum}" > "${SETUP_STAMP}"
fi

# ---------------------------------------------------------------- start it
echo
echo "Starting Babel…"
open "${APP}"

echo
bold "✓ Babel is installed"
if [[ "${NEW_APP:-0}" == 1 ]]; then
  echo
  echo "One-time permissions:"
  echo "  • Microphone: click Allow when asked."
  echo "  • Accessibility: System Settings > Privacy & Security > Accessibility >"
  echo "    turn on \"Babel\". (The Babel window has a button that takes you there.)"
  if [[ "${PERMS_RESET:-0}" == 1 ]]; then
    echo "    This update changed the app, so please switch it on again. If \"Babel\" is"
    echo "    listed but doesn't work, remove it with the − button and add it again."
  fi
fi
echo
echo "Hold fn, talk, and let go. You can change the key in Babel > Settings."
echo "Babel restarts by itself if it ever stops; quitting it keeps it closed."
