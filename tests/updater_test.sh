#!/bin/bash
# End-to-end test of the git updater (app/update.sh + install.sh --code-only), runnable
# on Linux or macOS. It builds a throwaway "GitHub" (a bare repo), a "Mac checkout" cloned
# from it and a fake ~/.babel, all inside one temp folder, with stubs for the macOS-only
# commands. Nothing outside the temp folder is touched.
#
#   bash tests/updater_test.sh
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/babel-updater-test.XXXXXX")"
trap 'rm -rf "${T}"' EXIT

pass=0
failed=0
ok() { pass=$((pass + 1)); echo "  ok   $1"; }
bad() { failed=$((failed + 1)); echo "  FAIL $1"; [[ -n "${2:-}" ]] && printf "%s\n" "$2" | sed 's/^/       /'; }

# ---- stubs for macOS commands
mkdir -p "${T}/stub" "${T}/home"
cat > "${T}/stub/uname" <<'EOF'
#!/bin/bash
if [[ "${1:-}" == "-m" ]]; then echo arm64; else exec /usr/bin/env -u PATH /bin/uname "$@" 2>/dev/null || echo Darwin; fi
EOF
printf '#!/bin/bash\necho 14.5\n' > "${T}/stub/sw_vers"
printf '#!/bin/bash\necho /Library/Developer/CommandLineTools\n' > "${T}/stub/xcode-select"
if ! command -v shasum >/dev/null 2>&1; then
  printf '#!/bin/bash\n[[ "$1" == "-a" ]] && shift 2\nexec sha256sum "$@"\n' > "${T}/stub/shasum"
fi
chmod +x "${T}/stub/"*
export PATH="${T}/stub:${PATH}"
export HOME="${T}/home"
export BABEL_HOME="${HOME}/.babel"
export GIT_CONFIG_GLOBAL="${T}/gitconfig" GIT_CONFIG_NOSYSTEM=1
git config --global user.name test
git config --global user.email test@example.invalid
git config --global init.defaultBranch main
git config --global advice.detachedHead false

# ---- "GitHub": a bare repo holding the current working tree as main
mkdir -p "${T}/seed"
(cd "${ROOT}" && git ls-files -co --exclude-standard -z | tar --null -T - -cf -) | tar -xf - -C "${T}/seed"
git -C "${T}/seed" init -q
git -C "${T}/seed" add -A
git -C "${T}/seed" commit -qm "Version under test"
git clone -q --bare "${T}/seed" "${T}/remote.git"
git -C "${T}/seed" remote add origin "${T}/remote.git"
git -C "${T}/seed" fetch -q origin
git -C "${T}/seed" branch -q -u origin/main

# ---- the Mac: a checkout and an existing install (engine set up, app shell built)
git clone -q "${T}/remote.git" "${T}/mac"
MAC="${T}/mac"
mkdir -p "${BABEL_HOME}/runtime" "${BABEL_HOME}/app" "${HOME}/Applications/Babel.app/Contents/MacOS"
touch "${BABEL_HOME}/runtime/READY"
printf '#!/bin/sh\n' > "${HOME}/Applications/Babel.app/Contents/MacOS/Babel"
chmod +x "${HOME}/Applications/Babel.app/Contents/MacOS/Babel"
cp "${MAC}/app/setup.sh" "${BABEL_HOME}/app/setup.sh"

status="$(bash "${MAC}/install.sh" --status)"
inputs="$(printf "%s\n" "${status}" | sed -n 's/^bundle_inputs=//p')"
[[ -n "${inputs}" ]] && ok "install.sh --status prints the bundle inputs" || bad "install.sh --status" "${status}"

out="$(bash "${MAC}/install.sh" --code-only)"; code=$?
[[ "${code}" == 3 && "${out}" == *"reason=app"* ]] && ok "no build stamp: --code-only asks for the full installer" \
  || bad "no build stamp should exit 3 reason=app (got ${code})" "${out}"
echo "${inputs}" > "${BABEL_HOME}/app/.bundle-inputs"   # as if install.sh had built this shell

upd() { bash "${BABEL_HOME}/app/update.sh" "$@"; }
push_change() {   # file, line to append, commit message
  printf "%s\n" "$2" >> "${T}/seed/$1"
  git -C "${T}/seed" commit -qam "$3"
  git -C "${T}/seed" push -q origin main
}

# The first update has to come from the checkout itself (update.sh isn't installed yet).
out="$(bash "${MAC}/install.sh" --code-only)"; code=$?
[[ "${code}" == 0 ]] && ok "first code-only install" || bad "first code-only install (exit ${code})" "${out}"
[[ "$(cat "${BABEL_HOME}/app/source-dir")" == "${MAC}" ]] && ok "source-dir points at the checkout" || bad "source-dir"
grep -q "^commit=$(git -C "${MAC}" rev-parse HEAD)$" "${BABEL_HOME}/app/BUILD" && ok "BUILD records the commit" \
  || bad "BUILD commit" "$(cat "${BABEL_HOME}/app/BUILD" 2>&1)"
