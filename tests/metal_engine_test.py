#!/usr/bin/env python3
"""The fast engine without a Mac: Babel's side of the babel-metal pipe (against a stand-in that
speaks the same protocol), when Babel uses it and when it falls back on PyTorch, exporting its
model once in the background and switching over to it, keeping the GPU warm while you talk.
    python3 -I tests/metal_engine_test.py
What only a Mac can check: babel-metal itself (Swift, Metal 4) and the real export.
Needs numpy: without it, the test makes itself a small environment once (~/.cache).
"""
import os, sys, subprocess
try:
    import numpy  # noqa: F401
except ImportError:
    venv = os.path.join(os.path.expanduser("~"), ".cache", "babel-tests-venv")
    py = os.path.join(venv, "bin", "python")
    if os.environ.get("BABEL_TEST_VENV") or not (os.path.exists(py) or
            subprocess.call([sys.executable, "-m", "venv", venv]) == 0 and
            subprocess.call([py, "-m", "pip", "install", "-q", "numpy", "pyyaml"]) == 0):
        print("  FAIL numpy isn't available and couldn't be installed"); sys.exit(1)
    os.environ["BABEL_TEST_VENV"] = "1"
    os.execv(py, [py, "-I", os.path.abspath(__file__)] + sys.argv[1:])

import types, time, json, importlib.util, tempfile, stat, threading, shutil
from pathlib import Path
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = tempfile.mkdtemp(prefix="babel-metal.")
os.environ["BABEL_HOME"] = HOME
sd = types.ModuleType("sounddevice"); sd._terminate = sd._initialize = lambda: None
sd.InputStream = object
sd.query_devices = lambda *a, **k: []
sys.modules["sounddevice"] = sd
spec = importlib.util.spec_from_file_location("babel", os.path.join(ROOT, "app", "babel.py"))
b = importlib.util.module_from_spec(spec)
sys.argv = ["x"]; spec.loader.exec_module(b)

failed = []
def ok(c, m):
    print(("  ok   " if c else "  FAIL ") + m)
    if not c: failed.append(m)

