#!/bin/bash
# Babel updater. Two ways Babel can be installed, two places updates come from:
#   from a git checkout (install.sh run inside a `git clone`, remembered in
#     ~/.babel/app/source-dir): fetches and fast-forwards that checkout. For the developer.
#   from a release zip (tools/release.sh): downloads the newest signed release from the
#     site in ~/.babel/app/feed.conf. For everyone else; only tagged versions reach them.
#
#   bash ~/.babel/app/update.sh            pull the newest version and install it (Terminal)
#   bash ~/.babel/app/update.sh --check    only look; prints key=value lines, changes nothing
#   bash ~/.babel/app/update.sh --app      used by Babel's "Install & Restart": pulls, then
#                                          installs only the code. Exit 3: the update also
#                                          changes the app shell or the speech engine, so the
#                                          full installer has to run (in Terminal).
#
# git: follows the branch the checkout is on (normally main) and only fast-forwards:
# local commits or edits that conflict stop it, nothing is overwritten.
# release: installs only a newer version whose latest.txt is signed by release-key.pub.
#
# Output for --check / --app is "key=value" lines; "error=..." and a non-zero exit on failure.
# Written for macOS's built-in bash 3.2 (see install.sh).
set -uo pipefail

MODE="terminal"
case "${1:-}" in
  --check) MODE="check" ;;
  --app) MODE="app" ;;
  "") ;;
  *) echo "Unknown option: ${1}   (use --check, or nothing)"; exit 2 ;;
esac

BABEL_HOME="${BABEL_HOME:-${HOME}/.babel}"
BUILD_FILE="${BABEL_HOME}/app/BUILD"

err() {
  if [[ "${MODE}" == "terminal" ]]; then
    printf "\n\033[31m✗ %s\033[0m\n" "$1"
  else
    echo "error=$1"
  fi
  exit 1
}

# ---------------------------------------------------------------- release channel
# Installed from a release zip (made by tools/release.sh): updates come from the download
# site in feed.conf. Nothing is installed unless latest.txt is signed by the key this Babel
# already has (release-key.pub) and the zip matches the sha256 in it.
FEED_FILE="${BABEL_HOME}/app/feed.conf"
KEY_FILE="${BABEL_HOME}/app/release-key.pub"
NAMESPACE="babel-release"

conf() { sed -n "s/^$1=//p" "${FEED_FILE}" | head -n 1; }
kv() { sed -n "s/^$1=//p" "$2" | head -n 1; }
curl_quote() { local s="${1//\\/\\\\}"; printf '"%s"' "${s//\"/\\\"}"; }
sha256() { if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1"; else sha256sum "$1"; fi | cut -d' ' -f1; }

# 0 if version $1 is newer than $2 (numbers between the dots; 3.10 > 3.9)
version_gt() {
  local a="$1" b="$2" x y
  while [[ -n "${a}${b}" ]]; do
    x="${a%%.*}"; y="${b%%.*}"
    if [[ "${a}" == *.* ]]; then a="${a#*.}"; else a=""; fi
    if [[ "${b}" == *.* ]]; then b="${b#*.}"; else b=""; fi
    x="${x//[!0-9]/}"; y="${y//[!0-9]/}"
    x=$((10#${x:-0})); y=$((10#${y:-0}))
    [[ "${x}" -gt "${y}" ]] && return 0
    [[ "${x}" -lt "${y}" ]] && return 1
  done
  return 1
}

download() {   # name-on-site, output file
  local auth=""
  [[ -n "$(conf user)" ]] && auth="user = $(curl_quote "$(conf user):$(conf password)")"
  # Config on stdin keeps the password out of the process list. https (or file, for tests)
  # only, also for redirects.
  printf '%s\nurl = %s\n' "${auth}" "$(curl_quote "${FEED_URL}/$1")" |
    curl -fsSL --proto '=https,file' --proto-redir '=https' --max-time 900 --retry 2 -K - -o "$2"
  local rc=$?
  case "${rc}" in
    0) return 0 ;;
    22) err "The download site said no (wrong login, or ${1} isn't there). Ask for a new Babel download." ;;
    6|7|28|35|56) err "Can't reach the download site. Check your internet connection." ;;
    *) err "Downloading ${1} failed (curl error ${rc})." ;;
  esac
}

