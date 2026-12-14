#!/bin/bash
# Quick checks that run anywhere (no Mac needed):
#   shell scripts parse, babel.py compiles, the JavaScript inside its HTML pages parses.
#   bash tests/static_checks.sh
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/babel-static.XXXXXX")"
trap 'rm -rf "${T}"' EXIT
failed=0

cd "${ROOT}" || exit 1
for f in install.sh uninstall.sh app/setup.sh app/update.sh tools/*.sh ops/*.sh tests/*.sh; do
  [[ -f "${ROOT}/${f}" ]] || continue   # the public copy has no tools/ or ops/
  if bash -n "${ROOT}/${f}"; then echo "  ok   bash -n ${f}"; else echo "  FAIL bash -n ${f}"; failed=1; fi
done

if python3 -I -c 'import sys, py_compile; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)' \
     "${ROOT}/app/babel.py" "${T}/babel.pyc"; then
  echo "  ok   babel.py compiles"
else
  echo "  FAIL babel.py compiles"; failed=1
fi

# The UI is HTML in Python strings: pull out each <script> and let node parse it.
if command -v node >/dev/null 2>&1; then
  python3 -I - "${ROOT}/app/babel.py" "${T}" <<'PY' || failed=1
import ast, re, sys
src, out = sys.argv[1], sys.argv[2]
tree = ast.parse(open(src, encoding="utf-8").read())
n = 0
for node in ast.walk(tree):
    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
        name = node.targets[0].id if isinstance(node.targets[0], ast.Name) else "?"
        for i, js in enumerate(re.findall(r"<script>(.*?)</script>", node.value.value, re.S)):
            n += 1
            open(f"{out}/{name}-{i}.js", "w", encoding="utf-8").write(js)
print(f"  ..   found {n} script blocks")
sys.exit(0 if n else 1)
PY
  for js in "${T}"/*.js; do
    [[ -f "${js}" ]] || continue
    if node --check "${js}" 2>"${T}/err"; then echo "  ok   js $(basename "${js}")"
    else echo "  FAIL js $(basename "${js}")"; sed 's/^/       /' "${T}/err"; failed=1; fi
  done
else
  echo "  skip js (node not installed)"
fi

# DEFAULTS and the Settings screen must agree, or a setting silently does nothing.
python3 -I - "${ROOT}/app/babel.py" <<'PY' || failed=1
import ast, re, sys
src = open(sys.argv[1], encoding="utf-8").read()
tree = ast.parse(src)
defaults = next(n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "DEFAULTS")
keys = {k.value for k in defaults.keys}
used = set(re.findall(r"\{k:'(\w+)'", src)) | set(re.findall(r"key: '(\w+)'", src))
missing = sorted(k for k in used - keys if not k.startswith("_"))
if missing:
    print("  FAIL settings without a default:", ", ".join(missing)); sys.exit(1)
print("  ok   every setting on screen has a default")
PY

# The fast engine: babel-metal (Package.swift) and the export.py next to it must come from the
# same cohere-metal commit, or Babel could export a model the program can't read.
pinned="$(grep -o 'revision: "[0-9a-f]*"' "${ROOT}/app/metal/Package.swift" | cut -d'"' -f2)"
if [[ -n "${pinned}" && "${pinned}" == "$(cat "${ROOT}/app/metal/REVISION")" && "${#pinned}" == 40 ]]; then
  echo "  ok   app/metal pins one cohere-metal commit"
else
  echo "  FAIL app/metal/Package.swift and app/metal/REVISION pin different commits"; failed=1
fi
if python3 -I -c 'import sys, py_compile; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)' \
     "${ROOT}/app/metal/export.py" "${T}/export.pyc"; then
  echo "  ok   app/metal/export.py compiles"
else
  echo "  FAIL app/metal/export.py compiles"; failed=1
fi
# A Mac that never came ("not acquired") reaches the jobs after it as a failure, not a cancel: the
# fallback build must go by what the build said (its outputs), or it's skipped (3.10 shipped without
# the fast engine that way).
wf="${ROOT}/.github/workflows/metal-engine.yml"
if grep -q "result == 'cancelled'" "${wf}"; then
  echo "  FAIL metal-engine.yml decides on a cancelled job (a Mac that never came counts as failed)"; failed=1
elif grep -q "needs.arm.outputs.built != 'yes' && needs.arm.outputs.failed != 'yes'" "${wf}"; then
  echo "  ok   the fast engine's fallback build runs when the first Mac built nothing"
else
  echo "  FAIL metal-engine.yml: no fallback build when the first Mac built nothing"; failed=1
fi

[[ "${failed}" == 0 ]] && echo "all static checks passed"
exit "${failed}"
