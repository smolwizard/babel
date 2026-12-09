#!/usr/bin/env python3
"""Babel recovers by itself when the speech engine hangs or breaks (e.g. after sleep).
Runs the real Dictation class with a fake model and microphone, no Mac needed:
    python3 -I tests/recovery_test.py
"""
import sys, types, time, os, importlib.util, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["BABEL_HOME"] = tempfile.mkdtemp(prefix="babel-recovery.")
try:
    import numpy  # noqa: F401
except ImportError:  # the little of numpy that babel.py needs on these paths
    import builtins
    class Arr(list):
        size = property(len)
        def astype(self, *_): return self
    np = types.ModuleType("numpy"); np.float32 = "float32"
    np.zeros = lambda n, dtype=None: Arr([0.0] * n)
    np.full = lambda n, v, dtype=None: Arr([v] * n)
    np.concatenate = lambda xs: Arr([v for x in xs for v in x])
    np.any = lambda a: builtins.any(a)
    sys.modules["numpy"] = np
sd = types.ModuleType("sounddevice"); sd._terminate = sd._initialize = lambda: None
class IS:
    def __init__(s, *a, **k): pass
    start = stop = close = lambda s: None
sd.InputStream = IS; sys.modules["sounddevice"] = sd
spec = importlib.util.spec_from_file_location("babel", os.path.join(ROOT, "app", "babel.py")); b = importlib.util.module_from_spec(spec)
sys.argv = ["x"]; spec.loader.exec_module(b)
b.play = lambda n: None
mode = {"load": "ok", "run": "ok"}
class FakeEngine:
    def __init__(s): s.device = "mps"; s.loads = 0
    close = start_warming = stop_warming = lambda s: None   # the fast engine's hooks
    def load(s):
        s.loads += 1
        if mode["load"] == "fail": raise RuntimeError("no GPU")
        if mode["load"] == "hang": time.sleep(999)
    def transcribe(s, a, sr):
        if mode["run"] == "fail": raise RuntimeError("MPS lost")
        if mode["run"] == "hang": time.sleep(999)
        return mode.get("text", "")
b.Engine = FakeEngine
def run(d, secs):
    end = time.time() + secs
    while time.time() < end: d.watchdog(); time.sleep(0.05)
failed = []
def ok(c, m):
    print(("  ok   " if c else "  FAIL ") + m)
    if not c: failed.append(m)
d = b.Dictation(); run(d, 0.5); ok(d.state == "idle", "loads and goes idle")
# 1 periodic ping answered
d.next_ping = 0; run(d, 0.5); ok(d.ping_sent is None and d.restarts == 0, "ping answered, no restart")
# 2 worker hung -> restart
mode["run"] = "hang"; d.on_wake(); d.next_ping = 0; d.wake_check = True; run(d, 0.3); d.ping_sent -= 100; mode["run"] = "ok"; run(d, 0.5)
ok(d.restarts == 1 and d.state == "idle", "hung health check -> fresh engine, idle again")
# 3 model broken after wake -> restart
mode["run"] = "fail"; d.on_wake(); d.next_ping = 0; run(d, 0.3); mode["run"] = "ok"; run(d, 0.5)
ok(d.restarts == 2 and d.state == "idle", "model broken after wake -> fresh engine")
# 4 load fails -> error -> retries by itself
mode["load"] = "fail"; d.restart(); run(d, 0.3); ok(d.state == "error", "failed load shows error")
mode["load"] = "ok"; d.retry_at = time.time() - 1; run(d, 0.5); ok(d.state == "idle", "retries by itself after an error")
# 5 load hangs -> restart after limit
mode["load"] = "hang"; d.restart(); run(d, 0.2); mode["load"] = "ok"; d.loading_since -= 300; r = d.restarts; run(d, 0.5)
ok(d.restarts == r + 1 and d.state == "idle", "hung load -> restarted")
# 6 timer gap -> wake check
d.last_watchdog -= 60; d.next_ping = time.time() + 999; d.watchdog(); ok(d.wake_check and d.next_ping <= time.time() + 3, "timer gap schedules a health check in 3 s")
d.next_ping = 0; d.watchdog(); ok(d.ping_sent is not None, "the check is sent"); run(d, 0.5); ok(d.ping_sent is None and d.state == "idle", "and it passes")

# 7 the shortcut is released but the mic hangs while stopping: the audio is rescued,
#   transcribed by a fresh engine, and typed once (not again when the old worker wakes up)
import json
mode["text"] = "hello from a stuck mic"
d.restart(); run(d, 0.4)
b.CFG["min_hold_seconds"] = 0.0
d.fn_down(); run(d, 0.3); ok(d.state == "recording", "recording while the shortcut is held")
rec = d.recorder
rec.chunks = [b.np.full(16000, 0.1, dtype=b.np.float32)]
release = {"go": False}
def stuck_stop():
    while not release["go"]: time.sleep(0.02)
    return b.np.concatenate(rec.chunks), rec.rate
rec.stop = stuck_stop
d.fn_up(); run(d, 0.3); ok(d.state == "recording", "mic hangs while stopping")
d.stop_requested_at -= 10; run(d, 1.0)
ok(d.state == "idle" and d.recorder is not rec, "rescued: fresh engine, not stuck on Listening")
release["go"] = True; run(d, 0.5)
hist = b.HISTORY_FILE.read_text().splitlines() if b.HISTORY_FILE.exists() else []
n = sum(1 for l in hist if json.loads(l).get("text") == "hello from a stuck mic")
ok(n == 1, f"the rescued words are delivered exactly once (got {n})")

# 8 a normal dictation still works: press, speak, release -> typed once, back to idle
mode["text"] = "a normal dictation"
d.fn_down(); run(d, 0.3)
d.recorder.chunks = [b.np.full(16000, 0.1, dtype=b.np.float32)]
d.fn_up(); run(d, 0.5)
hist = b.HISTORY_FILE.read_text().splitlines()
n = sum(1 for l in hist if json.loads(l).get("text") == "a normal dictation")
ok(n == 1 and d.state == "idle" and d.stop_requested_at is None, f"normal dictation delivered once, idle again (got {n})")
print("all passed" if not failed else f"{len(failed)} failed")
sys.stdout.flush()
os._exit(1 if failed else 0)   # hung fake threads are daemons, but don't wait for them