release_channel() {
  [[ -f "${KEY_FILE}" ]] || err "This Babel has no release key, so it can't check for updates. Install the newest download once."
  FEED_URL="$(conf url)"; FEED_URL="${FEED_URL%/}"
  [[ "${FEED_URL}" == https://* || "${FEED_URL}" == file://* ]] || err "feed.conf has no https:// url."
  local W="${BABEL_HOME}/update" installed_version installed_commit
  ( umask 077; rm -rf "${W}"; mkdir -p "${W}" ) || err "Couldn't make ${W}."

  download latest.txt "${W}/latest.txt"
  download latest.txt.sig "${W}/latest.txt.sig"
  printf "%s %s\n" "${NAMESPACE}" "$(awk '{print $1, $2}' "${KEY_FILE}")" > "${W}/allowed"
  ssh-keygen -q -Y verify -f "${W}/allowed" -I "${NAMESPACE}" -n "${NAMESPACE}" -s "${W}/latest.txt.sig" \
    < "${W}/latest.txt" >/dev/null 2>&1 \
    || err "The update isn't signed with Babel's release key, so it was ignored. Nothing was installed."

  local version zip sum size commit
  version="$(kv version "${W}/latest.txt")"; zip="$(kv zip "${W}/latest.txt")"
  sum="$(kv sha256 "${W}/latest.txt")"; size="$(kv size "${W}/latest.txt")"; commit="$(kv commit "${W}/latest.txt")"
  [[ "${zip}" =~ ^Babel-[A-Za-z0-9.]+\.zip$ && "${sum}" =~ ^[0-9a-f]{64}$ && "${version}" =~ ^[0-9][A-Za-z0-9.]*$ ]] \
    || err "The update information is incomplete."

  installed_version="$(kv version "${BUILD_FILE}" 2>/dev/null)"
  [[ -n "${installed_version}" ]] || installed_version="$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "${BABEL_HOME}/app/babel.py" 2>/dev/null | head -n 1)"
  installed_commit="$(kv commit "${BUILD_FILE}" 2>/dev/null)"
  local new=0
  if version_gt "${version}" "${installed_version:-0}"; then
    new="$(grep -c '^change=' "${W}/latest.txt")"
    [[ "${new}" -gt 0 ]] || new=1
  fi

  if [[ "${MODE}" == "check" ]]; then
    echo "channel=release"
    echo "installed=${installed_commit}"
    echo "installed_version=${installed_version}"
    echo "latest=${commit}"
    echo "new=${new}"
    echo "version=${version}"
    echo "date=$(kv date "${W}/latest.txt")"
    [[ "${new}" -gt 0 ]] && grep '^change=' "${W}/latest.txt" | head -n 8
    exit 0
  fi

  if [[ "${new}" == 0 ]]; then
    echo "Babel ${installed_version} is up to date."
    exit 0
  fi
  [[ "${MODE}" == "terminal" ]] && echo "Downloading Babel ${version}…"
  download "${zip}" "${W}/${zip}"
  [[ "$(wc -c < "${W}/${zip}" | tr -d ' ')" == "${size}" && "$(sha256 "${W}/${zip}")" == "${sum}" ]] \
    || err "The download is damaged (it doesn't match the signed checksum). Nothing was installed."

  local dest="${BABEL_HOME}/releases/${version}"
  ( umask 077; rm -rf "${dest}"; mkdir -p "${dest}" ) || err "Couldn't make ${dest}."
  if command -v ditto >/dev/null 2>&1; then
    ditto -x -k "${W}/${zip}" "${dest}" || err "Couldn't unpack the update."
  else
    unzip -q "${W}/${zip}" -d "${dest}" || err "Couldn't unpack the update."
  fi
  [[ -f "${dest}/Babel/install.sh" ]] || err "The update is missing its installer."
  # keep only this release
  for old in "${BABEL_HOME}/releases/"*; do
    [[ "${old}" != "${dest}" ]] && rm -rf "${old}"
  done

  if [[ "${MODE}" == "terminal" ]]; then
    exec bash "${dest}/Babel/install.sh"
  fi
  bash "${dest}/Babel/install.sh" --code-only
  local rc=$?
  [[ "${rc}" == 3 ]] && echo "installer=${dest}/Babel"
  exit "${rc}"
}

if [[ -z "${BABEL_SOURCE:-}" && ! -f "${BABEL_HOME}/app/source-dir" && -f "${FEED_FILE}" ]]; then
  export PATH="${PATH:+${PATH}:}/usr/bin:/bin:/usr/sbin:/sbin"
  release_channel
fi

# ---------------------------------------------------------------- git channel
SRC_DIR="${BABEL_SOURCE:-}"
if [[ -z "${SRC_DIR}" && -f "${BABEL_HOME}/app/source-dir" ]]; then
  SRC_DIR="$(head -n 1 "${BABEL_HOME}/app/source-dir")"
fi
[[ -n "${SRC_DIR}" ]] || err "Babel wasn't installed from a git checkout or a release download, so there's nothing to update from."
[[ -d "${SRC_DIR}/.git" ]] || err "The checkout Babel was installed from is gone (${SRC_DIR}). Clone it again and run install.sh in it once."
xcode-select -p >/dev/null 2>&1 || err "Updating needs Apple's Command Line Tools (for git). Run: xcode-select --install"

# Babel runs this from launchd, where PATH is short: add the usual places for gh and git helpers.
export PATH="${PATH:+${PATH}:}/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# Never wait for a password prompt that nobody can see.
[[ "${MODE}" != "terminal" ]] && export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/usr/bin/false SSH_ASKPASS=/usr/bin/false
g() { git -C "${SRC_DIR}" "$@"; }

branch="$(g symbolic-ref --short -q HEAD)" || err "The checkout isn't on a branch (${SRC_DIR}). Run: git -C \"${SRC_DIR}\" switch main"
upstream="$(g rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null)" \
  || err "Branch ${branch} doesn't track a remote branch. Run: git -C \"${SRC_DIR}\" branch -u origin/${branch}"
remote="${upstream%%/*}"

fetch_out="$(g fetch --quiet "${remote}" 2>&1)" || {
  case "${fetch_out}" in
    *"Authentication"*|*"could not read Username"*|*"terminal prompts disabled"*|*"403"*|*"Permission denied"*)
      err "GitHub refused the download (not signed in). In Terminal run: gh auth login   (or update once from Terminal: bash ~/.babel/app/update.sh)" ;;
    *"Could not resolve host"*|*"unable to access"*|*"timed out"*)
      err "Can't reach GitHub. Check your internet connection." ;;
    *)
      err "git fetch failed: $(printf "%s" "${fetch_out}" | tail -n 1)" ;;
  esac
}