def wait_for(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if cond(): return True
        time.sleep(0.02)
    return cond()

# A stand-in babel-metal: the same protocol, its answers say what it was sent.
T = Path(HOME) / "t"
METAL = T / "metal"; METAL.mkdir(parents=True)
LOG = T / "requests.log"
FAKE = METAL / "babel-metal"
FAKE.write_text(f"""#!{sys.executable}
import json, os, struct, sys
mode = os.environ.get("FAKE_METAL", "")
out, inp = sys.stdout, sys.stdin.buffer
def send(o): out.write(json.dumps(o) + "\\n"); out.flush()
def note(s): open({str(LOG)!r}, "a").write(s + "\\n")
note("start " + sys.argv[1])
if mode == "macos": send({{"error": "Cohere on Metal needs macOS 26", "code": "macos"}}); sys.exit(3)
if mode == "silent": sys.stdin.read(); sys.exit(0)
send({{"ready": True, "load_s": 0.1, "gpu": "Apple Test GPU", "profile": "apple9-compact"}})
while True:
    line = inp.readline()
    if not line: break
    req = json.loads(line)
    note(req["op"])
    if req["op"] == "warm": send({{"ok": True}}); continue
    if req["op"] == "quit": break
    n = req["n"]; raw = inp.read(4 * n)
    xs = struct.unpack("<%df" % n, raw)
    if mode == "crash": sys.exit(1)
    send({{"text": " heard %d %s %s first=%.2f last=%.2f " % (n, req["mode"], req["language"], xs[0] if n else 0, xs[-1] if n else 0), "ms": 1.0}})
""")
FAKE.chmod(FAKE.stat().st_mode | stat.S_IEXEC)
(METAL / "REVISION").write_text("03ee5b8c0597c8bd414875944ddacbac96985d58\n")
b.METAL_DIR = METAL
b.T2_MODEL_DIR.mkdir(parents=True, exist_ok=True)
(b.T2_MODEL_DIR / "REVISION").write_text("5c711e69110b7a9759876fe2e1ad4d831ab7bdc8\n")
(b.T2_MODEL_DIR / "model.safetensors").write_bytes(b"x")
b.apple_silicon = lambda: True
b.macos_major = lambda: 26
b.to_16k = lambda audio, sr: audio
b.log.handlers[:] = []

# ------------------------------------------------------------------ the pipe
print("the babel-metal pipe")
ok(b.f32le([0.5, -1.0]) == (b"\x00\x00\x00?\x00\x00\x80\xbf", 2), "samples go as little-endian float32 (lists)")
ok(b.f32le(np.array([0.5, -1.0], dtype=np.float64)) == (b"\x00\x00\x00?\x00\x00\x80\xbf", 2), "and numpy arrays of any type")
h = b.MetalHelper(FAKE, T / "model")
ok(h.info.get("gpu") == "Apple Test GPU" and h.alive(), "it starts and says which GPU it found")
audio = np.linspace(-0.5, 0.25, 48000).astype(np.float32)
ok(h.transcribe(audio, "verbatim", "de") == "heard 48000 verbatim de first=-0.50 last=0.25",
   "a recording, the transcript mode and the language reach it intact; the text comes back trimmed")
big = np.full(16000 * 120, 0.125, dtype=np.float32)   # two minutes: bigger than any pipe buffer
ok(h.transcribe(big) == "heard 1920000 clean auto first=0.12 last=0.12", "long recordings go through whole")
ok(h.transcribe([]) == "heard 0 clean auto first=0.00 last=0.00", "and an empty one doesn't break it")
ok(h.warm() is True, "warm-ups are answered")
h.lock.acquire()
ok(h.warm() is True and LOG.read_text().count("warm") == 1, "a warm-up is skipped while it's busy (never waits)")
h.lock.release()
h.close()
ok(wait_for(lambda: not h.alive()), "it quits when Babel closes the pipe")

os.environ["FAKE_METAL"] = "macos"
try:
    b.MetalHelper(FAKE, T / "model"); ok(False, "an old macOS is reported")
except b.MetalError as e:
    ok(e.code == "macos" and "macOS 26" in str(e), "an old macOS is reported with its reason")
os.environ["FAKE_METAL"] = "silent"
t0 = time.time()
try:
    b.MetalHelper(FAKE, T / "model", timeout=0.5); ok(False, "a silent start times out")
except b.MetalError as e:
    ok(e.code == "timeout" and time.time() - t0 < 5, "a start that never answers gives up (and isn't left running)")
os.environ["FAKE_METAL"] = "crash"
h = b.MetalHelper(FAKE, T / "model")
try:
    h.transcribe([0.1] * 10); ok(False, "a crash is noticed")
except b.MetalError as e:
    ok(e.code == "stopped", "a crash mid-transcription is noticed, not waited on forever")
h.close()
os.environ["FAKE_METAL"] = ""

# ------------------------------------------------------------------ when Babel uses it
print("when Babel uses it")
torch_loads = []
def fake_torch(self, kind):
    torch_loads.append(kind)
    self.model, self.device, self.kind = "torch-model", "mps", kind
    self._run = lambda audio, sr, language=None: "pytorch text"
b.Engine._load_torch = fake_torch
def why(): return b.metal_unavailable()
ok(why() == "", "everything there: usable")
b.CFG["fast_engine"] = False; ok("Settings" in why(), "not when it's switched off in Settings"); b.CFG["fast_engine"] = True
b.CFG["device"] = "cpu"; ok("processor" in why(), "not when the model is set to run on the processor"); b.CFG["device"] = "auto"
b.macos_major = lambda: 15; ok("macOS 26" in why(), "not before macOS 26"); b.macos_major = lambda: 26
b.apple_silicon = lambda: False; ok("Apple silicon" in why(), "not without Apple silicon"); b.apple_silicon = lambda: True
FAKE.rename(METAL / "gone"); ok("GitHub releases" in why(), "not in a copy without babel-metal (a git checkout)"); (METAL / "gone").rename(FAKE)
ok(b.metal_stamp() == "cohere-metal 03ee5b8c0597c8bd414875944ddacbac96985d58\nmodel 5c711e69110b7a9759876fe2e1ad4d831ab7bdc8\n",
   "the exported model is tied to the engine's commit and the model's revision")

# The export, with a stand-in export.py run by "the venv's python".
venv_py = Path(HOME) / "runtime" / "venv" / "bin" / "python"
venv_py.parent.mkdir(parents=True); venv_py.symlink_to(sys.executable)
EXPORT = METAL / "export.py"
EXPORT.write_text("""import os, sys, time, pathlib
a = sys.argv; out = pathlib.Path(a[a.index("--out") + 1]); model = a[a.index("--model-dir") + 1]
assert "--skip-alignment" in a and os.environ.get("HF_HUB_OFFLINE") == "1", "offline, dictation only"
time.sleep(float(os.environ.get("FAKE_EXPORT_SLEEP", "0")))
if os.environ.get("FAKE_EXPORT") == "fail": sys.exit("export broke")
out.mkdir(parents=True); (out / "weights.bin").write_bytes(b"w"); (out / "index.json").write_text(model)
print("wrote it")
""")
os.environ["FAKE_EXPORT_SLEEP"] = "0.5"
LOG.write_text("")
e = b.Engine()
e.load()
ok(torch_loads == ["transcribe2"] and e.device == "mps", "first start after the update: PyTorch, while its model is prepared")
ok(e.transcribe([0.1] * 5, 16000) == "pytorch text", "dictation works meanwhile")
ok(wait_for(lambda: e._pending is not None), "once the model is exported, babel-metal starts in the background")
ok(b.metal_model_ready() and (b.METAL_MODEL_DIR / "index.json").read_text() == str(b.T2_MODEL_DIR)
   and not list(Path(HOME).glob("model-metal.export*")), "the export reads Babel's own model and lands in place")
ok(e.transcribe([0.5, 0.5], 16000) == "heard 2 clean auto first=0.50 last=0.50" and e.device == "metal" and e.model is None,
   "the next dictation uses it, and PyTorch's copy is let go")
b.CFG["language"], b.CFG["transcript_mode"] = "fr", "verbatim"
ok(e.transcribe([0.5], 16000).startswith("heard 1 verbatim fr"), "language and filler-word settings apply")
b.CFG["language"] = "xx"
ok(" auto " in e.transcribe([0.5], 16000), "a language it doesn't know means: detect it")
ok(" de " in e.transcribe([0.5], 16000, "de"), "transcribe again in another language")
b.CFG["language"], b.CFG["transcript_mode"] = "auto", "clean"
helper = e.metal
e.close()
ok(wait_for(lambda: not helper.alive()) and e.metal is None, "a replaced engine stops its babel-metal")

torch_loads.clear(); LOG.write_text("")
e = b.Engine(); e.load()
ok(torch_loads == [] and e.device == "metal" and LOG.read_text().startswith("start " + str(b.METAL_MODEL_DIR)),
   "next start: straight to the fast engine, PyTorch isn't even loaded")
b.Engine.WARM_EVERY = 0.02
e.start_warming()
ok(wait_for(lambda: LOG.read_text().count("warm") >= 3), "while you talk it keeps the GPU warm")
e.transcribe([0.1], 16000)
n = LOG.read_text().count("warm"); time.sleep(0.2)
ok(e._warming is None and LOG.read_text().count("warm") <= n + 1, "and stops when the recording is transcribed")
os.environ["FAKE_METAL"] = "crash"
e.metal.close(); e.metal = b.MetalHelper(FAKE, b.METAL_MODEL_DIR)
ok(e.transcribe([0.1], 16000) == "pytorch text" and torch_loads == ["transcribe2"] and e.device == "mps",
   "if babel-metal fails mid-dictation, PyTorch takes over and the dictation still comes out")
ok("stopped working" in b.metal_unavailable(), "and the fast engine rests until Babel restarts")
e.close()
os.environ["FAKE_METAL"] = ""
b._metal_broken.clear()

os.environ["FAKE_METAL"] = "macos"
torch_loads.clear()
e = b.Engine(); e.load()
ok(torch_loads == ["transcribe2"] and e.device == "mps", "babel-metal refusing to start (old macOS): PyTorch")
e.close(); b._metal_broken.clear(); os.environ["FAKE_METAL"] = ""

torch_loads.clear()
b.CFG["model"] = "bark"; (b.MODEL_DIR).mkdir(parents=True, exist_ok=True); (b.MODEL_DIR / "model.bark").write_bytes(b"x")
e = b.Engine(); e.load()
ok(torch_loads == ["bark"] and e.metal is None, "Bark is chosen: no fast engine (it's Transcribe 2 only)")
b.CFG["model"] = "transcribe2"; e.close()

torch_loads.clear()
e = b.Engine(allow_metal=False); e.load()
ok(torch_loads == ["transcribe2"], "the installer's self-test checks the PyTorch engine (the fallback)")

# Leftovers of an export whose Babel is gone are cleared; a running Babel's are left alone.
dead = Path(HOME) / "model-metal.export-999999999"; dead.mkdir()
alive = Path(HOME) / f"model-metal.export-{os.getppid()}"; alive.mkdir()
shutil.rmtree(b.METAL_MODEL_DIR); b.start_metal_export().join()
ok(not dead.exists() and alive.exists() and b.metal_model_ready(),
   "an old export folder is cleared only when the Babel that made it has quit")
shutil.rmtree(alive)

# A failing export is remembered: not retried every start, but again with a new engine or model.
shutil.rmtree(b.METAL_MODEL_DIR)
os.environ["FAKE_EXPORT"] = "fail"; os.environ["FAKE_EXPORT_SLEEP"] = "0"
t = b.start_metal_export(); t.join()
ok(not b.metal_model_ready() and b.METAL_FAILED.read_text() == b.metal_stamp()
   and "export broke" in b.METAL_EXPORT_LOG.read_text(), "a failed export is logged and remembered")
ok(b.start_metal_export() is None, "and not tried again for the same engine and model")
(METAL / "REVISION").write_text("1111111111111111111111111111111111111111\n")
os.environ["FAKE_EXPORT"] = ""
t = b.start_metal_export()
ok(t is not None, "a new engine commit tries again")
t.join()
ok(b.metal_model_ready(), "and a new commit's model replaces the old one")

shutil.rmtree(HOME, ignore_errors=True)
print("all fast engine tests passed" if not failed else f"{len(failed)} failed")
sys.exit(1 if failed else 0)
