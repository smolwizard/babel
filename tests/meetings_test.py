#!/usr/bin/env python3
"""Meeting transcripts without a Mac: which apps count as calls, when Babel asks, cutting a
live track at pauses, removing the echo of the call from your mic, sorting speakers into
turns, checking the downloaded speaker model, and a whole meeting from first chunk to the
history entry (with speakers sorted afterwards).
    python3 -I tests/meetings_test.py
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

import types, time, json, queue, threading, hashlib, importlib.util, tempfile
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = tempfile.mkdtemp(prefix="babel-meetings.")
os.environ["BABEL_HOME"] = HOME
sd = types.ModuleType("sounddevice"); sd._terminate = sd._initialize = lambda: None
class IS:
    def __init__(s, *a, **k): pass
    start = stop = close = lambda s: None
sd.InputStream = IS
sd.query_devices = lambda *a, **k: [{"name": "MacBook Pro Microphone", "max_input_channels": 1}]
sys.modules["sounddevice"] = sd
# soundfile: files as numpy arrays in memory
sf = types.ModuleType("soundfile"); FILES = {}
class SoundFile:
    def __init__(s, path, mode="r", samplerate=16000, **k):
        s.path, s.pos = str(path), 0
        if mode == "w":
            FILES[s.path] = np.zeros(0, dtype=np.float32); open(s.path, "wb").write(b"fLaC")
        s.samplerate = samplerate
    def write(s, x): FILES[s.path] = np.concatenate([FILES[s.path], np.asarray(x, dtype=np.float32)])
    def seek(s, n): s.pos = n
    def read(s, n, **k): x = FILES[s.path][s.pos:s.pos + n]; s.pos += n; return x
    def close(s): pass
    def __enter__(s): return s
    def __exit__(s, *a): pass
sf.SoundFile = SoundFile
sys.modules["soundfile"] = sf
spec = importlib.util.spec_from_file_location("babel", os.path.join(ROOT, "app", "babel.py")); b = importlib.util.module_from_spec(spec)
sys.argv = ["x"]; spec.loader.exec_module(b)

failed = []
def ok(c, m):
    print(("  ok   " if c else "  FAIL ") + m)
    if not c: failed.append(m)

print("privacy")
ok(os.environ.get("PYANNOTE_METRICS_ENABLED") == "0", "pyannote's usage reporting is off before it can load")

print("which apps are calls")
cases = {("us.zoom.xos", "zoom.us"): "Zoom", ("us.zoom.CptHost", ""): "Zoom", ("com.google.Chrome.helper", ""): "Chrome",
         ("com.google.Chrome", ""): "Chrome", ("com.microsoft.teams2", ""): "Teams", ("com.apple.WebKit.GPU", ""): "Safari",
         ("", "avconferenced"): "FaceTime", ("com.spotify.client", "Spotify"): None, ("com.google.ChromeX", ""): None,
         ("com.tinyspeck.slackmacgap.helper", ""): "Slack", (None, None): None}
for (bid, name), want in cases.items():
    ok(b.meeting_app(bid, name) == want, f"{bid or name} -> {want}")

print("when Babel asks")
det = b.CallDetector()
ok(det.update(0, {"Zoom"}) == [], "a call app just took the mic: not yet")
ok(det.update(3.5, {"Zoom"}) == [("ask", "Zoom")], "it kept the mic for 3 s: ask")
ok(det.update(10, {"Zoom"}) == [], "asked once per call")
ok(det.update(12, {"Zoom"}, meeting_app="Zoom") == [], "transcribing: nothing to ask")
ok(det.update(20, set(), meeting_app="Zoom") == [], "Zoom let go of the mic: not over yet (muted?)")
ok(det.update(40, set(), meeting_app="Zoom") == [("ended", "Zoom")], "25 s without the mic: the call is over")
det2 = b.CallDetector()
det2.update(0, {"Teams"}); det2.update(4, {"Teams"})        # asked, "Not now"
det2.update(10, set()); ok(det2.update(20, {"Teams"}) == [] and det2.update(30, {"Teams"}) == [], "after Not now: not asked again in the same call")
det2.update(31, set()); det2.update(100, set())
det2.update(101, {"Teams"}); ok(det2.update(105, {"Teams"}) == [("ask", "Teams")], "a new call later: asked again")

print("cutting a live track")
sr = 16000
rng = np.random.default_rng(1)
talk = lambda s: (rng.standard_normal(int(s * sr)) * 0.1).astype(np.float32)
quiet = lambda s: np.zeros(int(s * sr), dtype=np.float32)
c = b.Chunker()
pieces = []
for block in [talk(6), quiet(1.0), talk(3)]:
    for i in range(0, len(block), 1600):        # 0.1 s at a time, like the microphone
        pieces += c.feed(block[i:i + 1600])
ok(len(pieces) == 1 and 6.7 <= pieces[0][1] <= 7.05, f"a pause after 6 s of talk ends a piece ({[p[:2] for p in pieces]})")
c2 = b.Chunker(); out = []
long_talk = talk(40)
for i in range(0, len(long_talk), 1600):
    out += c2.feed(long_talk[i:i + 1600])
ok(out and all(p[1] - p[0] <= 25.01 for p in out), "talking on and on: cut at 25 s at the latest")
rest = c2.flush()
allp = out + rest
ok(all(abs(allp[i][1] - allp[i + 1][0]) < 1e-6 for i in range(len(allp) - 1)) and abs(allp[-1][1] - 40) < 0.01,
   "pieces follow each other with no gap and add up to the whole track")
c3 = b.Chunker(); sp = talk(14); sp[int(11.0 * sr):int(11.4 * sr)] = 0.0
got = []
for blk in [sp, talk(4)]:
    for i in range(0, len(blk), 1600):
        got += c3.feed(blk[i:i + 1600])
ok(got and 10.9 <= got[0][1] <= 11.5, f"past 15 s it cuts at the quietest moment ({[p[:2] for p in got]})")
ok(not b.has_speech(quiet(2)) and b.has_speech(talk(1)), "silence isn't sent to the speech model")

print("echo and turns")
t = b.MeetingTurns()
t.add("others", 10, 20, "Design is done, the last two screens are in staging since yesterday.")
ok(not t.add("you", 11, 19, "design is done the last two screens are in staging since yesterday"), "your mic hearing the call is dropped")
ok(t.add("you", 21, 25, "Great, then we keep Friday."), "what you said is kept")
t2 = b.MeetingTurns()
t2.add("you", 30, 38, "QA found one bug in the export and I will fix it")
t2.add("others", 29, 39, "QA found one bug in the export, I'll fix it by Thursday.")
ok([x["s"] for x in t2.turns] == ["others"], "an echo transcribed before the call's own piece is removed when it arrives")
t3 = b.MeetingTurns()
t3.add("you", 0, 5, "Morning!"); t3.add("you", 5.5, 9, "Shall we start?"); t3.add("others", 10, 14, "Yes, let's.")
ok(len(t3.merged()) == 2 and t3.merged()[0]["x"] == "Morning! Shall we start?", "back-to-back turns of one speaker read as one")
ok(t3.text() == "You: Morning! Shall we start?\nOthers: Yes, let's.", "the transcript as text: speaker, then words")

print("speakers into turns")
segs = [(0.0, 4.0, "SPEAKER_01"), (4.5, 8.0, "SPEAKER_01"), (8.2, 8.4, "SPEAKER_00"), (9.0, 15.0, "SPEAKER_00"), (16, 86, "SPEAKER_02")]
p = b.speaker_segments(segs)
ok(p[0] == (0.0, 8.0, "S1"), f"neighbours of one speaker joined, first speaker is S1 ({p[0]})")
ok(not any(x[1] - x[0] < 0.4 for x in p), "slivers dropped")
ok([x[2] for x in p].count("S3") == 3 and all(x[1] - x[0] <= 28.01 for x in p), "a 70 s turn is cut into pieces the speech model can take")

print("the downloaded speaker model")
m = tempfile.mkdtemp()
files = {"embedding/pytorch_model.bin": b"E", "segmentation/pytorch_model.bin": b"S", "plda/plda.npz": b"P", "plda/xvec_transform.npz": b"X"}
for rel, data in files.items():
    os.makedirs(os.path.dirname(os.path.join(m, rel)), exist_ok=True); open(os.path.join(m, rel), "wb").write(data)
ok("isn't the expected file" in (b.check_speaker_model(m) or ""), "files that aren't Hugging Face's are refused")
b.SPEAKER_MODEL_FILES = {rel: hashlib.sha256(d).hexdigest() for rel, d in files.items()}
ok("config.yaml is missing" == b.check_speaker_model(m), "no config: refused")
good = "pipeline:\n  name: pyannote.audio.pipelines.SpeakerDiarization\n  params:\n    embedding: $model/embedding\n    segmentation: $model/segmentation\n    plda: $model/plda\n    clustering: VBxClustering\n"
open(os.path.join(m, "config.yaml"), "w").write(good)
ok(b.check_speaker_model(m) is None, "the right files and config: accepted")
open(os.path.join(m, "config.yaml"), "w").write(good.replace("pyannote.audio.pipelines.SpeakerDiarization", "os.system"))
ok("another pipeline" in (b.check_speaker_model(m) or ""), "a config naming other code is refused")
open(os.path.join(m, "config.yaml"), "w").write(good.replace("$model/plda", "/etc/plda"))
ok("outside" in (b.check_speaker_model(m) or ""), "a config pointing outside the model is refused")
open(os.path.join(m, "segmentation/pytorch_model.bin"), "wb").write(b"evil")
open(os.path.join(m, "config.yaml"), "w").write(good)
ok("isn't the expected file" in (b.check_speaker_model(m) or ""), "a changed model file is refused")

import tarfile, io
pinned_before = None
def make_tar(path, extra=None):
    with tarfile.open(path, "w:gz") as t:
        for rel, data in list(files.items()) + [("config.yaml", good.encode())] + list((extra or {}).items()):
            info = tarfile.TarInfo(rel); info.size = len(data); t.addfile(info, io.BytesIO(data))
tdir = tempfile.mkdtemp()
make_tar(os.path.join(tdir, "ok.tar.gz"))
b.SPEAKER_MODEL_URL = "file://" + os.path.join(tdir, "ok.tar.gz")
got = b.ensure_speaker_model()
ok(got == b.SPEAKER_MODEL_DIR and b.check_speaker_model(got) is None, "Babel's copy of the speaker model downloads and checks out")
ok(b.ensure_speaker_model() == b.SPEAKER_MODEL_DIR, "and isn't downloaded again")
import shutil as _sh; _sh.rmtree(b.SPEAKER_MODEL_DIR)
make_tar(os.path.join(tdir, "evil.tar.gz"), {"../outside.txt": b"x"})
b.SPEAKER_MODEL_URL = "file://" + os.path.join(tdir, "evil.tar.gz")
try:
    b.ensure_speaker_model(); ok(False, "a download with a path outside the model folder is refused")
except RuntimeError:
    ok(not b.SPEAKER_MODEL_DIR.exists() and not os.path.exists(os.path.join(HOME, "outside.txt")), "a download with a path outside the model folder is refused")
mirror = os.path.join(ROOT, "tools", "mirror-speaker-model.py")
if os.path.exists(mirror):   # the private repo's publishing tool reads the same pins
    ms = importlib.util.spec_from_file_location("mirror", mirror); mm = importlib.util.module_from_spec(ms); ms.loader.exec_module(mm)
    real = importlib.util.spec_from_file_location("b2", os.path.join(ROOT, "app", "babel.py"))
    src = open(os.path.join(ROOT, "app", "babel.py")).read()
    ok(len(mm.pinned()) == 4 and all(len(v) == 64 for v in mm.pinned().values()) and all(f'"{k}": "{v}"' in src for k, v in mm.pinned().items()),
       "the mirror tool checks the same files and sha256 as Babel")

print("a whole meeting")
class FakeDictation:
    def __init__(s): s.q = queue.Queue(); s.notes = queue.Queue(); s.history_version = 0
said = {"you": iter(["Morning! Shall we start with the launch checklist?", "Great, then we keep Friday."]),
        "others": iter(["Yes. Design is done, the screens are in staging.", "QA found one bug, fixed by Thursday."])}
d = FakeDictation()
b.CFG["meeting_speakers"] = True
b.CFG["keep_audio_days"] = 14
mt = b.Meeting("Zoom", d)
mt.dir.mkdir(parents=True)
mt.files = {k: SoundFile(str(mt.dir / f"{k}.flac"), "w") for k in ("you", "others")}
mt.started = time.time()
def feed(key, audio):
    for i in range(0, len(audio), 1600):
        mt.feed(key, audio[i:i + 1600])
feed("you", np.concatenate([talk(5), quiet(1)]))
feed("others", np.concatenate([quiet(6), talk(6), quiet(1)]))
feed("you", np.concatenate([quiet(13 - 6), talk(4), quiet(1)]))
jobs = []
while not d.q.empty(): jobs.append(d.q.get())
ok([j[2] for j in jobs] == ["you", "others", "you"] and all(j[0] == "meet" for j in jobs), f"pieces of both tracks go to the speech worker ({[j[2] for j in jobs]})")
ok(jobs[1][3] <= 6.0 and jobs[1][4] >= 12.0, f"the call's piece is placed at its time in the meeting ({jobs[1][3:5]})")
late = b.Meeting("Zoom", FakeDictation()); late.files = {}
late.started = time.time() - 5
late.feed("others", talk(1))
ok(3.8 <= late.chunkers["others"].start <= 4.1 and 4.8 * sr <= late.written["others"] <= 5.2 * sr,
   "a track that starts late is padded (1 s that arrives 5 s in began at 4 s), so both tracks line up")
for j in jobs:
    mt.add(j[2], j[3], j[4], next(said[j[2]])); mt.chunk_done()
live = mt.live()
ok(live["title"] == "Zoom call" and [x["s"] for x in live["turns"]] == ["you", "others", "you"], "the live view has the turns so far")
speaker_runs = []
b.Meeting._speakers = lambda self, path: speaker_runs.append(str(path))   # the speaker model runs on the Mac
mt.files_backup = mt.files
mt.stopping = True
mt.inbox.put(("end", None)); mt._pump()
h = b.read_history()
e = h[-1] if h else {}
ok(e.get("kind") == "meeting" and e.get("app") == "Zoom" and e.get("title") == "Zoom call", "saved as a meeting in the history")
ok(e.get("text", "").startswith("You: Morning! Shall we start") and "Others: Yes. Design is done" in e.get("text", ""), "its text says who said what (search finds it)")
ok(e.get("audio", "").endswith("-call.flac") and e.get("audio_mic", "").endswith("-you.flac"), "both tracks kept, like other recordings")
ok(e.get("speakers_state") == "pending" and speaker_runs and speaker_runs[0].endswith("-call.flac"), "speakers are sorted next, from the kept call track")
note = d.notes.get_nowait() if not d.notes.empty() else ""
ok("Zoom call saved" in note, f"it says so ({note})")
ok(not (b.MEETINGS_DIR / f"{mt.id}.json").exists(), "the running copy is gone once it's saved")

print("speakers after the call")
class FakeEngine:
    def __init__(s): s.device = "cpu"
    def load(s): pass
    def transcribe(s, a, sr, language=None): return {6: "Yes. Design is done, the screens are in staging.", 9: "QA found one bug, fixed by Thursday."}.get(int(round(len(a) / sr)), "hm")
b.Engine = FakeEngine
dd = b.Dictation.__new__(b.Dictation)
dd.engine = FakeEngine(); dd.gen = 1; dd.notes = queue.Queue(); dd.history_version = 0; dd.busy_since = None; dd.busy_limit = 60
call = b.AUDIO.path(e["audio"])
FILES[str(call)] = np.concatenate([quiet(6), talk(6), talk(9)])
workdir = tempfile.mkdtemp()
dd._meet_speakers(1, e["id"], str(call), [(6.0, 12.0, "S1"), (12.0, 21.0, "S2")], workdir)
e2 = b.find_entry(e["id"])
ok(e2["speakers_state"] == "done" and e2["speakers"] == {"you": "You", "S1": "Speaker 1", "S2": "Speaker 2"}, f"two speakers found ({e2.get('speakers')})")
ok([x["s"] for x in e2["turns"]] == ["you", "S1", "you", "S2"], f"their words in their turns, yours kept ({[x['s'] for x in e2['turns']]})")
ok("Speaker 2: QA found one bug" in e2["text"], "the text names them")
ok(not os.path.exists(workdir), "the work folder is cleaned up")

print("the worker keeps meeting work")
q = queue.Queue(); q.put("start"); q.put(("meet", None, "you", 0, 1, None)); q.put("ping")
dd.q = q
kept = []
while not q.empty():
    item = q.get_nowait()
    if isinstance(item, tuple) and item[0] in b.Dictation.KEEP_JOBS: kept.append(item)
ok(len(kept) == 1 and kept[0][0] == "meet", "restarting the worker carries meeting pieces over")

print("a crash mid-meeting")
b.MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
(b.MEETINGS_DIR / "abc.json").write_text(json.dumps({"id": "abc", "ts": b.now_ts(), "kind": "meeting", "app": "Teams",
    "title": "Teams call", "text": "You: hello", "turns": [{"s": "you", "t": 0, "e": 2, "x": "hello"}], "speakers": {"you": "You"}}))
ok(b.recover_meetings() == 1 and b.find_entry("abc")["recovered"] is True, "a meeting cut short by a crash is saved on the next start")

print("all passed" if not failed else f"{len(failed)} FAILED")
sys.exit(1 if failed else 0)
