#!/bin/bash
# Builds and signs a Babel release from the tagged commit. GitHub Actions runs it when a
# version tag (v3.6) is pushed (.github/workflows/release.yml); tests/github_release_test.sh
# runs it with a throwaway key.
#
#   BABEL_SIGNING_KEY="$(cat signing_key)" bash .github/build-release.sh v3.6 OUTDIR
#
# OUTDIR gets:
#   Babel-3.6.zip, Babel.zip   the app: git files + feed.conf (where updates come from) + BUILD
#   latest.txt                 version, zip name, sha256, size, release notes
#   latest.txt.sig             ssh-keygen signature of latest.txt
#   notes.md                   the release notes for the GitHub release page
#
# Installed Babels download latest.txt(.sig) from the newest release, check the signature
# against the key they already have (app/release-key.pub) and the zip against its sha256,
# and only then install. The private key lives only in the repository's Actions secrets.
#
# Settings (environment): BABEL_SIGNING_KEY (the private key, OpenSSH format) or
# BABEL_SIGNING_KEY_FILE; FEED_URL (default: this repository's latest release downloads).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAMESPACE="babel-release"
die() { echo "build-release: $*" >&2; exit 1; }
sha256() { if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1"; else sha256sum "$1"; fi | cut -d' ' -f1; }
g() { git -C "${ROOT}" "$@"; }

TAG="${1:-}"
OUT="${2:-}"
[[ "${TAG}" =~ ^v[0-9]+(\.[0-9]+)*$ ]] || die "usage: build-release.sh v3.6 OUTDIR"
[[ -n "${OUT}" ]] || die "usage: build-release.sh v3.6 OUTDIR"
VERSION="${TAG#v}"
REPO="${GITHUB_REPOSITORY:-smolwizard/babel}"
FEED_URL="${FEED_URL:-https://github.com/${REPO}/releases/latest/download}"
[[ "${FEED_URL}" =~ ^(https|file):// ]] || die "FEED_URL must be https:// (or file:// in tests)"

commit="$(g rev-parse -q --verify "${TAG}^{commit}" || g rev-parse HEAD)"
version="$(g show "${commit}:app/babel.py" | sed -n 's/^APP_VERSION = "\(.*\)"$/\1/p' | head -n 1)"
[[ "${version}" == "${VERSION}" ]] || die "${TAG} is APP_VERSION ${version} in app/babel.py, not ${VERSION}."

T="$(mktemp -d "${TMPDIR:-/tmp}/babel-build.XXXXXX")"
trap 'rm -rf "${T}"' EXIT
KEY="${T}/signing_key"
( umask 077
  if [[ -n "${BABEL_SIGNING_KEY_FILE:-}" ]]; then cp "${BABEL_SIGNING_KEY_FILE}" "${KEY}"
  elif [[ -n "${BABEL_SIGNING_KEY:-}" ]]; then printf '%s\n' "${BABEL_SIGNING_KEY}" > "${KEY}"
  else die "no signing key (set the BABEL_SIGNING_KEY secret)"; fi )
chmod 600 "${KEY}"
# The key inside the release must be the one we sign with, or no installed Babel would accept it.
ours="$(ssh-keygen -y -f "${KEY}" 2>/dev/null | awk '{print $1, $2}')" || true
[[ -n "${ours}" ]] || die "the signing key can't be read (is the secret the whole private key file?)"
theirs="$(g show "${commit}:app/release-key.pub" 2>/dev/null | awk '{print $1, $2}')"
[[ "${ours}" == "${theirs}" ]] || die "the signing key isn't the one in app/release-key.pub."

rm -rf "${OUT}"; mkdir -p "${OUT}" "${T}/Babel"
date_iso="$(g log -1 --format=%cI "${commit}")"
g archive --format=tar "${commit}" install.sh uninstall.sh "HOW TO INSTALL.txt" app | tar -xf - -C "${T}/Babel"
# The fast engine, built on a Mac by .github/workflows/metal-engine.yml: babel-metal and the
# kernels it compiles at start (cohere-metal_CohereMetal.bundle) go next to app/metal/export.py.
# Without it (BABEL_METAL_DIR unset, as in the tests) Babel uses its PyTorch engine.
metal="no"
if [[ -n "${BABEL_METAL_DIR:-}" ]]; then
  # The bundle is flat or has Contents/Resources, depending on the SwiftPM version.
  [[ -x "${BABEL_METAL_DIR}/babel-metal" && -n "$(find "${BABEL_METAL_DIR}/cohere-metal_CohereMetal.bundle" -name Kernels.metal 2>/dev/null)" ]] \
    || die "BABEL_METAL_DIR (${BABEL_METAL_DIR}) has no babel-metal with its kernels."
  cp "${BABEL_METAL_DIR}/babel-metal" "${T}/Babel/app/metal/babel-metal"
  cp -R "${BABEL_METAL_DIR}/cohere-metal_CohereMetal.bundle" "${T}/Babel/app/metal/"
  chmod 755 "${T}/Babel/app/metal/babel-metal"
  metal="yes"
fi
printf 'url=%s\n' "${FEED_URL}" > "${T}/Babel/feed.conf"
{
  echo "commit=${commit}"
  echo "version=${VERSION}"
  echo "tag=${TAG}"
  echo "date=${date_iso}"
  echo "channel=release"
  echo "metal=${metal}"
} > "${T}/Babel/BUILD"

zipname="Babel-${VERSION}.zip"
python3 -I - "${T}" "${OUT}/${zipname}" <<'PY'
import os, sys, zipfile
base, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for d, dirs, files in os.walk(os.path.join(base, "Babel")):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(d, f)
            info = zipfile.ZipInfo(os.path.relpath(p, base), date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = (os.stat(p).st_mode & 0o777 | 0o100000) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(p, "rb") as fh:
                z.writestr(info, fh.read())
PY
cp "${OUT}/${zipname}" "${OUT}/Babel.zip"

# Release notes: the "- " lines of the tag's message (tools/publish-public.sh writes them),
# else of the commit message, else just the version.
notes="$(g tag -l --format='%(contents)' "${TAG}" 2>/dev/null | sed -n 's/^- //p')"
[[ -n "${notes}" ]] || notes="$(g log -1 --format=%B "${commit}" | sed -n 's/^- //p')"
[[ -n "${notes}" ]] || notes="Babel ${VERSION}"
{
  echo "version=${VERSION}"
  echo "tag=${TAG}"
  echo "commit=${commit}"
  echo "date=${date_iso}"
  echo "zip=${zipname}"
  echo "sha256=$(sha256 "${OUT}/${zipname}")"
  echo "size=$(wc -c < "${OUT}/${zipname}" | tr -d ' ')"
  printf '%s\n' "${notes}" | head -n 30 | sed 's/^/change=/'
} > "${OUT}/latest.txt"
ssh-keygen -q -Y sign -f "${KEY}" -n "${NAMESPACE}" "${OUT}/latest.txt" </dev/null >/dev/null 2>&1 || die "signing failed"

# Check our own work exactly as a Mac will.
printf '%s %s\n' "${NAMESPACE}" "${theirs}" > "${T}/allowed"
ssh-keygen -q -Y verify -f "${T}/allowed" -I "${NAMESPACE}" -n "${NAMESPACE}" -s "${OUT}/latest.txt.sig" \
  < "${OUT}/latest.txt" >/dev/null || die "the signature doesn't verify"

{
  echo "## What's new"
  echo
  printf '%s\n' "${notes}" | head -n 30 | sed 's/^/- /'
  echo
  echo "## Install"
  echo
  echo 'Paste this into Terminal:'
  echo
  echo '```'
  echo "curl -fL -o ~/Downloads/Babel.zip https://github.com/${REPO}/releases/latest/download/Babel.zip && ditto -xk ~/Downloads/Babel.zip ~/Downloads && bash ~/Downloads/Babel/install.sh"
  echo '```'
  echo
  echo "Already have Babel? It updates itself. Needs a Mac with Apple silicon and macOS 13 or later."
} > "${OUT}/notes.md"
echo "Built Babel ${VERSION} (${zipname}, $(wc -c < "${OUT}/${zipname}" | tr -d ' ') bytes), signed."
