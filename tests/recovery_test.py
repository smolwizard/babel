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
    import struct
    class Arr(list):
        size = property(len)
        def astype(self, *_): return self
        def tobytes(self): return struct.pack(f"<{len(self)}f", *self)
    np = types.ModuleType("numpy"); np.float32 = "float32"
    np.asarray = lambda a, dtype=None: a if isinstance(a, Arr) else Arr(a)
    np.frombuffer = lambda data, dtype=None: Arr(struct.unpack(f"<{len(data) // 4}f", data))
    np.zeros = lambda n, dtype=None: Arr([0.0] * n)
    np.full = lambda n, v, dtype=None: Arr([v] * n)
    np.concatenate = lambda xs: Arr([v for x in xs for v in x])
    np.any = lambda a: builtins.any(a)
    sys.modules["numpy"] = np
sd = types.ModuleType("sounddevice"); sd._terminate = sd._initialize = lambda: None
# the microphone; wedge["stop"] / wedge["open"]: Core Audio hangs stopping / opening a stream
wedge = {"stop": False, "open": False}
def _hang(key):
    while wedge[key]: time.sleep(0.02)
class IS:
    def __init__(s, *a, **k): _hang("open")
    def start(s): pass
    def stop(s): _hang("stop")
    def close(s): pass
sd.InputStream = IS; sys.modules["sounddevice"] = sd
# soundfile: a fake that remembers what was written (the real one needs libsndfile)
sf = types.ModuleType("soundfile"); SAVED = {}
def _write(path, data, rate, **k):
    SAVED[path] = (list(data), rate); open(path, "wb").write(b"fLaC" + b"\0" * 64)
sf.write = _write
sf.read = lambda path, **k: (SAVED[path][0], SAVED[path][1])
sys.modules["soundfile"] = sf
spec = importlib.util.spec_from_file_location("babel", os.path.join(ROOT, "app", "babel.py")); b = importlib.util.module_from_spec(spec)
sys.argv = ["x"]; spec.loader.exec_module(b)
b.play = lambda n: None
b.to_16k = lambda audio, sr: audio
mode = {"load": "ok", "run": "ok"}
ENGINES = []
class FakeEngine:
    def __init__(s): s.device = "mps"; s.loads = 0; ENGINES.append(s)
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
def until(d, cond, secs=3.0):
    """Run the watchdog until cond() holds (the worker is a thread: don't race it)."""
    end = time.time() + secs
    while time.time() < end and not cond(): d.watchdog(); time.sleep(0.02)
    return cond()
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
mode["load"] = "fail"; d.restart(reload=True); run(d, 0.3); ok(d.state == "error", "failed load shows error")
mode["load"] = "ok"; d.retry_at = time.time() - 1; run(d, 0.5); ok(d.state == "idle", "retries by itself after an error")
# 5 load hangs -> restart after limit
mode["load"] = "hang"; d.restart(reload=True); run(d, 0.2); mode["load"] = "ok"; d.loading_since -= 300; r = d.restarts; run(d, 0.5)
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
d.fn_down(); until(d, lambda: d.state == "recording")
d.recorder.chunks = [b.np.full(16000, 0.1, dtype=b.np.float32)]; d.recorder.started -= 1   # held 1 s
d.fn_up(); run(d, 0.5)
hist = b.HISTORY_FILE.read_text().splitlines()
n = sum(1 for l in hist if json.loads(l).get("text") == "a normal dictation")
ok(n == 1 and d.state == "idle" and d.stop_requested_at is None, f"normal dictation delivered once, idle again (got {n})")

# 9 a restart keeps a model that's fine (the worker got stuck elsewhere): ready at once
e0, n0 = d.engine, len(ENGINES)
d.restart(); run(d, 0.3)
ok(d.engine is e0 and len(ENGINES) == n0 and d.state == "idle", "restart keeps the loaded model")

def hist(text):
    return [json.loads(l) for l in b.HISTORY_FILE.read_text().splitlines() if json.loads(l).get("text") == text]
def unsaved():
    return sorted(b.UNSAVED_DIR.glob("*.f32")) if b.UNSAVED_DIR.is_dir() else []
b.Recorder.OPEN_SECONDS, b.Recorder.CLOSE_SECONDS = 0.6, 0.4

