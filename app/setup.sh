#!/bin/bash
# Babel first-run setup. Run by the app's "Download & Set Up" button.
#
# Installs everything privately into ~/.babel (nothing system-wide):
#   runtime/bin      uv, the tool that downloads Python and packages
#   runtime/python   a standalone Python 3.11
#   runtime/venv     the app's packages (PyTorch, transformers, …)
#   model-transcribe2/  Cohere Transcribe 2 Nano, the default speech model
#   model/           the Bark 3.0 Clean speech model (the alternative in Settings)
#
# Lines starting with "@@ " are progress for the app window ("@@ 42 message" or
# "@@ ERR message"). Everything else goes to ~/.babel/setup.log.
set -uo pipefail

APP_HOME="${BABEL_HOME:-$HOME/.babel}"
APP_SCRIPT="${BABEL_APP_SCRIPT:-}"
RT="$APP_HOME/runtime"
LOG="$APP_HOME/setup.log"
MODEL_REPO="ConwayResearch/Underdog-Bark-3.0-Clean"
# Reviewed 5 Nov 2026. bark_loader.py is the only downloaded code that runs; model.bark is data.
LOADER_SHA="97ee639ccfc9359a2ea8d9e9d253a630149932e9da629ce0d1363b9b44ec21ba"
MODEL_SHA="b67ca90d94b79a36af4616f1cb3f241884925de7aa9f3e673a8d5c6c4cfd3436"
# Cohere Transcribe 2 Nano (Apache 2.0). Runs on transformers' own code: nothing downloaded runs,
# the files are weights and settings. Pinned to the reviewed commit (9 Dec 2026).
T2_REPO="CohereLabs/cohere-transcribe-2.0-nano"
T2_REV="5c711e69110b7a9759876fe2e1ad4d831ab7bdc8"
T2_SHA="4b59b6cec716eb988ac7e2e519293d42c5ddd6c615f58914849508f6d2bedc14"
T2_DIR="${APP_HOME}/model-transcribe2"

mkdir -p "$APP_HOME" "$RT"
exec 3>&1              # fd 3: progress for the app
exec >>"$LOG" 2>&1     # everything else: the log

progress() { echo "@@ $1 $2" >&3; echo "== [$1%] $2"; }
fail() { echo "@@ ERR $1" >&3; echo "!! FAILED: $1"; exit 1; }
trap 'pkill -P $$ 2>/dev/null; echo "!! cancelled"; exit 130' TERM INT
sha() { shasum -a 256 "$1" 2>/dev/null | cut -d' ' -f1; }

echo
echo "==== Babel setup, $(date)"

[[ "$(uname -m)" == "arm64" ]] || fail "Babel needs a Mac with Apple silicon (M1 or newer)."
[[ -f "$APP_SCRIPT" ]] || fail "The app is incomplete. Please download it again."

free_gb=$(df -g "$HOME" | awk 'NR==2 {print $4}')
if [[ -n "$free_gb" && "$free_gb" -lt 5 ]]; then
  fail "Not enough free disk space: Babel needs about 5 GB, you have ${free_gb} GB."
fi

progress 3 "Checking your internet connection…"
curl -sfI --max-time 15 https://huggingface.co >/dev/null \
  || fail "Can't reach the internet. Check your connection and click Try Again."

export UV_INSTALL_DIR="$RT/bin" UV_NO_MODIFY_PATH=1 INSTALLER_NO_MODIFY_PATH=1
export UV_PYTHON_INSTALL_DIR="$RT/python" UV_CACHE_DIR="$RT/cache"
export UV_PYTHON_PREFERENCE=only-managed   # never use a Python that's already on the Mac
UV="$RT/bin/uv"

if [[ ! -x "$UV" ]]; then
  progress 6 "Downloading the installer tool…"
  curl -LsSf https://astral.sh/uv/install.sh | sh || fail "Couldn't download the installer tool. Try again."
  [[ -x "$UV" ]] || fail "The installer tool didn't install correctly."
fi

progress 12 "Downloading Python…"
"$UV" python install 3.11 || fail "Couldn't download Python. Try again."

