"""Tests babel.py's Updater against a fake update.sh (no Mac, no network).

    python3 -I tests/updater_py_test.py
"""
import importlib.util
import os
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
home = Path(tempfile.mkdtemp(prefix="babel-pytest."))
os.environ["BABEL_HOME"] = str(home)
for name in ("numpy", "sounddevice"):          # Mac-only / heavy imports, unused here
    sys.modules[name] = types.ModuleType(name)

spec = importlib.util.spec_from_file_location("babel", ROOT / "app" / "babel.py")
babel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(babel)

failed = 0


def check(cond, what):
    global failed
    print(("  ok   " if cond else "  FAIL ") + what)
    failed += not cond


def fake_update_sh(check_out, check_code=0, app_out="", app_code=0):
    (home / "app").mkdir(parents=True, exist_ok=True)
    (home / "app" / "update.sh").write_text(f"""#!/bin/bash
if [[ "$1" == "--check" ]]; then printf '%b' '{check_out}'; exit {check_code}; fi
if [[ "$1" == "--app" ]]; then printf '%b' '{app_out}'; exit {app_code}; fi
exit 9
""")


def wait(up):
    for _ in range(200):
        if not up.busy:
            return
        time.sleep(0.02)
    raise SystemExit("updater never finished")


# no checkout recorded
fake_update_sh("")
up = babel.Updater()
check(not up.supported(), "unsupported without source-dir")
check(up.payload()["state"] == "unsupported", "payload says unsupported")
check(up.check() is False, "check() does nothing when unsupported")
check(babel.version_label() == babel.APP_VERSION, "version label without BUILD is the bare version")

(home / "app" / "source-dir").write_text("/somewhere/babel\n")
(home / "app" / "BUILD").write_text("commit=0123456789abcdef\nbranch=main\ndirty=0\n")
check(babel.version_label() == f"{babel.APP_VERSION} (0123456)", "version label shows the commit")
(home / "app" / "BUILD").write_text("commit=0123456789abcdef\nbranch=try-x\ndirty=1\n")
check("on try-x" in babel.version_label() and "local edits" in babel.version_label(),
      "version label shows branch and local edits")

# update available
fake_update_sh("branch=main\\nlatest=fedcba9876543210\\nnew=2\\nversion=3.4\\nchange=Faster start\\nchange=Fix toast\\n")
up = babel.Updater()
check(up.supported(), "supported with source-dir and update.sh")
up.check()
wait(up)
p = up.payload()
check(p["state"] == "available" and p["new"] == 2 and p["latest"] == "fedcba9", "check finds 2 new commits")
check(p["changes"] == ["Faster start", "Fix toast"] and p["latestVersion"] == "3.4", "changes and version parsed")
check(up.changed, "UI is told to refresh")

# install: code-only success -> restart
fake_update_sh("new=0\\n", app_out="ok\\n", app_code=0)
up.install()
wait(up)
check(up.restart_now, "successful install asks for a restart")

# install: needs the full installer
fake_update_sh("new=1\\n", app_out="reason=engine\\n", app_code=3)
up = babel.Updater()
up.install()
wait(up)
check(up.state == "terminal" and up.reason == "engine" and not up.restart_now, "exit 3 -> finish in Terminal")

# release install: feed.conf alone is an update source; Terminal opens the release's installer
(home / "app" / "source-dir").unlink()
check(not babel.Updater.supported(), "no source-dir, no feed: unsupported")
(home / "app" / "feed.conf").write_text("url=https://downloads.example.com\n")
check(babel.Updater.supported(), "feed.conf makes a release install updatable")
rel = home / "releases" / "3.4" / "Babel"
rel.mkdir(parents=True)
(rel / "install.sh").write_text("#!/bin/bash\n")
fake_update_sh("new=1\n", app_out=f"reason=app\ninstaller={rel}\n", app_code=3)
up = babel.Updater()
up.install()
wait(up)
check(up.state == "terminal" and up.installer == str(rel), "exit 3 remembers the release's installer folder")
opened = []
real_popen = babel.subprocess.Popen
babel.subprocess.Popen = lambda args, **kw: opened.append(args)
try:
    up.open_installer()
finally:
    babel.subprocess.Popen = real_popen
cmd = home / "update-babel.command"
check(opened and opened[0][-1] == str(cmd) and f"cd '{rel}'" in cmd.read_text(), "Terminal runs that folder's install.sh")
(home / "app" / "source-dir").write_text("/somewhere/babel\n")

# errors
fake_update_sh("error=Can\\x27t reach GitHub.\\n", check_code=1)
up = babel.Updater()
up.check(auto=True)
wait(up)
check(up.state == "error" and "reach GitHub" in up.error, "check error message is shown")
check(up.next_check - time.time() < babel.UPDATE_EVERY, "failed automatic check retries sooner")

# automatic checks follow the setting
fake_update_sh("new=0\\n")
up = babel.Updater()
babel.CFG["check_updates"] = False
up.tick(time.time() + 10 ** 6)
check(not up.busy and up.state == "idle", "no automatic check when switched off")
babel.CFG["check_updates"] = True
up.tick(time.time() + 10 ** 6)
wait(up)
check(up.state == "current", "automatic check runs when due")
check("check_updates" in babel.DEFAULTS, "check_updates has a default")

print(f"\n{'all passed' if not failed else f'{failed} failed'}")
sys.exit(1 if failed else 0)
