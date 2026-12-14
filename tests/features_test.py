#!/usr/bin/env python3
"""Babel 3.5 features that run without a Mac: your words (Dictionary, Snippets, spoken
commands), the history store (ids, edit, delete, export), kept recordings, hands-free
dictation, Esc to cancel and "transcribe again".
    python3 -I tests/features_test.py
"""
import sys, types, time, os, json, importlib.util, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = tempfile.mkdtemp(prefix="babel-features.")
os.environ["BABEL_HOME"] = HOME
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
sd.InputStream = IS
sd.query_devices = lambda *a, **k: [{"name": "MacBook Pro Microphone", "max_input_channels": 1},
                                     {"name": "Speakers", "max_input_channels": 0},
                                     {"name": "AirPods", "max_input_channels": 1}]
sys.modules["sounddevice"] = sd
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
b.VolumeDucker._osa = staticmethod(lambda script: "50")
b.to_16k = lambda audio, sr: audio

failed = []
def ok(c, m):
    print(("  ok   " if c else "  FAIL ") + m)
    if not c: failed.append(m)

# ------------------------------------------------------------------ your words
print("your words")
cfg = {"dictionary": b.clean_word_list("dictionary", [
           {"heard": "babble", "write": "Babel"},
           {"heard": "chat gpt", "write": "ChatGPT"},
           {"heard": "lena sch midt", "write": "Lena Schmidt"},
           {"heard": "Pi Torch", "write": "PyTorch"},
           {"heard": "für", "write": "FÜR"},
           {"heard": "", "write": "x"}, {"heard": "BABBLE", "write": "dup"}, "junk"]),
       "snippets": b.clean_word_list("snippets", [
           {"say": "my address", "text": "Musterstraße 1\n12345 Musterstadt"},
           {"say": "sign off", "text": "Best,\nNew line Anna"}]),
       "spoken_commands": True}
aw = lambda t, c=cfg: b.apply_words(t, c)
ok(len(cfg["dictionary"]) == 5, "bad and duplicate dictionary entries are dropped")
ok(aw("I use babble every day.") == "I use Babel every day.", "dictionary: whole word, any case")
ok(aw("Babbles are not babble") == "Babbles are not Babel", "dictionary: not inside other words")
ok(aw("Ask Lena Sch Midt and chat-GPT.") == "Ask Lena Schmidt and ChatGPT.", "dictionary: phrases, spaces or hyphens")
ok(aw("pi torch is great") == "PyTorch is great", "dictionary: keeps the written form")
ok(aw("das ist für dich") == "das ist FÜR dich", "dictionary: umlauts are whole words")
ok(aw("My address.") == "Musterstraße 1\n12345 Musterstadt", "snippet: a dictation that is only the phrase becomes the snippet")
ok(aw("Send it to my address please") == "Send it to Musterstraße 1\n12345 Musterstadt please", "snippet: inside a sentence")
ok(aw("Thanks. Sign off") == "Thanks. Best,\nNew line Anna", "snippet text is not changed by commands")
ok(aw("Hi Anna, new line thanks for the file. New paragraph. See you") == "Hi Anna\nThanks for the file.\n\nSee you",
   "spoken commands: new line / new paragraph, punctuation tidied, next word capitalised")
ok(aw("Hallo Lena. Neue Zeile. Bis morgen, neuer Absatz Tschüss") == "Hallo Lena.\nBis morgen\n\nTschüss",
   "spoken commands in German")
ok(aw("a newline character") == "a\nCharacter", "spoken commands: 'newline' too")
ok(b.apply_words("Hi, new line there", dict(cfg, spoken_commands=False)) == "Hi, new line there", "spoken commands can be turned off")
ok(aw("") == "" and aw("plain text.") == "plain text.", "nothing to change: unchanged")