progress 18 "Preparing…"
rm -f "$RT/READY"
rm -rf "$RT/venv"
"$UV" venv --python 3.11 "$RT/venv" || fail "Couldn't create the app's environment."
PY="$RT/venv/bin/python"

progress 22 "Downloading the speech engine (the biggest step, about 1 GB)…"
"$UV" pip install --python "$PY" \
  transformers==5.27.0 torch==2.8.0 constriction==0.5.0 numpy==2.4.6 \
  soundfile==0.14.0 soxr==1.1.0 librosa==0.11.0 huggingface_hub==2.5.0 \
  || fail "Downloading the speech engine failed. Try again to continue where it stopped."

progress 64 "Installing app components…"
"$UV" pip install --python "$PY" \
  sounddevice pyobjc-framework-Cocoa pyobjc-framework-Quartz \
  pyobjc-framework-ApplicationServices pyobjc-framework-WebKit \
  pyobjc-framework-ServiceManagement \
  || fail "Installing app components failed. Try again."

# ---------------------------------------------------------------- model
if [[ "$(sha "$APP_HOME/model/model.bark")" == "$MODEL_SHA" && \
      "$(sha "$APP_HOME/model/bark_loader.py")" == "$LOADER_SHA" ]]; then
  progress 70 "Second speech model already downloaded."
else
  progress 70 "Downloading the second speech model (180 MB)…"
  rm -rf "$APP_HOME/model.download"
  "$RT/venv/bin/hf" download "$MODEL_REPO" --local-dir "$APP_HOME/model.download" \
    --include "model.bark" --include "bark_loader.py" --include "NOTICE" \
    || fail "Downloading the speech model failed. Try again."

  progress 72 "Checking the download…"
  [[ "$(sha "$APP_HOME/model.download/bark_loader.py")" == "$LOADER_SHA" ]] \
    || fail "The downloaded model code isn't the reviewed version, so it wasn't run. Nothing was changed."
  [[ "$(sha "$APP_HOME/model.download/model.bark")" == "$MODEL_SHA" ]] \
    || fail "The downloaded model file isn't the expected one, so it wasn't used. Nothing was changed."
  rm -rf "$APP_HOME/model"
  mv "$APP_HOME/model.download" "$APP_HOME/model"
fi
echo "$MODEL_REPO" > "$APP_HOME/model/REPO"

if [[ "$(sha "${T2_DIR}/model.safetensors")" == "${T2_SHA}" && \
      "$(cat "${T2_DIR}/REVISION" 2>/dev/null)" == "${T2_REV}" ]]; then
  progress 74 "Speech model already downloaded."
else
  progress 74 "Downloading the speech model, Cohere Transcribe 2 Nano (900 MB)…"
  rm -rf "${T2_DIR}.download"
  "${RT}/venv/bin/hf" download "${T2_REPO}" --revision "${T2_REV}" --local-dir "${T2_DIR}.download" \
    --include "*.json" --include "chat_template.jinja" --include "model.safetensors" \
    --include "alignment_tokenizer/*" \
    || fail "Downloading the speech model failed. Try again to continue where it stopped."

  progress 86 "Checking the download…"
  [[ "$(sha "${T2_DIR}.download/model.safetensors")" == "${T2_SHA}" ]] \
    || fail "The downloaded speech model isn't the expected one, so it wasn't used. Nothing was changed."
  rm -rf "${T2_DIR}.download/.cache"
  echo "${T2_REV}" > "${T2_DIR}.download/REVISION"
  rm -rf "${T2_DIR}"
  mv "${T2_DIR}.download" "${T2_DIR}"
fi

# ---------------------------------------------------------------- test
progress 90 "Testing the speech model (can take a minute)…"
"$PY" "$APP_SCRIPT" --selftest || fail "The speech model didn't start. See setup.log for details."

progress 97 "Finishing up…"
lib="$("$PY" -c 'import sys, os; print(os.path.join(sys.base_prefix, "lib", "libpython%d.%d.dylib" % sys.version_info[:2]))')"
[[ -f "$lib" ]] || fail "Python's library is missing ($lib)."
echo "$lib" > "$RT/libpython.path"
rm -rf "$RT/cache"   # download cache, ~1 GB, no longer needed
touch "$RT/READY"

progress 100 "Done"
echo "==== setup finished"
exit 0
