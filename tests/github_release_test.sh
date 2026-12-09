#!/bin/bash
# GitHub releases end to end, without GitHub: .github/build-release.sh builds and signs into a
# folder (read through file://, as installed Babels read the latest release), a fake Mac
# installs the zip, then updates from the next release, and refuses tampered or foreign ones.
#   bash tests/github_release_test.sh
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/babel-ghrel-test.XXXXXX")"
trap 'rm -rf "${T}"' EXIT
pass=0
failed=0
ok() { pass=$((pass + 1)); echo "  ok   $1"; }
bad() { failed=$((failed + 1)); echo "  FAIL $1"; if [[ -n "${2:-}" ]]; then printf "%s\n" "$2" | sed 's/^/       /'; fi; }

mkdir -p "${T}/stub" "${T}/home" "${T}/rel"
cat > "${T}/stub/uname" <<'EOF'
#!/bin/bash
if [[ "${1:-}" == "-m" ]]; then echo arm64; else echo Darwin; fi
EOF
printf '#!/bin/bash\necho 14.5\n' > "${T}/stub/sw_vers"
printf '#!/bin/bash\necho /Library/Developer/CommandLineTools\n' > "${T}/stub/xcode-select"
chmod +x "${T}/stub/"*
export PATH="${T}/stub:${PATH}"
export HOME="${T}/home" BABEL_HOME="${T}/home/.babel"
export GIT_CONFIG_GLOBAL="${T}/gitconfig" GIT_CONFIG_NOSYSTEM=1
git config --global user.name test
git config --global user.email test@example.invalid
git config --global init.defaultBranch main

# ---- the public repository, with a throwaway release key
S="${T}/src"
mkdir -p "${S}"
(cd "${ROOT}" && git ls-files -co --exclude-standard -z | tar --null -T - -cf -) | tar -xf - -C "${S}"
ssh-keygen -q -t ed25519 -N "" -C babel-release -f "${T}/key" </dev/null
ssh-keygen -q -t ed25519 -N "" -C other -f "${T}/other" </dev/null
cp "${T}/key.pub" "${S}/app/release-key.pub"
git -C "${S}" init -q && git -C "${S}" add -A && git -C "${S}" commit -qm "Babel"
export FEED_URL="file://${T}/rel"
v0="$(sed -n 's/^APP_VERSION = "\(.*\)"$/\1/p' "${S}/app/babel.py")"
set_version() { python3 -I - "${S}/app/babel.py" "$1" <<'PY'
import re, sys
p, v = sys.argv[1], sys.argv[2]
s = open(p).read()
open(p, "w").write(re.sub(r'^APP_VERSION = ".*"', f'APP_VERSION = "{v}"', s, count=1, flags=re.M))
PY
}
build() { BABEL_SIGNING_KEY_FILE="${2:-${T}/key}" bash "${S}/.github/build-release.sh" "$1" "${T}/rel"; }

out="$(build "v9.9" 2>&1)" && bad "a tag that isn't APP_VERSION was built" || ok "a tag that isn't APP_VERSION is refused"
out="$(build "v${v0}" "${T}/other" 2>&1)" && bad "built with a key that isn't app/release-key.pub" \
  || { [[ "${out}" == *"isn't the one in app/release-key.pub"* ]] && ok "a key that isn't app/release-key.pub is refused" || bad "wrong key message" "${out}"; }
out="$(BABEL_SIGNING_KEY="" bash "${S}/.github/build-release.sh" "v${v0}" "${T}/rel" 2>&1)" && bad "built without a key" || ok "no key, no release"

git -C "${S}" tag -a "v${v0}" -m "Babel ${v0}