# ------------------------------------------------------------------ history store
print("history")
old = [{"ts": "2026-12-07T09:00:00+01:00", "text": "old one", "app": "Mail", "seconds": 2, "delivered": "type"},
       {"ts": "2026-12-07T09:00:00+01:00", "text": "old one", "app": "Mail", "seconds": 2, "delivered": "type"},
       {"ts": "2026-12-08T10:00:00+01:00", "text": "second day", "app": "Slack", "seconds": 3, "delivered": "popup"}]
b.HISTORY_FILE.write_text("".join(json.dumps(e) + "\n" for e in old) + "not json\n")
h = b.read_history()
ids = [e["id"] for e in h]
ok(len(h) == 3 and len(set(ids)) == 3, "old lines get ids, unique even for duplicates")
ok([e["id"] for e in b.read_history()] == ids, "ids of old lines are stable")
nid = b.save_history({"ts": "2026-12-08T11:30:00+01:00", "text": "new line here", "app": "Notes", "seconds": 4, "delivered": "type"})
ok(len(nid) == 12 and b.read_history()[-1]["id"] == nid, "new dictations get an id")
ok(b.edit_entry(ids[2], "Second day, fixed"), "edit a dictation")
e = b.find_entry(ids[2])
ok(e["text"] == "Second day, fixed" and e["raw"] == "second day" and e["edited"], "edit keeps the original in raw")
b.edit_entry(ids[2], "Second day, fixed again")
ok(b.find_entry(ids[2])["raw"] == "second day", "a second edit keeps the first original")
ok(not b.edit_entry(ids[2], "   "), "an empty edit is refused")
ok((b.APP_HOME / "history-before-edit.jsonl").exists(), "the first rewrite keeps a backup")
ok(not (b.APP_HOME / "history.jsonl.tmp").exists(), "no temp file left behind")
ok(b.find_entry(ids[2])["id"] == ids[2] and json.loads(b.HISTORY_FILE.read_text().splitlines()[0])["id"] == ids[0],
   "rewrites store the ids")
ok("raw" not in json.dumps(b.history_payload()), "the history views don't get raw")
md = b.export_text(b.read_history(), "md", "Test")
ok(md.startswith("# Test\n") and "## Monday 7 December 2026" in md and "- 10:00 · Slack · Second day, fixed again" in md,
   "export as Markdown, grouped by day")
txt = b.export_text(b.read_history(), "txt")
ok("Tuesday 8 December 2026\n=" in txt and "11:30 · Notes\nnew line here" in txt, "export as plain text")
out = tempfile.mkdtemp()
p1 = b.export_history("day:2026-12-07", "md", out); p2 = b.export_history("day:2026-12-07", "md", out)
ok(p1.name == "Babel export 2026-12-07.md" and p2.name == "Babel export 2026-12-07 (2).md" and "second day" not in p1.read_text().lower(),
   "export a day to a file, never overwriting")
ok(b.delete_entries(ids=[ids[0]]) == 1 and len(b.read_history()) == 3, "delete one dictation")
ok(b.delete_entries(day="2026-12-08") == 2 and [x["id"] for x in b.read_history()] == [ids[1]], "delete a whole day")
ok(b.update_entry(ids[1], alt="other", alt_lang="de") and b.find_entry(ids[1])["alt"] == "other", "store a second transcript")
b.update_entry(ids[1], alt=None); ok("alt" not in b.find_entry(ids[1]), "and remove it")