installed=""
[[ -f "${BUILD_FILE}" ]] && installed="$(sed -n 's/^commit=//p' "${BUILD_FILE}" | head -n 1)"
latest="$(g rev-parse '@{u}')" || err "Couldn't read ${upstream}."
head="$(g rev-parse HEAD)"

# How many commits the installed copy is behind the remote branch.
new=0
if [[ "${installed}" != "${latest}" ]]; then
  if [[ -n "${installed}" ]] && g merge-base --is-ancestor "${installed}" "${latest}" 2>/dev/null; then
    new="$(g rev-list --count "${installed}..${latest}")"
  elif [[ -n "${installed}" ]] && g merge-base --is-ancestor "${latest}" "${installed}" 2>/dev/null; then
    new=0   # installed from local commits that are ahead of the remote
  else
    new=1   # unknown or unrelated install: treat as one update
  fi
fi

if [[ "${MODE}" == "check" ]]; then
  version="$(g show "${latest}:app/babel.py" 2>/dev/null | sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' | head -n 1)"
  echo "branch=${branch}"
  echo "upstream=${upstream}"
  echo "installed=${installed}"
  echo "latest=${latest}"
  echo "new=${new}"
  echo "version=${version}"
  echo "date=$(g log -1 --format=%cI "${latest}")"
  if [[ "${new}" -gt 0 && -n "${installed}" ]] && g merge-base --is-ancestor "${installed}" "${latest}" 2>/dev/null; then
    g log --format='change=%s' -n 8 "${installed}..${latest}"
  elif [[ "${new}" -gt 0 ]]; then
    g log --format='change=%s' -n 1 "${latest}"
  fi
  exit 0
fi

# ---------------------------------------------------------------- apply
if [[ "${head}" != "${latest}" ]]; then
  if ! g merge-base --is-ancestor HEAD "${latest}"; then
    err "The checkout has commits that aren't on ${upstream}, so it can't simply move forward. Sort it out in ${SRC_DIR} (git status)."
  fi
  merge_out="$(g merge --ff-only --quiet "${latest}" 2>&1)" \
    || err "Couldn't update the checkout (local edits in the way?): $(printf "%s" "${merge_out}" | tail -n 1)"
fi

if [[ "${MODE}" == "terminal" ]]; then
  echo "Updated ${SRC_DIR} to $(g log -1 --format='%h %s')."
  exec bash "${SRC_DIR}/install.sh"
fi

# --app: code only; exit 3 asks for the full installer
bash "${SRC_DIR}/install.sh" --code-only
rc=$?
[[ "${rc}" == 3 ]] && echo "installer=${SRC_DIR}"
exit "${rc}"