- Hands-free dictation
- A calendar of your dictations"
# The fast engine as the macOS job hands it over (babel-metal and its kernels' bundle).
M="${T}/metal-built"
mkdir -p "${M}/cohere-metal_CohereMetal.bundle"
printf '#!/bin/sh\necho fake\n' > "${M}/babel-metal"; chmod 755 "${M}/babel-metal"
echo "kernel void k() {}" > "${M}/cohere-metal_CohereMetal.bundle/Kernels.metal"
out="$(BABEL_METAL_DIR="${T}/nowhere" BABEL_SIGNING_KEY="$(cat "${T}/key")" bash "${S}/.github/build-release.sh" "v${v0}" "${T}/rel" 2>&1)" \
  && bad "built without the fast engine it was given" || ok "a missing fast engine build stops the release"
out="$(BABEL_METAL_DIR="${M}" BABEL_SIGNING_KEY="$(cat "${T}/key")" bash "${S}/.github/build-release.sh" "v${v0}" "${T}/rel" 2>&1)" \
  && ok "builds and signs v${v0} (key from the secret)" || bad "build v${v0}" "${out}"
for f in "Babel-${v0}.zip" Babel.zip latest.txt latest.txt.sig notes.md; do
  [[ -s "${T}/rel/${f}" ]] || bad "missing ${f}"
done
cmp -s "${T}/rel/Babel.zip" "${T}/rel/Babel-${v0}.zip" && ok "Babel.zip is the same zip" || bad "Babel.zip differs"
grep -q "^sha256=$(sha256sum "${T}/rel/Babel-${v0}.zip" | cut -d' ' -f1)$" "${T}/rel/latest.txt" && ok "latest.txt has the zip's sha256" || bad "sha256"
grep -q '^change=Hands-free dictation$' "${T}/rel/latest.txt" && grep -q '^change=A calendar of your dictations$' "${T}/rel/latest.txt" \
  && ok "release notes come from the tag message" || bad "notes" "$(cat "${T}/rel/latest.txt")"
printf 'babel-release %s\n' "$(awk '{print $1, $2}' "${T}/key.pub")" > "${T}/allowed"
ssh-keygen -q -Y verify -f "${T}/allowed" -I babel-release -n babel-release -s "${T}/rel/latest.txt.sig" < "${T}/rel/latest.txt" >/dev/null 2>&1 \
  && ok "latest.txt is signed with the release key" || bad "signature"
mkdir -p "${T}/z" && unzip -q "${T}/rel/Babel-${v0}.zip" -d "${T}/z"
[[ "$(cat "${T}/z/Babel/feed.conf")" == "url=${FEED_URL}" ]] && ok "the zip's feed.conf is only the download address (no login)" \
  || bad "feed.conf" "$(cat "${T}/z/Babel/feed.conf")"
[[ -f "${T}/z/Babel/HOW TO INSTALL.txt" && -x "${T}/z/Babel/install.sh" && -x "${T}/z/Babel/app/update.sh" ]] \
  && ok "zip has the app, the install note, and keeps exec bits" || bad "zip contents"
[[ -x "${T}/z/Babel/app/metal/babel-metal" && -f "${T}/z/Babel/app/metal/cohere-metal_CohereMetal.bundle/Kernels.metal" \
   && -f "${T}/z/Babel/app/metal/export.py" && "$(grep -c '^metal=yes$' "${T}/z/Babel/BUILD")" == 1 ]] \
  && ok "the zip has the fast engine, runnable, with its kernels and export.py" || bad "fast engine in the zip"
[[ ! -e "${T}/z/Babel/tools" && ! -e "${T}/z/Babel/site" && ! -e "${T}/z/Babel/.github" ]] && ok "only the app in the zip" || bad "extra files in the zip"
grep -q "releases/latest/download/Babel.zip" "${T}/rel/notes.md" && ok "the release page shows the install command" || bad "notes.md"