[[ -x "${BABEL_HOME}/app/update.sh" ]] && ok "update.sh installed" || bad "update.sh installed"

out="$(upd --check)"; code=$?
[[ "${code}" == 0 && "${out}" == *"new=0"* ]] && ok "--check: up to date" || bad "--check up to date (exit ${code})" "${out}"

# 1. code-only change: installs in place
push_change app/babel.py "# change one" "Tweak the transcript toast"
out="$(upd --check)"
[[ "${out}" == *"new=1"* && "${out}" == *"change=Tweak the transcript toast"* ]] && ok "--check sees a new commit" \
  || bad "--check new commit" "${out}"
[[ "${out}" == *"version="[0-9]* ]] && ok "--check reports APP_VERSION" || bad "--check version" "${out}"
tail -n 1 "${BABEL_HOME}/app/babel.py" | grep -q "change one" && bad "installed too early"
out="$(upd --app)"; code=$?
[[ "${code}" == 0 ]] && ok "--app installs a code change" || bad "--app code change (exit ${code})" "${out}"
tail -n 1 "${BABEL_HOME}/app/babel.py" | grep -q "change one" && ok "new babel.py is installed" || bad "babel.py not updated"
out="$(upd --check)"
[[ "${out}" == *"new=0"* ]] && ok "--check: up to date after installing" || bad "up to date after install" "${out}"

# 2. engine change: needs the full installer, installs nothing
push_change app/setup.sh "# new package" "Add a package to the engine"
push_change app/babel.py "# change two" "Use the new package"
out="$(upd --check)"
[[ "${out}" == *"new=2"* ]] && ok "--check counts 2 commits" || bad "--check count" "${out}"
out="$(upd --app)"; code=$?
[[ "${code}" == 3 && "${out}" == *"reason=engine"* ]] && ok "setup.sh change asks for the full installer" \
  || bad "setup.sh change should exit 3 reason=engine (got ${code})" "${out}"
tail -n 1 "${BABEL_HOME}/app/babel.py" | grep -q "change two" && bad "babel.py installed despite exit 3" \
  || ok "nothing installed when the full installer is needed"
out="$(upd --check)"
[[ "${out}" == *"new=2"* ]] && ok "still shows the update afterwards" || bad "update still pending" "${out}"
cp "${MAC}/app/setup.sh" "${BABEL_HOME}/app/setup.sh"     # as if install.sh had run setup again
shasum -a 256 "${MAC}/app/setup.sh" | cut -d' ' -f1 > "${BABEL_HOME}/app/.setup-inputs"
out="$(upd --app)"; code=$?
[[ "${code}" == 0 ]] && tail -n 1 "${BABEL_HOME}/app/babel.py" | grep -q "change two" \
  && ok "installs once the engine is set up" || bad "install after engine setup (exit ${code})" "${out}"

# 3. app shell change
push_change app/launcher.m "// shell change" "Change the launcher"
out="$(upd --app)"; code=$?
[[ "${code}" == 3 && "${out}" == *"reason=app"* ]] && ok "launcher.m change asks for the full installer" \
  || bad "launcher change should exit 3 reason=app (got ${code})" "${out}"
git -C "${T}/seed" revert --no-edit HEAD >/dev/null && git -C "${T}/seed" push -q origin main

# 4. diverged checkout: refuses, changes nothing
printf "# local\n" >> "${MAC}/README.md"
git -C "${MAC}" commit -qam "Local experiment"
push_change app/babel.py "# change three" "Remote change"
before="$(git -C "${MAC}" rev-parse HEAD)"
out="$(upd --app)"; code=$?
[[ "${code}" == 1 && "${out}" == *"error="*"move forward"* ]] && ok "diverged checkout is refused" \
  || bad "diverged checkout should fail (got ${code})" "${out}"
[[ "$(git -C "${MAC}" rev-parse HEAD)" == "${before}" ]] && ok "diverged checkout left as it was" || bad "checkout moved"
git -C "${MAC}" reset -q --hard origin/main~1

# 5. no checkout recorded
out="$(BABEL_HOME="${T}/empty" bash "${MAC}/app/update.sh" --check)"; code=$?
[[ "${code}" == 1 && "${out}" == *"error="*"git checkout"* ]] && ok "no source-dir: clear error" || bad "no source-dir" "${out}"

echo
echo "${pass} passed, ${failed} failed"
[[ "${failed}" == 0 ]]