# ------------------------------------------------------------------ kept audio
print("kept audio")
st = b.AUDIO
ok(st.planned("abc").endswith("/abc.flac"), "recordings are planned under audio/YYYY-MM/")
rel = st.save("abc", b.np.full(16000, 0.1, dtype=b.np.float32), 16000)
ok(rel and st.exists(rel) and (b.AUDIO_DIR / rel).exists(), "a recording is kept")
ok(st.usage()["files"] == 1, "usage counts it")
ok(st.path("../../etc/passwd") is None, "paths can't leave the audio folder")
oldrel = st.save("old", b.np.full(160, 0.1, dtype=b.np.float32), 16000)
t = time.time() - 20 * 86400; os.utime(b.AUDIO_DIR / oldrel, (t, t))
ok(st.prune() == 1 and not st.exists(oldrel) and st.exists(rel), "recordings older than 14 days are deleted")
b.CFG["keep_audio_days"] = -1; os.utime(b.AUDIO_DIR / rel, (t, t))
ok(st.prune() == 0 and st.exists(rel), "'forever' keeps them")
b.CFG["keep_audio_days"] = 0
ok(st.planned("x") is None and st.save("x", [0.0], 16000) is None, "'off' keeps nothing new")
b.CFG["keep_audio_days"] = 14
st.delete_all(); ok(st.usage()["files"] == 0 and not any(b.AUDIO_DIR.iterdir()), "delete all recordings")
b.CFG["input_device"] = "AirPods"; ok(b.chosen_input_device() == (2, False), "a chosen microphone is found")
b.CFG["input_device"] = "Gone mic"; ok(b.chosen_input_device() == (None, True), "a missing one falls back to the default")
b.CFG["input_device"] = ""; ok(b.input_device_names() == ["MacBook Pro Microphone", "AirPods"], "only inputs are listed")

# ------------------------------------------------------------------ dictation: hands-free, Esc, words, audio, redo
print("dictation")
mode = {"text": "hello babble"}
class FakeEngine:
    def __init__(s): s.device = "mps"; s.langs = []
    close = start_warming = stop_warming = lambda s: None   # the fast engine's hooks
    def load(s): pass
    def transcribe(s, a, sr, language=None):
        s.langs.append(language)
        if mode.get("fail"): raise RuntimeError("MPS lost")
        return mode["text"] if language != "de" else "hallo babble"
b.Engine = FakeEngine
typed = []
b.insert_text = lambda t: typed.append(t)
b.frontmost_app = lambda: ("Notes", 42, "com.apple.Notes")
b.has_text_target = lambda pid: True
b.prepare_accessibility = lambda pid: None
b.CFG.update(dictionary=cfg["dictionary"], snippets=[], hands_free="double_tap", min_hold_seconds=0.3)
def run(d, secs):
    end = time.time() + secs
    while time.time() < end: d.watchdog(); time.sleep(0.02)
d = b.Dictation(); run(d, 0.3); ok(d.state == "idle", "ready")
L = b.HotkeyListener(d)
def speak(rec, seconds=1.0):
    rec.chunks = [b.np.full(int(16000 * seconds), 0.1, dtype=b.np.float32)]
def hist_texts(): return [e["text"] for e in b.read_history()]

# normal press, speak, release: dictionary applied, raw kept, audio kept
n0 = len(b.read_history())
L._press(); run(d, 0.15); speak(d.recorder); d.recorder.started -= 1; L._release(); run(d, 0.4)
last = b.read_history()[-1]
ok(typed[-1] == "hello Babel " and last["text"] == "hello Babel" and last["raw"] == "hello babble",
   "a dictation is typed with the dictionary applied; what was heard is kept")
ok(last.get("audio") and b.AUDIO.exists(last["audio"]), "its recording is kept")
ok(d.state == "idle" and not d.hands_free, "back to ready")

# double-tap -> hands-free; release doesn't stop; next press finishes
L._press(); run(d, 0.05); L._release(); run(d, 0.1)
ok(d.state == "idle" and len(b.read_history()) == n0 + 1, "a single tap types nothing")
L._press(); run(d, 0.05); L._release(); run(d, 0.15)
ok(d.hands_free and d.state == "recording", "a second tap within 0.35 s locks hands-free recording")
run(d, 0.3); ok(d.state == "recording", "it keeps recording with no key held")
speak(d.recorder, 2)
L._press(); run(d, 0.4); L._release(); run(d, 0.1)
ok(not d.hands_free and d.state == "idle" and len(b.read_history()) == n0 + 2, "the next press finishes it: typed once")
L._press(); run(d, 0.1); speak(d.recorder); d.recorder.started -= 1; L._release(); run(d, 0.4)
ok(len(b.read_history()) == n0 + 3, "after that, hold-to-talk works as before")