# 10 what you say is on disk while you speak, and gone once the text is saved
mode["text"] = "spooled to disk"
d.fn_down(); until(d, lambda: d.state == "recording")
d.recorder.chunks.append(b.np.full(16000, 0.2, dtype=b.np.float32)); d.recorder.started -= 1; run(d, 1.3)
f = unsaved()
ok(len(f) == 1 and f[0].stat().st_size == 16000 * 4, "the recording is written to disk while recording")
d.fn_up(); run(d, 0.5)
ok(len(hist("spooled to disk")) == 1 and not unsaved(), "delivered, and the file on disk is gone")

# 11 the bug: a long dictation, and Core Audio hangs stopping the microphone (and opening
#    a new one). Babel must not hang on "Recording" or "Restarting the speech model": the
#    text is delivered, and the next press says the mic isn't answering instead of freezing.
mode["text"] = "three minutes of talking"
r0 = d.restarts
d.fn_down(); until(d, lambda: d.state == "recording")
d.recorder.chunks = [b.np.full(16000, 0.1, dtype=b.np.float32) for _ in range(30)]
d.recorder.started -= 180
wedge["stop"] = True; wedge["open"] = True
d.fn_up(); t0 = time.time()
states = set()
while time.time() - t0 < 3:
    d.watchdog(); states.add(d.state); time.sleep(0.05)
ok(len(hist("three minutes of talking")) == 1, "the long dictation is delivered although the mic hangs stopping")
ok(d.state == "idle" and d.restarts == r0 and "loading" not in states, "no restart, never stuck on Restarting the speech model")
ok(d.audio_stale, "the audio system is reset before the next dictation")
d.fn_down(); until(d, lambda: d.mic_failures == 1)
ok(d.state == "idle" and d.mic_failures == 1 and not d.relaunch_wanted and d.restarts == r0,
   "a mic that won't open: idle again, not frozen")
d.fn_down(); until(d, lambda: d.relaunch_wanted)
ok(d.relaunch_wanted and d.restarts == r0, "twice: Babel asks to be started again (the audio system is wedged)")
wedge["stop"] = False; wedge["open"] = False; d.relaunch_wanted = False; d.mic_failures = 0; run(d, 0.3)

# 12 the transcription itself hangs: the recording is kept in the history, to transcribe again
mode["run"] = "hang"; mode["text"] = "after a hang"
d.fn_down(); until(d, lambda: d.state == "recording")
d.recorder.chunks = [b.np.full(16000, 0.1, dtype=b.np.float32)]; d.recorder.started -= 1
d.fn_up()
ok(until(d, lambda: d.state == "transcribing" and d.busy_since is not None), "transcribing (hangs)")
d.busy_since -= 1000; mode["run"] = "ok"; run(d, 0.8)
kept = [e for e in b.read_history() if e.get("failed")]
ok(d.state == "idle" and len(kept) == 1 and b.AUDIO.exists(kept[0]["audio"]) and not unsaved(),
   "hung transcription: a fresh model, and the recording is in the history")
d.transcribe_again(kept[0]["id"]); run(d, 0.5)
ok(b.find_entry(kept[0]["id"]).get("text") == "after a hang", "Transcribe fills it in")

# 13 Babel quit or crashed mid-dictation: the next start finds the recording and transcribes it
mode["text"] = "before the crash"
b.UNSAVED_DIR.mkdir(parents=True, exist_ok=True)
(b.UNSAVED_DIR / "crash1.f32").write_bytes(b.np.full(16000, 0.1, dtype=b.np.float32).tobytes())
(b.UNSAVED_DIR / "crash1.json").write_text(json.dumps({"id": "crash1", "ts": "2026-12-14 10:00:00", "rate": 16000, "app": "Notes"}))
d2 = b.Dictation(); run(d2, 1.0)
e = b.find_entry("crash1")
ok(e is not None and e.get("text") == "before the crash" and not e.get("failed") and not unsaved(),
   "a recording left by a crash is recovered and transcribed at the next start")

# 14 a restart that replaces the model closes the old one (the fast engine's babel-metal stops, it
#    may be stuck); one that keeps the model doesn't touch it
closed = []
e2 = d2.engine; e2.close = lambda: closed.append(e2)
d2.restart(); until(d2, lambda: d2.state == "idle")
ok(d2.engine is e2 and not closed, "a restart that keeps the model doesn't close it")
d2.restart(reload=True); until(d2, lambda: d2.state == "idle")
ok(d2.engine is not e2 and closed == [e2], "a restart that loads it again closes the old one")
d2.gen += 1; d2.q.put("ping")

print("all passed" if not failed else f"{len(failed)} failed")
sys.stdout.flush()
os._exit(1 if failed else 0)   # hung fake threads are daemons, but don't wait for them