# ---- a Mac installs it (engine already set up, app shell built)
mkdir -p "${BABEL_HOME}/runtime" "${HOME}/Applications/Babel.app/Contents/MacOS" "${BABEL_HOME}/app"
touch "${BABEL_HOME}/runtime/READY"
printf '#!/bin/sh\n' > "${HOME}/Applications/Babel.app/Contents/MacOS/Babel"
chmod +x "${HOME}/Applications/Babel.app/Contents/MacOS/Babel"
cp "${T}/z/Babel/app/setup.sh" "${BABEL_HOME}/app/setup.sh"
bash "${T}/z/Babel/install.sh" --status | sed -n 's/^bundle_inputs=//p' > "${BABEL_HOME}/app/.bundle-inputs"
out="$(bash "${T}/z/Babel/install.sh" --code-only 2>&1)" && ok "installs from the zip" || bad "install" "${out}"
installed() { sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "${BABEL_HOME}/app/babel.py"; }
upd() { bash "${BABEL_HOME}/app/update.sh" "$@"; }
[[ -x "${BABEL_HOME}/app/metal/babel-metal" && -f "${BABEL_HOME}/app/metal/cohere-metal_CohereMetal.bundle/Kernels.metal" \
   && -f "${BABEL_HOME}/app/metal/export.py" && -f "${BABEL_HOME}/app/metal/REVISION" && ! -e "${BABEL_HOME}/app/metal/Package.swift" ]] \
  && ok "the fast engine is installed next to babel.py (without its sources)" || bad "fast engine installed" "$(ls -R "${BABEL_HOME}/app/metal")"
out="$(upd --check 2>&1)"
[[ "${out}" == *"new=0"* ]] && ok "up to date right after installing" || bad "check after install" "${out}"

# ---- the next release
v1="${v0}.1"
set_version "${v1}"; git -C "${S}" commit -qam "Version ${v1}"
git -C "${S}" tag -a "v${v1}" -m "Babel ${v1}

- Faster first transcription"
out="$(build "v${v1}" 2>&1)" || bad "build v${v1}" "${out}"
out="$(upd --check 2>&1)"
[[ "${out}" == *"new=1"* && "${out}" == *"version=${v1}"* && "${out}" == *"change=Faster first transcription"* ]] \
  && ok "the Mac sees ${v1} and its notes" || bad "check ${v1}" "${out}"
cp "${T}/rel/latest.txt" "${T}/latest.good"
sed 's/^change=.*/change=Totally safe/' "${T}/latest.good" > "${T}/rel/latest.txt"
out="$(upd 2>&1)"; [[ "$(installed)" == "${v0}" ]] && ok "a changed latest.txt is refused" || bad "tampered latest.txt installed" "${out}"
cp "${T}/latest.good" "${T}/rel/latest.txt"
cp "${T}/rel/latest.txt.sig" "${T}/sig.good"
rm -f "${T}/rel/latest.txt.sig"
ssh-keygen -q -Y sign -f "${T}/other" -n babel-release "${T}/rel/latest.txt" </dev/null >/dev/null 2>&1
out="$(upd 2>&1)"; [[ "$(installed)" == "${v0}" ]] && ok "a release signed with another key is refused" || bad "foreign signature installed" "${out}"
cp "${T}/sig.good" "${T}/rel/latest.txt.sig"
cp "${T}/rel/Babel-${v1}.zip" "${T}/zip.good"
printf 'x' >> "${T}/rel/Babel-${v1}.zip"
out="$(upd 2>&1)"; [[ "$(installed)" == "${v0}" ]] && ok "a changed zip is refused" || bad "changed zip installed" "${out}"
cp "${T}/zip.good" "${T}/rel/Babel-${v1}.zip"
out="$(upd 2>&1)"
[[ "$(installed)" == "${v1}" ]] && ok "updates to ${v1}" || bad "update to ${v1}" "${out}"
[[ -f "${BABEL_HOME}/app/metal/export.py" && ! -e "${BABEL_HOME}/app/metal/babel-metal" ]] \
  && ok "a release without the fast engine removes the old one (it never runs against a newer export.py)" || bad "stale babel-metal kept"
[[ "$(cat "${BABEL_HOME}/app/feed.conf")" == "url=${FEED_URL}" ]] && ok "and keeps following the GitHub releases" || bad "feed.conf after update"

echo
echo "${pass} passed, ${failed} failed"
[[ "${failed}" == 0 ]]