# slow taps don't lock
L._press(); run(d, 0.05); L._release(); time.sleep(0.5); L._press(); run(d, 0.05); L._release(); run(d, 0.2)
ok(not d.hands_free and d.state == "idle", "two taps far apart don't start hands-free")
b.CFG["hands_free"] = "off"
L._press(); run(d, 0.05); L._release(); L._press(); run(d, 0.05); L._release(); run(d, 0.2)
ok(not d.hands_free, "hands-free off: double-tap does nothing")
b.CFG["hands_free"] = "double_tap"

# Esc cancels (held and hands-free)
n = len(b.read_history()); k = len(typed)
L._press(); run(d, 0.15); speak(d.recorder); d.cancel("esc"); L.ignore_release = True; run(d, 0.2); L._release(); run(d, 0.2)
ok(d.state == "idle" and len(b.read_history()) == n and len(typed) == k and d.cancel_note == "Cancelled - nothing was typed",
   "Esc while holding: nothing typed or saved")
L._press(); run(d, 0.05); L._release(); L._press(); run(d, 0.05); L._release(); run(d, 0.15)
ok(d.hands_free, "hands-free again"); d.cancel("esc"); run(d, 0.2)
ok(d.state == "idle" and not d.hands_free and len(b.read_history()) == n, "Esc cancels hands-free too")

# long silence stops hands-free
L._press(); run(d, 0.05); L._release(); L._press(); run(d, 0.05); L._release(); run(d, 0.15)
speak(d.recorder); d.recorder.started -= 700; d.recorder.last_sound -= 700; run(d, 0.4)
ok(d.state == "idle" and not d.hands_free and len(b.read_history()) == n + 1, "10 minutes of silence finish a hands-free dictation")

# transcribe again in another language, keep it
eid = b.read_history()[-1]["id"]
d.transcribe_again(eid, "de"); run(d, 0.4)
e = b.find_entry(eid)
ok(e.get("alt") == "hallo Babel" and e.get("alt_lang") == "de" and d.engine.langs[-1] == "de",
   "transcribe again: the new text is stored beside the old one")
b.edit_entry(eid, e["alt"]); ok(b.find_entry(eid)["text"] == "hallo Babel", "and can be kept")

# a failed transcription keeps the recording; retry fills it in
mode["fail"] = True; n = len(b.read_history())
L._press(); run(d, 0.1); speak(d.recorder); d.recorder.started -= 1; L._release(); run(d, 0.4)
e = b.read_history()[-1]
ok(len(b.read_history()) == n + 1 and e.get("failed") and e["text"] == "" and b.AUDIO.exists(e["audio"]),
   "a failed transcription is saved with its recording")
mode["fail"] = False; run(d, 0.3)
d.transcribe_again(e["id"]); run(d, 0.4)
e2 = b.find_entry(e["id"])
ok(e2["text"] == "hello Babel" and not e2.get("failed"), "Retry transcribes it into the history")

# a redo asked for while recording waits until the dictation is done
L._press(); run(d, 0.1); d.transcribe_again(eid, "auto"); run(d, 0.1)
ok(d.state == "recording", "a redo doesn't interrupt recording")
speak(d.recorder); d.recorder.started -= 1; L._release(); run(d, 0.5)
ok(d.state == "idle" and d.engine.langs[-1] == "auto" and b.find_entry(eid).get("alt_lang") == "auto", "it runs afterwards")

# paste last types the newest dictation again
k = len(typed); d.paste_last(); time.sleep(0.2)
ok(len(typed) == k + 1 and typed[-1].strip() == b.read_history()[-1]["text"], "paste last types the last dictation")

print("all passed" if not failed else f"{len(failed)} FAILED")
sys.exit(1 if failed else 0)
