#!/usr/bin/env python3
"""Babel on a real Mac: a 3-minute dictation, and Core Audio hangs when the mic is stopped.

    python mac_long_dictation.py <babel.py> <BABEL_HOME> <speech.wav> <label>
    (with Babel's own Python; speech.wav: 16 kHz mono, e.g. from mac_prep_speech.py)

Runs Babel's own Dictation class with the real model, numpy, soundfile and history. Only the
microphone is a stand-in (this Mac has none): it plays the speech file in 512-sample blocks.
When you "let go", stopping it hangs, and so does opening a new one - a wedged Core Audio.
The app's timer is imitated: watchdog() ten times a second.
"""
import importlib.util
import json
import os
import sys
import threading
import time

MOD, HOME, WAV, LABEL = sys.argv[1:5]
os.environ["BABEL_HOME"] = HOME
import numpy as np            # noqa: E402
import sounddevice as sd      # noqa: E402
import soundfile as sf        # noqa: E402

speech, sr = sf.read(WAV, dtype="float32", always_2d=False)
assert sr == 16000, sr
SPEED = float(os.environ.get("SPEED", "4"))     # the speech plays this many times faster
WAIT = float(os.environ.get("WAIT", "420"))     # how long to wait for the text after letting go
wedge = {"stop": False, "open": False}


class Mic:
    """Stands in for sounddevice.InputStream."""

    def __init__(self, samplerate=16000, channels=1, device=None, dtype="float32", callback=None, **k):
        while wedge["open"]:
            time.sleep(0.05)
        self.cb, self.on, self.pos = callback, False, 0

    def start(self):
        self.on = True
        threading.Thread(target=self._feed, daemon=True).start()

    def _feed(self):
        t0, n = time.time(), 0
        while self.on:
            c = speech[self.pos:self.pos + 512]
            if len(c) < 512:
                c = np.concatenate([c, np.zeros(512 - len(c), np.float32)])
            self.pos += 512
            n += 1
            if self.cb:
                self.cb(c.reshape(-1, 1), 512, None, None)
            d = t0 + n * 512 / 16000 / SPEED - time.time()
            if d > 0:
                time.sleep(d)

    def stop(self):
        self.on = False
        while wedge["stop"]:          # Core Audio doesn't return
            time.sleep(0.05)

    def close(self):
        pass


sd.InputStream = Mic
spec = importlib.util.spec_from_file_location("babel", MOD)
b = importlib.util.module_from_spec(spec)
sys.argv = ["babel"]
spec.loader.exec_module(b)
b.play = lambda name: None
b.frontmost_app = lambda: ("Notes", 4242, "com.apple.Notes")
b.prepare_accessibility = lambda pid: None
b.CFG.update(delivery="popup", keep_audio_days=14, duck_volume=False)

T0 = time.time()


def say(msg):
    print(f"[{LABEL} {time.time() - T0:6.1f}s] {msg}", flush=True)


d = None
last = None


def tick(secs, until=None):
    """The app's timer: watchdog() every 0.1 s; prints what you'd see."""
    global last
    end = time.time() + secs
    while time.time() < end:
        d.watchdog()
        cur = (d.state, d.status)
        if cur != last:
            say(f"state={d.state} · {d.status}")
            last = cur
        while not d.notes.empty():
            say("NOTE  " + d.notes.get_nowait())
        while not d.toasts.empty():
            t = d.toasts.get_nowait()
            say(f"TOAST {len(t.split())} words: {t[:150]}…")
        if until and until():
            return True
        time.sleep(0.1)
    return bool(until and until())


def texts():
    return [e for e in b.read_history() if e.get("text")]


def unsaved():
    u = getattr(b, "UNSAVED_DIR", None)
    return sorted(u.glob("*.f32")) if u is not None and u.is_dir() else []


d = b.Dictation()
say(f"Babel {b.APP_VERSION}: loading the model")
tick(600, lambda: d.state == "idle")
say(f"model ready on {d.engine.device}")
secs = len(speech) / 16000

d.fn_down()
tick(10, lambda: d.state == "recording")
say(f"holding the key: {secs:.0f}s of speech (played {SPEED:g}x fast)")
tick(secs / SPEED / 2)
f = unsaved()
say("halfway: on disk " + (f"{f[0].name}, {f[0].stat().st_size / 64000:.0f}s of audio" if f else "nothing (only in memory)"))
tick(secs / SPEED / 2 + 0.3)

say("LET GO - and Core Audio hangs stopping the microphone (and opening a new one)")
wedge["stop"] = wedge["open"] = True
released = time.time()
d.fn_up()
got = tick(WAIT, lambda: bool(texts()))
if got:
    e = texts()[-1]
    say(f"RESULT: delivered {time.time() - released:.0f}s after letting go, {len(e['text'].split())} words, "
        f"{e.get('seconds')}s of audio, restarts={d.restarts}")
    say(f"text starts: {e['text'][:300]}")
    say(f"recording kept: {bool(e.get('audio')) and b.AUDIO.exists(e['audio'])}; left on disk unsaved: {len(unsaved())}")
else:
    hist = b.read_history()
    say(f"RESULT: NOTHING delivered {WAIT:.0f}s after letting go. state={d.state} · {d.status} · "
        f"restarts={d.restarts} · history entries={len(hist)} · on disk unsaved={len(unsaved())}")
    sys.stdout.flush()
    os._exit(1)

if hasattr(d, "mic_failures"):
    say("press again while Core Audio is still wedged")
    d.fn_down()
    tick(12, lambda: d.mic_failures >= 1 and d.state == "idle")
    say(f"-> state={d.state}, mic_failures={d.mic_failures}")
    d.fn_down()
    tick(12, lambda: d.relaunch_wanted)
    say(f"-> twice: relaunch_wanted={d.relaunch_wanted} (the app restarts itself when idle)")
    wedge["stop"] = wedge["open"] = False
    d.relaunch_wanted, d.mic_failures = False, 0

    say("Transcribe again on that dictation")
    t1 = time.time()
    d.transcribe_again(e["id"])
    tick(WAIT, lambda: (b.find_entry(e["id"]) or {}).get("alt") is not None and d.state == "idle")
    alt = (b.find_entry(e["id"]) or {}).get("alt")
    say(f"RESULT: transcribed again in {time.time() - t1:.0f}s: {len((alt or '').split())} words "
        f"({'same text' if alt == e['text'] else 'differs'})")

    say("Babel 'crashes' mid-dictation: a 30-second recording is left on disk; next start")
    d.gen += 1
    d.q.put("ping")
    d.engine = None
    b.UNSAVED_DIR.mkdir(parents=True, exist_ok=True)
    (b.UNSAVED_DIR / "crash0001.f32").write_bytes(speech[16000 * 60:16000 * 90].astype(np.float32).tobytes())
    (b.UNSAVED_DIR / "crash0001.json").write_text(json.dumps(
        {"id": "crash0001", "ts": b.now_ts(), "rate": 16000, "app": "Mail", "bundle": "com.apple.mail"}))
    t1 = time.time()
    d = b.Dictation()
    last = None
    tick(WAIT, lambda: (b.find_entry("crash0001") or {}).get("text"))
    c = b.find_entry("crash0001") or {}
    say(f"RESULT: recovered after the restart in {time.time() - t1:.0f}s: {len((c.get('text') or '').split())} words, "
        f"failed={bool(c.get('failed'))}, left on disk unsaved: {len(unsaved())}")
    say(f"text starts: {(c.get('text') or '')[:200]}")
sys.stdout.flush()
os._exit(0)
