#!/usr/bin/env python3
"""
Babel - hold your shortcut (fn by default), speak, release. Your words are typed wherever the
cursor is. If no text field is focused, a glass toast shows the transcript
with a Copy button. Every transcript is saved; click the menu bar icon to see
your history. Runs Cohere Transcribe 2 Nano (or Underdog Bark 3.0) fully on your Mac.
"""
import copy
import datetime as dt
import gc
import hashlib
import json
import logging
import os
import queue
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

APP_NAME = "Babel"
APP_VERSION = "3.10.1"
BUNDLE_ID = "com.local.babel"
APP_HOME = Path(os.environ.get("BABEL_HOME", Path.home() / ".babel"))
MODEL_DIR = APP_HOME / "model"                  # Underdog Bark 3.0
T2_MODEL_DIR = APP_HOME / "model-transcribe2"   # Cohere Transcribe 2 Nano
METAL_DIR = Path(__file__).resolve().parent / "metal"  # the fast engine (babel-metal), from the release
METAL_MODEL_DIR = APP_HOME / "model-metal"     # Transcribe 2 Nano exported for it, made on this Mac
LOG_FILE = APP_HOME / "babel.log"
CONFIG_FILE = APP_HOME / "config.json"
HISTORY_FILE = APP_HOME / "history.jsonl"
AUDIO_DIR = APP_HOME / "audio"                  # recordings kept for replay / transcribe again
UNSAVED_DIR = AUDIO_DIR / "unsaved"             # a dictation while you speak, until its text is saved
MEETINGS_DIR = APP_HOME / "meetings"            # a meeting while it runs (recovered after a crash)
SPEAKER_MODEL_DIR = APP_HOME / "model-speakers"  # pyannote community-1, downloaded on first use
TIMELINE_HTML = APP_HOME / "timeline.html"
DEFAULT_BUNDLE = Path("/Applications") / f"{APP_NAME}.app"

DEFAULTS = {
    "model": "transcribe2",      # transcribe2: Cohere Transcribe 2 Nano | bark: Underdog Bark 3.0
    "language": "auto",          # Transcribe 2 only: auto (detects it) or a code like "en", "de"
    "transcript_mode": "clean",  # Transcribe 2 only: clean (drops "uh", repeats) | verbatim
    "device": "auto",            # auto (Apple GPU, falls back to CPU) | mps | cpu
    "fast_engine": True,         # Transcribe 2 on Metal kernels (macOS 26+), PyTorch when it can't
    "delivery": "auto",          # auto: type into the text field, toast if none | type | popup
    "insert_method": "type",     # type: types the text (no clipboard, no menu flash) | paste: Cmd+V
    "min_hold_seconds": 0.3,     # shorter fn taps are ignored
    "trailing_space": True,      # add a space after each dictation
    "sounds": True,              # click when recording starts/stops
    "show_hud": True,            # "Listening…" pill at the top of the screen
    "show_in_dock": True,        # Dock icon that opens the history window
    "toast_seconds": 10,         # how long the "nowhere to type" toast stays
    "restore_clipboard": True,   # paste method only: put your clipboard back
    "hotkey": {"kind": "mod", "code": 63},   # key you hold to dictate (63 = fn)
    "check_updates": True,       # look for a new version a few times a day (installs only when asked)
    "dictionary": [],            # [{"heard": "babble", "write": "Babel", "added": "2026-12-09", "learned": false}]
    "snippets": [],              # [{"say": "my address", "text": "Musterstraße 1…"}]
    "spoken_commands": True,     # "new line" / "neue Zeile", "new paragraph" / "neuer Absatz"
    "hands_free": "double_tap",  # double_tap: tap the shortcut twice | chord: shortcut + Space | off
    "paste_last": "ctrl_alt_v",  # shortcut that types your last dictation again (see PASTE_LAST), or off
    "keep_audio_days": 14,       # keep each recording this many days (0 = don't keep, -1 = forever)
    "input_device": "",          # microphone by name; empty = the Mac's default
    "duck_volume": False,        # turn the Mac's volume down while you dictate
    "meeting_ask": True,         # offer to transcribe when a call app starts using the microphone
    "meeting_speakers": True,    # after a meeting, tell the other speakers apart (speaker model)
}

APP_HOME.mkdir(parents=True, exist_ok=True)
# pyannote (the speaker model's library) reports usage to its makers unless told not to.
# Babel keeps everything on the Mac, so it's off before pyannote can ever be imported.
os.environ["PYANNOTE_METRICS_ENABLED"] = "0"
logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("bark")

# Safety net: make sure the venv's packages are importable even if Python was
# started without detecting the venv.
_venv_sp = APP_HOME / "runtime" / "venv" / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"
if _venv_sp.is_dir() and str(_venv_sp) not in sys.path:
    import site
    site.addsitedir(str(_venv_sp))


# --------------------------------------------------------------------------- hotkey
# Modifier keys that can be held on their own: keycode -> (name, short name, device flag)
MOD_KEYS = {
    63: ("fn (🌐)", "fn", 0x800000),
    61: ("Right ⌥ Option", "Right Option", 0x40),
    58: ("Left ⌥ Option", "Left Option", 0x20),
    54: ("Right ⌘ Command", "Right Command", 0x10),
    55: ("Left ⌘ Command", "Left Command", 0x08),
    62: ("Right ⌃ Control", "Right Control", 0x2000),
    59: ("Left ⌃ Control", "Left Control", 0x01),
    60: ("Right ⇧ Shift", "Right Shift", 0x04),
    56: ("Left ⇧ Shift", "Left Shift", 0x02),
}
PRESET_MODS = [63, 61, 54, 62, 59, 60]
MOD_CMD, MOD_SHIFT, MOD_CTRL, MOD_ALT = 0x100000, 0x20000, 0x40000, 0x80000
GENERIC_MODS = MOD_CMD | MOD_SHIFT | MOD_CTRL | MOD_ALT
FKEYS = {122: "F1", 120: "F2", 99: "F3", 118: "F4", 96: "F5", 97: "F6", 98: "F7", 100: "F8",
         101: "F9", 109: "F10", 103: "F11", 111: "F12", 105: "F13", 107: "F14", 113: "F15",
         106: "F16", 64: "F17", 79: "F18", 80: "F19", 90: "F20"}
SPECIAL_KEYS = {49: "Space", 36: "Return", 48: "Tab", 51: "Delete", 53: "Esc", 117: "⌦",
                123: "←", 124: "→", 125: "↓", 126: "↑", 115: "Home", 119: "End",
                116: "Page Up", 121: "Page Down", 50: "§", 10: "^"}
ESC_KEYCODE = 53
SPACE_KEYCODE = 49
# "Paste last dictation" shortcuts (Settings: paste_last), all with V
PASTE_LAST = {"ctrl_alt_v": MOD_CTRL | MOD_ALT, "ctrl_cmd_v": MOD_CTRL | MOD_CMD, "ctrl_shift_v": MOD_CTRL | MOD_SHIFT}


def valid_hotkey(hk):
    if not isinstance(hk, dict):
        return False
    if hk.get("kind") == "mod":
        return hk.get("code") in MOD_KEYS
    if hk.get("kind") == "key":
        return isinstance(hk.get("code"), int) and isinstance(hk.get("mods", 0), int)
    return False


def mods_label(mods):
    return "".join(sym for bit, sym in ((MOD_CTRL, "⌃"), (MOD_ALT, "⌥"), (MOD_SHIFT, "⇧"), (MOD_CMD, "⌘"))
                   if mods & bit)


def hotkey_name(hk=None, short=False):
    hk = hk or CFG["hotkey"]
    if hk["kind"] == "mod":
        name, short_name, _ = MOD_KEYS[hk["code"]]
        return short_name if short else name
    return hk.get("name") or f"Key {hk['code']}"


def hotkey_problem(hk):
    """Reason a recorded key can't be used, or None."""
    code, mods = hk["code"], hk.get("mods", 0)
    if code in FKEYS:
        return None
    if mods == 0:
        return "That key types something. Pick an F-key, a single modifier like Right Option, or a combination like ⌥Space."
    if mods == MOD_SHIFT:
        return "Shift plus a key types a character. Add ⌥, ⌃ or ⌘, or pick another key."
    return None


# --------------------------------------------------------------------------- your words
# Transcribe 2 Nano can't be given a word list, so names and terms are fixed after
# transcription: the Dictionary ("heard" -> "write"), Snippets (say a phrase, get a text)
# and spoken commands ("new line"). One pure function, apply_words(), does all of it.
WORD_LIST_FIELDS = {"dictionary": ("heard", "write"), "snippets": ("say", "text")}
SPOKEN_COMMANDS = (
    ("new paragraph|neuer absatz|neuer paragraph", "\n\n"),
    ("new line|newline|neue zeile|nächste zeile", "\n"),
)
_END_PUNCT = ".,;:!?…。"


def clean_word_list(kind, items):
    """Keep only well-formed entries (settings come from the UI and from config.json)."""
    a, b = WORD_LIST_FIELDS[kind]
    out, seen = [], set()
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        key = " ".join(str(it.get(a, "")).split())[:200]
        val = str(it.get(b, ""))[:5000 if kind == "snippets" else 200]
        if kind == "dictionary":
            val = " ".join(val.split())
        if not key or not val.strip() or key.lower() in seen:
            continue
        seen.add(key.lower())
        e = {a: key, b: val}
        if kind == "dictionary":
            e["added"] = str(it.get("added") or dt.date.today().isoformat())[:10]
            e["learned"] = bool(it.get("learned"))
        out.append(e)
    return out


def _phrase_pattern(phrase):
    """A phrase as whole words, any case, with spaces or hyphens between the words."""
    words = re.findall(r"\w+", phrase, re.UNICODE)
    if not words:
        return None
    return re.compile(r"(?<!\w)" + r"[\s\-]+".join(re.escape(w) for w in words) + r"(?!\w)",
                      re.IGNORECASE | re.UNICODE)


def _norm(text):
    return " ".join(re.findall(r"\w+", text.lower(), re.UNICODE))


def apply_words(text, cfg=None):
    """Snippets, then the Dictionary, then spoken commands. Returns the text to type."""
    cfg = CFG if cfg is None else cfg
    if not text:
        return text
    snippets = cfg.get("snippets") or []
    # A dictation that is only a snippet's phrase becomes exactly the snippet.
    whole = _norm(text)
    for sn in snippets:
        if whole and whole == _norm(sn["say"]):
            return sn["text"]
    keep = []   # snippet texts, protected from the dictionary and commands

    def protect(value):
        keep.append(value)
        return f"\x00{len(keep) - 1}\x00"

    for sn in sorted(snippets, key=lambda x: -len(x["say"])):
        pat = _phrase_pattern(sn["say"])
        if pat:
            text = pat.sub(lambda m, v=sn["text"]: protect(v), text)
    for entry in sorted(cfg.get("dictionary") or [], key=lambda x: -len(x["heard"])):
        pat = _phrase_pattern(entry["heard"])
        if pat:
            text = pat.sub(lambda m, v=entry["write"]: protect(v), text)
    if cfg.get("spoken_commands", True):
        for words, brk in SPOKEN_COMMANDS:
            pat = re.compile(r"[,;:]?[ \t]*(?<!\w)(?:" + words + r")(?!\w)[.,;:!?]?[ \t]*",
                             re.IGNORECASE | re.UNICODE)
            text = pat.sub(brk, text)
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n(\w)", lambda m: "\n" + m.group(1).upper(), text)
        text = text.lstrip(" \t") if text.lstrip(" \t").startswith("\n") else text
    return re.sub("\x00(\\d+)\x00", lambda m: keep[int(m.group(1))], text)


def load_config():
    cfg = copy.deepcopy(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text()))
    except FileNotFoundError:
        pass
    except Exception as e:  # keep running on a broken config
        log.warning("Could not read %s: %s", CONFIG_FILE, e)
    if cfg.get("delivery") == "paste":   # older name
        cfg["delivery"] = "type"
    if not valid_hotkey(cfg.get("hotkey")):
        cfg["hotkey"] = dict(DEFAULTS["hotkey"])
    for k in ("dictionary", "snippets"):
        cfg[k] = clean_word_list(k, cfg.get(k))
    return cfg


CFG = load_config()


def save_config():
    try:
        CONFIG_FILE.write_text(json.dumps({k: CFG[k] for k in DEFAULTS}, indent=2))
    except Exception:
        log.exception("Couldn't save settings")


def apply_setting(key, value):
    """Store one setting from the Settings screen, converted to the right type."""
    if key not in DEFAULTS:
        return False
    d = DEFAULTS[key]
    if isinstance(d, list):
        CFG[key] = clean_word_list(key, value)
        save_config()
        return True
    try:
        if isinstance(d, bool):
            v = bool(value)
        elif isinstance(d, int):
            v = int(float(value))
        elif isinstance(d, float):
            v = float(value)
        else:
            v = str(value)
    except (TypeError, ValueError):
        return False
    CFG[key] = v
    save_config()
    return True

# Offline mode: once the installer has cached NVIDIA's small config/tokenizer
# files, the app never touches the network. Must be set before transformers loads.
PROCESSOR_REPO = "nvidia/parakeet-tdt-0.6b-v3"
_HF_CACHE = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
if "--selftest" not in sys.argv and (_HF_CACHE / "models--nvidia--parakeet-tdt-0.6b-v3").exists():
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402

SAMPLE_RATE = 16000
FN_KEYCODE = 63   # kVK_Function
V_KEYCODE = 9     # kVK_ANSI_V (same physical key on QWERTY and QWERTZ)
NX_SYSDEFINED = 14  # media/brightness keys (fn + F-row)


# --------------------------------------------------------------------------- model
T2_LANGUAGES = ["ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"]


def wanted_model():
    """The model to load: the one chosen in Settings, or the other one if it isn't downloaded."""
    want = CFG.get("model", "transcribe2")
    t2_ok = (T2_MODEL_DIR / "model.safetensors").exists()
    bark_ok = (MODEL_DIR / "model.bark").exists()
    if want == "bark" and bark_ok:
        return "bark"
    if t2_ok:
        return "transcribe2"
    return "bark" if bark_ok else want


def to_16k(audio, sr):
    wave = audio.astype(np.float32)
    if sr != SAMPLE_RATE:
        import soxr
        wave = soxr.resample(wave, sr, SAMPLE_RATE).astype(np.float32)
    return wave


# --------------------------------------------------------------------------- fast engine
# Transcribe 2 Nano on cohere-metal's hand-written Metal kernels (MIT, app/metal): the same accuracy
# as PyTorch, several times faster, and much less memory. It needs macOS 26 and babel-metal, which
# the GitHub releases bring (built on a Mac by .github/workflows/metal-engine.yml). The model is
# exported for it once, in the background, from Babel's own copy with the PyTorch Babel already has
# (app/metal/export.py, unchanged from the pinned cohere-metal commit). Until that is done, and
# whenever any of it is missing or fails, Babel uses the PyTorch engine as before.
METAL_FAILED = APP_HOME / "model-metal.failed"   # the export failed for this engine + model: don't retry
METAL_EXPORT_LOG = APP_HOME / "model-metal.log"
_metal_lock = threading.Lock()
_metal_export = {"thread": None}
_metal_broken = {}    # why it couldn't start, for the rest of this run of Babel


class MetalError(RuntimeError):
    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


_macos = {}


def macos_major():
    """The macOS major version (26 for Tahoe); 0 if unknown. sw_vers, because Python's own answer
    can be "16" on macOS 26 for programs built with an older SDK."""
    if "major" not in _macos:
        try:
            out = subprocess.run(["/usr/bin/sw_vers", "-productVersion"], capture_output=True,
                                 text=True, timeout=5).stdout
            _macos["major"] = int(out.strip().split(".")[0])
        except Exception:
            _macos["major"] = 0
    return _macos["major"]


def apple_silicon():
    return sys.platform == "darwin" and os.uname().machine == "arm64"


def metal_stamp():
    """What the exported model is made from: the engine's commit and the model's revision."""
    try:
        rev = (METAL_DIR / "REVISION").read_text().strip()
        model = (T2_MODEL_DIR / "REVISION").read_text().strip()
    except OSError:
        return None
    return f"cohere-metal {rev}\nmodel {model}\n" if rev and model else None


def metal_unavailable():
    """Why the fast engine can't be used, or "" if it can (its model may still need exporting)."""
    if not CFG.get("fast_engine", True):
        return "switched off in Settings"
    if CFG.get("device") == "cpu":
        return "the speech model is set to run on the processor"
    if not apple_silicon():
        return "it needs a Mac with Apple silicon"
    if not (METAL_DIR / "babel-metal").is_file():
        return "this copy of Babel doesn't include it (the GitHub releases do)"
    if macos_major() < 26:
        return "it needs macOS 26 or later"
    if metal_stamp() is None:
        return "the speech model has no recorded revision"
    return _metal_broken.get("why", "")


def note_metal_broken(error):
    _metal_broken["why"] = f"it stopped working ({error})"
    log.warning("Fast engine: %s - using PyTorch until Babel restarts", error)


def metal_model_ready():
    try:
        return ((METAL_MODEL_DIR / "BUILT").read_text() == metal_stamp()
                and (METAL_MODEL_DIR / "weights.bin").is_file() and (METAL_MODEL_DIR / "index.json").is_file())
    except OSError:
        return False


def start_metal_export():
    """Exports the model for the fast engine in the background. Returns the thread doing it, or None
    if it failed before for this engine and model (a new release tries again)."""
    with _metal_lock:
        t = _metal_export["thread"]
        if t is not None and t.is_alive():
            return t
        stamp = metal_stamp()
        try:
            if stamp is None or METAL_FAILED.read_text() == stamp:
                return None
        except OSError:
            pass
        t = threading.Thread(target=_export_metal_model, args=(stamp,), daemon=True, name="metal-export")
        _metal_export["thread"] = t
        t.start()
        return t


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _export_metal_model(stamp):
    # Its own folder per run of Babel: an export left running by a Babel that quit can't
    # write into this one. Leftovers are removed once the Babel that made them is gone.
    tmp = APP_HOME / f"model-metal.export-{os.getpid()}"
    py = APP_HOME / "runtime" / "venv" / "bin" / "python"
    t0 = time.time()
    try:
        for old in APP_HOME.glob("model-metal.export-*"):
            suffix = old.name.rsplit("-", 1)[-1]
            if old != tmp and (not suffix.isdigit() or not _pid_alive(int(suffix))):
                shutil.rmtree(old, ignore_errors=True)
        if shutil.disk_usage(APP_HOME).free < 3 * 2**30:
            log.warning("Fast engine: less than 3 GB free, so its model (about 1 GB) isn't prepared yet")
            return   # tried again at the next start
        shutil.rmtree(tmp, ignore_errors=True)
        log.info("Fast engine: preparing the speech model for it (once, a minute or two)")
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONUNBUFFERED="1")
        with open(METAL_EXPORT_LOG, "w") as out:
            r = subprocess.run(["/usr/bin/nice", "-n", "10", str(py), "-I", str(METAL_DIR / "export.py"),
                                "--model-dir", str(T2_MODEL_DIR), "--out", str(tmp), "--skip-alignment"],
                               stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                               env=env, timeout=3600)
        if r.returncode != 0 or not (tmp / "weights.bin").is_file() or not (tmp / "index.json").is_file():
            raise RuntimeError(f"export.py exited with code {r.returncode} (see {METAL_EXPORT_LOG.name})")
        (tmp / "BUILT").write_text(stamp)
        shutil.rmtree(METAL_MODEL_DIR, ignore_errors=True)
        tmp.rename(METAL_MODEL_DIR)
        log.info("Fast engine: model ready in %.0fs", time.time() - t0)
    except Exception:
        log.exception("Fast engine: preparing its model failed - Babel keeps using PyTorch")
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            METAL_FAILED.write_text(stamp)
        except OSError:
            pass


def f32le(audio):
    """Samples as little-endian float32 bytes, and how many there are."""
    if hasattr(audio, "dtype"):
        a = np.ascontiguousarray(audio, dtype="<f4")
        return a.tobytes(), int(a.size)
    import array
    a = array.array("f", (float(x) for x in audio))
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes(), len(a)


class MetalHelper:
    """babel-metal, started once and kept: it holds the model on the GPU and answers one request at a
    time over a pipe (the protocol is described in app/metal/Sources/babel-metal/main.swift)."""

    START_TIMEOUT = 180   # the first start compiles the kernels for this GPU

    def __init__(self, exe, model_dir, timeout=None):
        t0 = time.time()
        self.lock = threading.Lock()
        self.buf = b""
        self.err = open(APP_HOME / "babel-metal.log", "ab")
        self.proc = subprocess.Popen([str(exe), str(model_dir)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.err, bufsize=0, close_fds=True)
        try:
            hello = self._reply(timeout or self.START_TIMEOUT)
        except Exception:
            self.close(wait=False)
            raise
        if not hello.get("ready"):
            self.close()
            raise MetalError(hello.get("error") or "it didn't start", hello.get("code", ""))
        self.info = hello
        self.seconds = time.time() - t0

    def _reply(self, timeout=None):
        fd = self.proc.stdout.fileno()
        deadline = None if timeout is None else time.time() + timeout
        while b"\n" not in self.buf:
            if deadline is not None:
                left = deadline - time.time()
                if left <= 0:
                    raise MetalError("no answer in time", "timeout")
                if not select.select([fd], [], [], left)[0]:
                    continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise MetalError(f"it stopped (exit code {self.proc.poll()})", "stopped")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line.decode("utf-8"))

    def _send(self, data):
        fd = self.proc.stdin.fileno()
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]

    def transcribe(self, audio, mode="clean", language="auto"):
        data, n = f32le(audio)
        head = json.dumps({"op": "transcribe", "n": n, "mode": mode, "language": language}).encode() + b"\n"
        with self.lock:
            self._send(head + data)
            reply = self._reply()
        if "error" in reply:
            raise MetalError(reply["error"], "transcribe")
        return (reply.get("text") or "").strip()

    def warm(self):
        """Runs the model on a moment of silence to keep the GPU clocks up. Skipped while it's busy."""
        if not self.lock.acquire(blocking=False):
            return True
        try:
            self._send(b'{"op":"warm"}\n')
            return "error" not in self._reply(timeout=10)
        except Exception:
            self.close(wait=False)   # a late answer would be read as the next transcription's
            return False
        finally:
            self.lock.release()

    def alive(self):
        return self.proc.poll() is None

    def close(self, wait=True):
        p = self.proc
        try:
            p.stdin.close()      # it quits when its input ends
        except Exception:
            pass
        try:
            if not wait:
                raise subprocess.TimeoutExpired(p.args, 0)
            p.wait(timeout=2)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
            threading.Thread(target=p.wait, daemon=True).start()
        try:
            self.err.close()
        except Exception:
            pass


class Engine:
    """Keeps the speech model loaded so every dictation is fast."""

    PAD_SECONDS = 0.25  # Bark: silence before the audio - the setting the model was evaluated with

    WARM_EVERY = 0.2   # fast engine: keep the GPU clocks up this often while someone talks…
    WARM_FOR = 120     # …for at most this long

    def __init__(self, allow_metal=True):
        self.model = None
        self.device = None
        self.processor = None
        self.kind = None
        self.allow_metal = allow_metal
        self.metal = None       # MetalHelper while the fast engine is in use
        self._pending = None    # one started in the background, taken over by the next transcription
        self._closed = False
        self._warming = None

    def load(self):
        kind = wanted_model()
        self._drop_metal()
        if kind == "transcribe2" and self.allow_metal and self._start_metal():
            return
        self._load_torch(kind)
        if kind == "transcribe2" and self.allow_metal and not metal_unavailable():
            # Its model is being prepared: switch over when it's done, without a restart.
            threading.Thread(target=self._metal_when_ready, daemon=True, name="metal-wait").start()

    # ---- the fast engine (see MetalHelper)
    def _start_metal(self):
        why = metal_unavailable()
        if why:
            log.info("Fast engine not used: %s", why)
            return False
        if not metal_model_ready():
            if start_metal_export() is None:
                log.info("Fast engine not used: preparing its model failed before (see %s)", METAL_EXPORT_LOG.name)
            return False
        try:
            helper = MetalHelper(METAL_DIR / "babel-metal", METAL_MODEL_DIR)
        except Exception as e:
            note_metal_broken(e)
            return False
        self._use_metal(helper)
        return True

    def _metal_when_ready(self):
        if not metal_model_ready():
            t = start_metal_export()
            if t is None:
                return
            t.join()
            if not metal_model_ready():
                return
        if self._closed or self.metal is not None:
            return
        try:
            helper = MetalHelper(METAL_DIR / "babel-metal", METAL_MODEL_DIR)
        except Exception as e:
            note_metal_broken(e)
            return
        if self._closed:
            helper.close()
            return
        self._pending = helper

    def _use_metal(self, helper):
        self.metal, self._pending = helper, None
        self.device, self.kind = "metal", "transcribe2"
        self._run = self._run_metal
        log.info("Model transcribe2 ready on the fast engine (%s, %s) in %.1fs",
                 helper.info.get("gpu", "GPU"), helper.info.get("profile", "?"), helper.seconds)
        if self.model is not None:   # PyTorch's copy isn't needed any more: give the memory back
            self.model = self.processor = None
            gc.collect()
            try:
                import torch
                torch.mps.empty_cache()
            except Exception:
                pass

    def _drop_metal(self):
        self.stop_warming()
        for h in (self.metal, self._pending):
            if h is not None:
                h.close(wait=False)
        self.metal = self._pending = None

    def _run_metal(self, audio, sr, language=None):
        lang = language or CFG.get("language", "auto")
        mode = CFG.get("transcript_mode", "clean")
        try:
            return self.metal.transcribe(to_16k(audio, sr), mode if mode in ("clean", "verbatim") else "clean",
                                         lang if lang in T2_LANGUAGES else "auto")
        except Exception as e:
            if self._closed:
                raise             # replaced (Babel gave up on it): no PyTorch model for an abandoned worker
            note_metal_broken(e)
            self._drop_metal()
            self._load_torch("transcribe2")
            return self._run(audio, sr, language)

    def start_warming(self):
        """While someone talks: the GPU lowers its clocks when idle, and keeping them up makes the
        text come back several times faster when they stop (cohere-metal's README)."""
        helper = self.metal
        if helper is None or self._warming is not None:
            return
        stop = threading.Event()
        self._warming = stop

        def run():
            end = time.time() + self.WARM_FOR
            while not stop.wait(self.WARM_EVERY) and time.time() < end:
                if not helper.warm():
                    return
        threading.Thread(target=run, daemon=True, name="metal-warm").start()

    def stop_warming(self):
        stop, self._warming = self._warming, None
        if stop is not None:
            stop.set()

    def close(self):
        """This engine is being replaced: stop babel-metal right away (it may be stuck)."""
        self._closed = True
        self._drop_metal()

    # ---- PyTorch
    def _load_torch(self, kind):
        import torch
        wanted = CFG.get("device", "auto")
        candidates = ["mps", "cpu"] if wanted == "auto" else [wanted]
        if "mps" in candidates and not torch.backends.mps.is_available():
            candidates.remove("mps")
        if kind == "transcribe2":
            # bfloat16 halves the memory; older macOS can't run it on the GPU, then float32.
            tries = [(d, t) for d in candidates
                     for t in ((torch.bfloat16, torch.float32) if d == "mps" else (torch.float32,))]
            loader = self._load_t2
        else:
            tries = [(d, None) for d in candidates]
            loader = self._load_bark

        last_error = None
        for dev, dtype in tries:
            try:
                t0 = time.time()
                loader(dev, dtype)
                # Warm-up so the first real dictation isn't slow.
                self._run(np.zeros(SAMPLE_RATE, dtype=np.float32), SAMPLE_RATE)
                self.device, self.kind = dev, kind
                log.info("Model %s ready on %s (%s) in %.1fs", kind, dev, dtype, time.time() - t0)
                return
            except Exception as e:
                last_error = e
                self.model = None
                log.exception("Loading %s on %s (%s) failed", kind, dev, dtype)
        raise RuntimeError(f"Could not load model: {last_error}")

    # ---- Cohere Transcribe 2 Nano (built into transformers, no downloaded code)
    def _load_t2(self, dev, dtype):
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
        self.processor = AutoProcessor.from_pretrained(str(T2_MODEL_DIR))
        model = AutoModelForSpeechSeq2Seq.from_pretrained(str(T2_MODEL_DIR), dtype=dtype)
        self.model = model.to(dev).eval()
        self._run = self._run_t2

    def _run_t2(self, audio, sr, language=None):
        import torch
        lang = language or CFG.get("language", "auto")
        mode = CFG.get("transcript_mode", "clean")
        inputs = self.processor.apply_transcription_request(
            to_16k(audio, sr), language=lang if lang in T2_LANGUAGES else None,
            transcript_mode=mode if mode in ("clean", "verbatim") else "clean")
        inputs = inputs.to(self.model.device, dtype=self.model.dtype)
        with torch.inference_mode():
            out = self.model.generate(**inputs)
        text = self.processor.decode(out, skip_special_tokens=True,
                                     audio_chunk_index=inputs.get("audio_chunk_index"))
        if isinstance(text, list):
            text = " ".join(t.strip() for t in text if t and t.strip())
        return (text or "").strip()

    # ---- Underdog Bark 3.0
    def _load_bark(self, dev, _dtype):
        os.chdir(MODEL_DIR)
        if str(MODEL_DIR) not in sys.path:
            sys.path.insert(0, str(MODEL_DIR))
        from bark_loader import load_model  # shipped with the model (reviewed: data-only)
        from transformers import AutoProcessor
        # Loaded once and kept; bark_loader.transcribe() would reload it every call.
        self.processor = AutoProcessor.from_pretrained(PROCESSOR_REPO)
        self.model = load_model(str(MODEL_DIR / "model.bark"), device=dev)
        self._run = self._run_bark

    def _run_bark(self, audio, sr, language=None):
        # Same steps as bark_loader.transcribe(), with the processor reused.
        import torch
        model = self.model
        wave = to_16k(audio, sr)
        wave = np.concatenate([np.zeros(int(self.PAD_SECONDS * SAMPLE_RATE), np.float32), wave])
        param = next(model.parameters())
        inp = self.processor([wave], sampling_rate=SAMPLE_RATE, return_tensors="pt", padding=True)
        inp = {k: (v.to(param.device, param.dtype) if v.dtype.is_floating_point else v.to(param.device))
               for k, v in inp.items()}
        with torch.inference_mode():
            out = model.generate(**inp)
        return self.processor.batch_decode(out.sequences, skip_special_tokens=True)[0].strip()

    def transcribe(self, audio, sr, language=None):
        self.stop_warming()
        if self._pending is not None and self.kind == "transcribe2":
            self._use_metal(self._pending)
        if language:
            return self._run(audio, sr, language)
        return self._run(audio, sr)


# --------------------------------------------------------------------------- audio
def bounded(fn, seconds, what):
    """Run fn on its own thread and wait at most `seconds` for it. Core Audio can hang (a
    stream that won't stop after a long recording, a microphone that went away): a hung call
    must never take the dictation worker with it. Returns fn's result, raises what fn raised,
    or TimeoutError if it didn't finish in time (it's left behind on its thread)."""
    box = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:      # handed to the caller
            box["error"] = e
    t = threading.Thread(target=run, daemon=True, name=f"babel: {what}")
    t.start()
    t.join(seconds)
    if t.is_alive():
        log.warning("%s didn't finish in %.0fs - left behind", what, seconds)
        raise TimeoutError(f"{what} didn't respond")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def reset_audio():
    """Restart the audio system so it sees the current microphone. Needed after
    sleep, or when the mic changes (AirPods connected, display unplugged…)."""
    def go():
        sd._terminate()
        sd._initialize()
    try:
        bounded(go, 5, "Resetting the audio system")
        log.info("Audio system reset")
        return True
    except Exception:
        log.exception("Audio reset failed")
        return False


def input_device_names():
    """Microphones the Mac has right now (names, in the system's order)."""
    try:
        return [str(d["name"]) for d in sd.query_devices() if d.get("max_input_channels", 0) > 0]
    except Exception:
        log.exception("Couldn't list microphones")
        return []


def chosen_input_device():
    """(device index or None for the default, True if the chosen mic is missing)."""
    name = CFG.get("input_device") or ""
    if not name:
        return None, False
    try:
        for i, d in enumerate(sd.query_devices()):
            if str(d["name"]) == name and d.get("max_input_channels", 0) > 0:
                return i, False
    except Exception:
        log.exception("Couldn't look up the microphone %s", name)
    return None, True


class Recorder:
    """The microphone, for one dictation. Opening and closing it are bounded (see bounded()),
    and what it hears can be written to disk as it comes in (Spool)."""
    SOUND_LEVEL = 0.01   # peak above this counts as sound (hands-free stops after long silence)
    OPEN_SECONDS = 3.0
    CLOSE_SECONDS = 2.0

    def __init__(self):
        self.stream = None
        self.chunks = []
        self.callbacks = 0
        self.rate = SAMPLE_RATE
        self.started = 0.0
        self.restarted = False
        self.last_sound = 0.0
        self.device_missing = False
        self.closed = False
        self.close_hung = False          # the stream didn't stop: the audio system needs a reset
        self.spool = None
        self._opening = None

    def _callback(self, indata, frames, t, status):
        if self.closed:
            return
        self.callbacks += 1
        chunk = indata[:, 0].copy()
        self.chunks.append(chunk)
        try:
            if float(np.max(np.abs(chunk))) > self.SOUND_LEVEL:
                self.last_sound = time.time()
        except Exception:
            pass

    def _make_stream(self):
        device, self.device_missing = chosen_input_device()
        if self.device_missing:
            log.warning("Microphone %r isn't connected - using the default one", CFG.get("input_device"))
        try:
            self.rate = SAMPLE_RATE
            return sd.InputStream(samplerate=self.rate, channels=1, device=device,
                                  dtype="float32", callback=self._callback)
        except Exception:
            # Mic doesn't do 16 kHz: record at its native rate, the model resamples.
            info = sd.query_devices(device) if device is not None else sd.query_devices(kind="input")
            self.rate = int(info["default_samplerate"])
            return sd.InputStream(samplerate=self.rate, channels=1, device=device,
                                  dtype="float32", callback=self._callback)

    def _open(self):
        token = object()
        self._opening = token

        def go():
            stream = self._make_stream()
            stream.start()
            if self._opening is not token:
                # We stopped waiting for it: don't leave a microphone running nobody listens to.
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                return None
            return stream
        try:
            self.stream = bounded(go, self.OPEN_SECONDS, "Opening the microphone")
        except TimeoutError:
            self._opening = None
            raise

    def _close(self):
        stream, self.stream = self.stream, None
        if stream is None:
            return True

        def go():
            stream.stop()
            stream.close()
        try:
            bounded(go, self.CLOSE_SECONDS, "Stopping the microphone")
        except TimeoutError:
            self.close_hung = True
            return False
        except Exception:
            pass
        return True

    def start(self):
        self.chunks = []
        self.callbacks = 0
        self.restarted = False
        self.closed = False
        self.last_sound = time.time()
        try:
            self._open()
        except TimeoutError:
            raise                 # wedged: trying again would only hang again
        except Exception:
            log.warning("Microphone didn't start - resetting audio and retrying", exc_info=True)
            self._close()
            if not reset_audio():
                raise
            self._open()
        self.started = time.time()

    def restart_stream(self):
        """The mic delivered nothing (stale after sleep): reopen it, keep recording."""
        self.restarted = True
        self._close()
        reset_audio()
        self._open()

    def audio(self):
        """What was recorded so far (also while recording)."""
        chunks = list(self.chunks)
        if not chunks:
            return np.zeros(0, dtype=np.float32), self.rate
        return np.concatenate(chunks), self.rate

    def stop(self):
        """Stop listening and return (audio, rate). Never hangs: the recording is taken first,
        and a microphone that won't stop is left behind (close_hung)."""
        self.closed = True
        audio, rate = self.audio()
        if self.spool is not None:
            self.spool.close()
        self._close()
        return audio, rate


class Spool:
    """A dictation written to disk while you speak (~/.babel/audio/unsaved/<id>.f32: raw 32-bit
    float, mono, at `rate`; <id>.json says when, where and the rate). It's removed once the
    dictation is in your history. If Babel hangs, crashes or is quit first, the next start puts
    it into the history and transcribes it (recover_unsaved)."""

    def __init__(self, recorder, app="", bundle=""):
        self.rec = recorder
        self.id = new_id()
        self.written = 0
        self.lock = threading.Lock()
        self.done = threading.Event()
        UNSAVED_DIR.mkdir(parents=True, exist_ok=True)
        self.path = UNSAVED_DIR / f"{self.id}.f32"
        self.meta = UNSAVED_DIR / f"{self.id}.json"
        self.meta.write_text(json.dumps({"id": self.id, "ts": now_ts(), "rate": int(recorder.rate),
                                         "app": app or "", "bundle": bundle or ""}), encoding="utf-8")
        self.f = open(self.path, "ab")
        threading.Thread(target=self._run, daemon=True, name="babel: spool").start()

    def _run(self):
        while not self.done.wait(1.0):
            self.flush()

    def flush(self):
        with self.lock:
            if self.f is None:
                return
            try:
                chunks = self.rec.chunks
                n = len(chunks)
                for c in chunks[self.written:n]:
                    self.f.write(np.asarray(c, dtype=np.float32).tobytes())
                self.written = n
                self.f.flush()
            except Exception:
                log.exception("Couldn't write the recording to disk")

    def close(self):
        """Everything recorded is on disk; the file stays until discard()."""
        self.done.set()
        self.flush()
        with self.lock:
            if self.f is not None:
                try:
                    self.f.close()
                except Exception:
                    pass
                self.f = None

    def discard(self):
        """The dictation is saved (or there was nothing to save): the spool goes."""
        self.close()
        for p in (self.path, self.meta):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
            except Exception:
                log.exception("Couldn't remove %s", p)


def recover_unsaved(files=None):
    """Recordings left in UNSAVED_DIR by a run that hung, crashed or was quit before their text
    was saved: each becomes a history entry with its recording ("not transcribed"), so it can
    be transcribed. Returns their ids. Run at start, before anything is recorded."""
    ids = []
    if files is None:
        files = sorted(UNSAVED_DIR.glob("*.f32")) if UNSAVED_DIR.is_dir() else []
    for raw in files:
        meta_path = raw.with_suffix(".json")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        try:
            rate = int(meta.get("rate") or SAMPLE_RATE)
            data = raw.read_bytes()
            audio = np.frombuffer(data[:len(data) - len(data) % 4], dtype=np.float32)
            if audio.size >= rate * 0.3 and np.any(audio):
                entry_id = str(meta.get("id") or raw.stem)
                rel = AUDIO.save(entry_id, audio, rate, AUDIO.rel_for(entry_id))
                if not rel:
                    log.warning("Couldn't keep the unsaved recording %s - leaving it for the next start", raw.name)
                    continue
                save_history({"id": entry_id, "ts": meta.get("ts") or now_ts(), "text": "",
                              "app": meta.get("app") or "", "bundle": meta.get("bundle") or "",
                              "seconds": round(audio.size / rate, 1), "delivered": "failed",
                              "failed": True, "recovered": True, "audio": rel})
                ids.append(entry_id)
                log.warning("Recovered a %.1fs recording that wasn't transcribed (%s)", audio.size / rate, entry_id)
        except Exception:
            log.exception("Couldn't recover %s", raw.name)
            continue
        for p in (raw, meta_path):
            try:
                p.unlink()
            except Exception:
                pass
    return ids


# --------------------------------------------------------------------------- where to type
TEXT_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXSecureTextField"}
SETTABLE_BUT_NOT_TEXT = {"AXSlider", "AXCheckBox", "AXRadioButton", "AXPopUpButton",
                         "AXIncrementor", "AXScrollBar", "AXDisclosureTriangle",
                         "AXColorWell", "AXLevelIndicator", "AXValueIndicator"}
AX_ERR_NO_VALUE = -25212


def _ax():
    try:
        import ApplicationServices as AS
    except ImportError:
        import HIServices as AS
    return AS


def frontmost_app():
    """(name, pid, bundle_id) of the app you're in, or (None, None, None)."""
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return str(app.localizedName()), int(app.processIdentifier()), str(app.bundleIdentifier() or "")
    except Exception:
        return None, None, None


_ICON_CACHE = {}


def app_icon(name, bundle=""):
    """The app's icon as a small PNG data URL for the history window, or None."""
    key = (name, bundle)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    url = None
    try:
        from AppKit import NSWorkspace, NSBitmapImageRep, NSGraphicsContext
        ws = NSWorkspace.sharedWorkspace()
        path = None
        if bundle:
            u = ws.URLForApplicationWithBundleIdentifier_(bundle)
            path = u.path() if u is not None else None
        if not path and name:
            for app in ws.runningApplications():
                if str(app.localizedName() or "") == name and app.bundleURL() is not None:
                    path = app.bundleURL().path()
                    break
        if not path and name:
            path = ws.fullPathForApplication_(name)
        if path:
            img = ws.iconForFile_(path)
            rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
                None, 64, 64, 8, 4, True, False, "NSCalibratedRGBColorSpace", 0, 0)
            rep.setSize_((32, 32))
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
            img.drawInRect_fromRect_operation_fraction_(((0, 0), (32, 32)), ((0, 0), (0, 0)), 2, 1.0)
            NSGraphicsContext.restoreGraphicsState()
            data = rep.representationUsingType_properties_(4, {})   # PNG
            if data is not None:
                import base64
                url = "data:image/png;base64," + base64.b64encode(bytes(data)).decode("ascii")
    except Exception:
        log.exception("No icon for %s", name)
    _ICON_CACHE[key] = url
    return url


def prepare_accessibility(pid):
    """Ask Chromium/Electron apps (Chrome, Slack, VS Code…) and Firefox to expose their text
    fields. Done when recording starts, so the app has time before we check."""
    if not pid:
        return
    try:
        AS = _ax()
        app = AS.AXUIElementCreateApplication(pid)
        AS.AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)   # Chromium, Electron
        AS.AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface", True)  # Firefox
    except Exception:
        pass


def _ax_get(AS, el, attr):
    err, val = AS.AXUIElementCopyAttributeValue(el, attr, None)
    return (val if err == 0 else None), err


def _is_text_element(AS, el):
    """Why this element takes typing ("role AXTextArea", "text cursor"…), or ''."""
    role, _ = _ax_get(AS, el, "AXRole")
    role = str(role) if role else ""
    if role in TEXT_ROLES:
        return "role " + role
    if role in SETTABLE_BUT_NOT_TEXT:
        return ""
    err, settable = AS.AXUIElementIsAttributeSettable(el, "AXValue", None)
    if err == 0 and settable:
        return "settable value"
    # rich editors in web pages (Gmail, Slack, Notion…): inside an editable area
    if _ax_get(AS, el, "AXEditableAncestor")[0] is not None:
        return "editable ancestor"
    # anything with a text cursor or selection is something you can type into
    rng, _ = _ax_get(AS, el, "AXSelectedTextRange")
    if rng is not None and role not in ("AXWebArea", "AXStaticText"):
        return "text cursor"
    return ""


def has_text_target(pid):
    """True: a text field has focus. False: nowhere to type. None: app won't say."""
    if not pid:
        return None
    try:
        AS = _ax()
        # The app you're in first: the system-wide focus can belong to a floating panel.
        el, err = _ax_get(AS, AS.AXUIElementCreateApplication(pid), "AXFocusedUIElement")
        if err != 0 or el is None:
            el, err = _ax_get(AS, AS.AXUIElementCreateSystemWide(), "AXFocusedUIElement")
        if err == AX_ERR_NO_VALUE or (err == 0 and el is None):
            log.info("Focus check: nothing focused")
            return False
        if err != 0:
            log.info("Focus check: app doesn't say (error %s)", err)
            return None  # app doesn't support accessibility - can't tell
        # The focused element, then a few of its parents (web editors focus an inner node).
        node, role0 = el, str(_ax_get(AS, el, "AXRole")[0] or "")
        for depth in range(4):
            why = _is_text_element(AS, node)
            if why:
                log.info("Focus check: text field (%s%s)", why, f", {depth} up" if depth else "")
                return True
            node, _ = _ax_get(AS, node, "AXParent")
            if node is None or str(_ax_get(AS, node, "AXRole")[0] or "") in ("AXWindow", "AXApplication"):
                break
        log.info("Focus check: not a text field (%s)", role0 or "no role")
        return False  # a page, list, button, desktop… - not a text field
    except Exception:
        log.exception("Focus check failed")
        return None


# --------------------------------------------------------------------------- inserting text
def set_clipboard(text):
    from AppKit import NSPasteboard, NSPasteboardTypeString
    pb = NSPasteboard.generalPasteboard()
    pb.clearContents()
    pb.setString_forType_(text, NSPasteboardTypeString)


RETURN_KEYCODE = 36


def type_text(text):
    """Types the text as keyboard input. No clipboard, no Cmd+V, so the Edit menu
    doesn't flash. A line break is typed as Shift+Return: a new line in chat apps
    (Slack, Messages) instead of sending the message."""
    import Quartz
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    lines = text.split("\n")
    for n, line in enumerate(lines):
        if n:
            for key_down in (True, False):
                ev = Quartz.CGEventCreateKeyboardEvent(src, RETURN_KEYCODE, key_down)
                Quartz.CGEventSetFlags(ev, Quartz.kCGEventFlagMaskShift)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.01)
        _type_line(Quartz, src, line)


def _type_line(Quartz, src, text):
    step = 8  # characters per event (macOS accepts ~20 UTF-16 units)
    for i in range(0, len(text), step):
        part = text[i:i + step]
        units = len(part.encode("utf-16-le")) // 2
        for key_down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(src, 0, key_down)
            Quartz.CGEventSetFlags(ev, 0)
            Quartz.CGEventKeyboardSetUnicodeString(ev, units, part)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(0.003)


def paste_text(text):
    from AppKit import NSPasteboard, NSPasteboardTypeString
    import Quartz

    pb = NSPasteboard.generalPasteboard()
    previous = pb.stringForType_(NSPasteboardTypeString) if CFG["restore_clipboard"] else None
    set_clipboard(text)
    time.sleep(0.05)
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    for key_down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(src, V_KEYCODE, key_down)
        Quartz.CGEventSetFlags(ev, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    if previous is not None:
        time.sleep(0.5)
        if pb.stringForType_(NSPasteboardTypeString) == text:
            pb.clearContents()
            pb.setString_forType_(previous, NSPasteboardTypeString)


def insert_text(text):
    if CFG.get("insert_method", "type") == "paste" or len(text) > 2000:
        paste_text(text)
    else:
        type_text(text)


def play(name):
    if not CFG["sounds"]:
        return
    try:
        from AppKit import NSSound
        s = NSSound.soundNamed_(name)
        if s:
            s.play()
    except Exception:
        pass


# --------------------------------------------------------------------------- timeline
_history_lock = threading.Lock()
_history_backed_up = False


def new_id():
    return uuid.uuid4().hex[:12]


def save_history(entry):
    entry.setdefault("id", new_id())
    with _history_lock:
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry["id"]


def _read_history_unlocked():
    entries, seen = [], set()
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                if not e.get("id"):
                    # Older lines have no id: derive a stable one from what's in them.
                    base = "h" + hashlib.sha1(f"{e.get('ts', '')}\0{e.get('text', '')}".encode("utf-8")).hexdigest()[:11]
                    e["id"], n = base, 1
                    while e["id"] in seen:
                        n += 1
                        e["id"] = f"{base}-{n}"
                seen.add(e["id"])
                entries.append(e)
    except FileNotFoundError:
        pass
    return entries


def read_history():
    with _history_lock:
        return _read_history_unlocked()


def rewrite_history(change):
    """Change the history file safely: change(entries) edits the list in place and returns
    True if anything changed. Written to a temp file and swapped in, so a crash can't
    leave half a file; the first rewrite of each run keeps a backup."""
    global _history_backed_up
    with _history_lock:
        entries = _read_history_unlocked()
        if not change(entries):
            return False
        if not _history_backed_up and HISTORY_FILE.exists():
            shutil.copyfile(HISTORY_FILE, APP_HOME / "history-before-edit.jsonl")
            _history_backed_up = True
        tmp = HISTORY_FILE.with_name(HISTORY_FILE.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, HISTORY_FILE)
        return True


def find_entry(entry_id):
    return next((e for e in read_history() if e.get("id") == entry_id), None)


def update_entry(entry_id, **fields):
    """Set (or with None, remove) fields of one dictation."""
    def change(entries):
        for e in entries:
            if e.get("id") == entry_id:
                for k, v in fields.items():
                    if v is None:
                        e.pop(k, None)
                    else:
                        e[k] = v
                return True
        return False
    return rewrite_history(change)


def edit_entry(entry_id, text):
    """Your own correction. The text Babel first wrote is kept in "raw"."""
    text = str(text).strip()
    if not text:
        return False

    def change(entries):
        for e in entries:
            if e.get("id") == entry_id:
                if e.get("text") == text:
                    return False
                e.setdefault("raw", e.get("text", ""))
                e["text"], e["edited"] = text, True
                e.pop("alt", None)
                return True
        return False
    return rewrite_history(change)


def delete_entries(ids=None, day=None):
    """Delete dictations by id, or a whole day ("YYYY-MM-DD", the day they were made)."""
    ids = set(ids or ())
    gone = []

    def change(entries):
        keep = []
        for e in entries:
            if e.get("id") in ids or (day and str(e.get("ts", ""))[:10] == day):
                gone.append(e)
            else:
                keep.append(e)
        entries[:] = keep
        return bool(gone)
    rewrite_history(change)
    for e in gone:
        AUDIO.delete(e.get("audio"))
        AUDIO.delete(e.get("audio_mic"))
    return len(gone)


def _day_title(d):
    return f"{d.strftime('%A')} {d.day} {d.strftime('%B %Y')}"


def export_text(entries, fmt="md", title="Babel dictations"):
    """History as Markdown (or plain text), grouped by day, oldest first."""
    out, last = [], None
    if fmt == "md":
        out.append(f"# {title}\n")
    for e in entries:
        try:
            ts = dt.datetime.fromisoformat(str(e.get("ts")))
        except ValueError:
            continue
        if ts.date() != last:
            last = ts.date()
            out.append(f"\n## {_day_title(last)}\n" if fmt == "md" else f"\n{_day_title(last)}\n{'=' * len(_day_title(last))}\n")
        app = f" · {e['app']}" if e.get("app") else ""
        text = str(e.get("text", ""))
        if fmt == "md":
            out.append(f"- {ts:%H:%M}{app} · " + text.replace("\n", "\n  "))
        else:
            out.append(f"{ts:%H:%M}{app}\n{text}\n")
    return "\n".join(out).lstrip("\n") + "\n"


def export_history(scope="all", fmt="md", folder=None):
    """scope: "all", "day:2026-12-08" or "month:2026-12". Saves to Downloads, returns the path."""
    entries = read_history()
    kind, _, value = str(scope).partition(":")
    if kind in ("day", "month") and value:
        entries = [e for e in entries if str(e.get("ts", "")).startswith(value)]
    label = "all" if kind == "all" else value
    fmt = "txt" if fmt == "txt" else "md"
    folder = Path(folder) if folder else Path.home() / "Downloads"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"Babel export {label}.{fmt}"
    n = 2
    while path.exists():
        path = folder / f"Babel export {label} ({n}).{fmt}"
        n += 1
    path.write_text(export_text(entries, fmt, f"Babel dictations ({label})"), encoding="utf-8")
    return path


def history_payload():
    """What the history views get: every dictation, without the fields they don't show."""
    out = []
    for e in read_history():
        e.pop("raw", None)
        if e.get("audio"):
            e["audio"] = AUDIO.exists(e["audio"])
        if e.get("audio_mic"):
            e["audio_mic"] = AUDIO.exists(e["audio_mic"])
        out.append(e)
    return out


# --------------------------------------------------------------------------- kept audio
class AudioStore:
    """Recordings kept as 16 kHz FLAC in ~/.babel/audio/YYYY-MM/<id>.flac, so you can
    play them back, transcribe them again or retry a failed one. Deleted after
    keep_audio_days (0: not kept, -1: kept until you delete them)."""

    def __init__(self, root):
        self.root = Path(root)
        self.files = None            # relative path -> size, filled on first use
        self.lock = threading.Lock()

    def _scan(self):
        if self.files is None:
            self.files = {}
            if self.root.is_dir():
                for p in self.root.glob("*/*.flac"):
                    try:
                        self.files[str(p.relative_to(self.root))] = p.stat().st_size
                    except OSError:
                        pass
        return self.files

    def path(self, rel):
        p = (self.root / str(rel)).resolve()
        return p if str(p).startswith(str(self.root.resolve()) + os.sep) else None

    def exists(self, rel):
        with self.lock:
            return bool(rel) and str(rel) in self._scan()

    @staticmethod
    def rel_for(entry_id):
        """Where a recording goes when it must be kept whatever the setting (one that wasn't
        transcribed yet)."""
        return f"{dt.date.today():%Y-%m}/{entry_id}.flac"

    @staticmethod
    def planned(entry_id):
        """Where this dictation's recording will go, or None if recordings aren't kept."""
        if int(CFG.get("keep_audio_days", 14)) == 0:
            return None
        return AudioStore.rel_for(entry_id)

    def adopt(self, src, rel):
        """Move a finished recording (a meeting track) into the store. Returns rel or None."""
        try:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(p))
            with self.lock:
                self._scan()[rel] = p.stat().st_size
            return rel
        except Exception:
            log.exception("Couldn't keep %s", rel)
            return None

    def save(self, entry_id, audio, sr, rel=None):
        rel = rel or self.planned(entry_id)
        if rel is None:
            return None
        try:
            import soundfile as sf
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(p), to_16k(audio, sr), SAMPLE_RATE, format="FLAC", subtype="PCM_16")
            with self.lock:
                self._scan()[rel] = p.stat().st_size
            return rel
        except Exception:
            log.exception("Couldn't keep the recording")
            return None

    def load(self, rel):
        import soundfile as sf
        p = self.path(rel)
        if p is None or not p.exists():
            raise FileNotFoundError(rel)
        audio, sr = sf.read(str(p), dtype="float32", always_2d=False)
        if getattr(audio, "ndim", 1) > 1:
            audio = audio.mean(axis=1)
        return audio, sr

    def delete(self, rel):
        if not rel or rel is True:
            return
        p = self.path(rel)
        try:
            if p is not None:
                p.unlink()
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("Couldn't delete %s", rel)
        with self.lock:
            self._scan().pop(str(rel), None)

    def delete_all(self):
        with self.lock:
            for rel in list(self._scan()):
                try:
                    (self.root / rel).unlink()
                except Exception:
                    pass
            self.files = {}
        self._remove_empty_dirs()

    def prune(self, now=None):
        """Delete recordings older than keep_audio_days."""
        days = int(CFG.get("keep_audio_days", 14))
        if days <= 0:
            return 0
        cutoff = (now or time.time()) - days * 86400
        gone = 0
        with self.lock:
            for rel in list(self._scan()):
                p = self.root / rel
                try:
                    if p.stat().st_mtime < cutoff:
                        p.unlink()
                        self.files.pop(rel, None)
                        gone += 1
                except FileNotFoundError:
                    self.files.pop(rel, None)
                except Exception:
                    log.exception("Couldn't delete old recording %s", rel)
        self._remove_empty_dirs()
        if gone:
            log.info("Deleted %d recordings older than %d days", gone, days)
        return gone

    def _remove_empty_dirs(self):
        if self.root.is_dir():
            for d in self.root.iterdir():
                try:
                    if d.is_dir() and not any(d.iterdir()):
                        d.rmdir()
                except OSError:
                    pass

    def usage(self):
        with self.lock:
            files = self._scan()
            return {"files": len(files), "bytes": sum(files.values())}


AUDIO = AudioStore(AUDIO_DIR)


TIMELINE_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dictation Timeline</title>
<style>
:root{--bg:#f7f6f3;--card:#fff;--ink:#1d1d1f;--muted:#6e6e73;--line:#e6e4df;--accent:#c2410c;--chip:#f1efe9}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--card:#1e1e1e;--ink:#f2f2f2;--muted:#9a9a9f;--line:#2c2c2c;--accent:#fb923c;--chip:#2a2a2a}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 -apple-system,BlinkMacSystemFont,"SF Pro Text",sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 16px 64px}
header{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin-bottom:20px}
h1{font-size:24px;margin:0;letter-spacing:-.01em}
.count{color:var(--muted);font-size:13px}
input{width:100%;padding:11px 14px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);font:inherit;margin-bottom:24px}
input:focus{outline:2px solid var(--accent);outline-offset:-1px}
h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:28px 0 10px}
.e{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-bottom:8px;display:grid;grid-template-columns:1fr auto;gap:4px 12px}
.meta{font-size:12px;color:var(--muted);display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.chip{background:var(--chip);border-radius:6px;padding:1px 7px}
.pop{color:var(--accent)}
.t{grid-column:1/2;white-space:pre-wrap;word-break:break-word}
button{grid-row:1/3;grid-column:2;align-self:start;border:1px solid var(--line);background:transparent;color:var(--ink);border-radius:8px;padding:6px 12px;font:inherit;font-size:13px;cursor:pointer}
button:hover{border-color:var(--accent);color:var(--accent)}
.empty{color:var(--muted);text-align:center;padding:48px 0}
</style></head><body><main>
<header><h1>Dictation Timeline</h1><span class="count" id="count"></span></header>
<input id="q" type="search" placeholder="Search transcripts…" autofocus>
<div id="list"></div>
</main>
<script>
const DATA = __DATA__.slice().reverse();
const list = document.getElementById('list'), q = document.getElementById('q');
function dayLabel(d){
  const t = new Date(); t.setHours(0,0,0,0);
  const x = new Date(d); x.setHours(0,0,0,0);
  const diff = Math.round((t - x) / 864e5);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return x.toLocaleDateString(undefined,{weekday:'long',day:'numeric',month:'long',year:'numeric'});
}
function copy(text, btn){
  const done = () => { btn.textContent = 'Copied ✓'; setTimeout(() => btn.textContent = 'Copy', 1400); };
  if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(done, () => fallback(text, done)); }
  else fallback(text, done);
}
function fallback(text, done){
  const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta);
  ta.select(); try { document.execCommand('copy'); done(); } catch(e){} ta.remove();
}
function render(){
  const term = q.value.trim().toLowerCase();
  const rows = term ? DATA.filter(e => (e.text||'').toLowerCase().includes(term) || (e.app||'').toLowerCase().includes(term)) : DATA;
  document.getElementById('count').textContent = rows.length + (rows.length === 1 ? ' transcript' : ' transcripts');
  list.innerHTML = '';
  if (!rows.length) { list.innerHTML = '<p class="empty">' + (DATA.length ? 'No matches.' : 'Nothing dictated yet. Hold fn and talk.') + '</p>'; return; }
  let lastDay = null;
  for (const e of rows) {
    const d = new Date(e.ts), label = dayLabel(d);
    if (label !== lastDay) { const h = document.createElement('h2'); h.textContent = label; list.appendChild(h); lastDay = label; }
    const card = document.createElement('div'); card.className = 'e';
    const meta = document.createElement('div'); meta.className = 'meta';
    const time = document.createElement('span'); time.textContent = d.toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'}); meta.appendChild(time);
    if (e.app) { const c = document.createElement('span'); c.className = 'chip'; c.textContent = e.app; meta.appendChild(c); }
    if (e.delivered === 'popup') { const p = document.createElement('span'); p.className = 'pop'; p.textContent = 'not typed'; meta.appendChild(p); }
    const t = document.createElement('div'); t.className = 't'; t.textContent = e.text;
    const b = document.createElement('button'); b.textContent = 'Copy'; b.onclick = () => copy(e.text, b);
    card.append(meta, b, t); list.appendChild(card);
  }
}
q.addEventListener('input', render); render();
</script></body></html>"""


def write_timeline_html():
    data = json.dumps(read_history(), ensure_ascii=False).replace("</", "<\\/")
    TIMELINE_HTML.write_text(TIMELINE_TEMPLATE.replace("__DATA__", data), encoding="utf-8")
    return TIMELINE_HTML


# --------------------------------------------------------------------------- helpers for the core
class VolumeDucker:
    """Turns the Mac's volume down while you dictate (Settings: duck_volume) and back up
    afterwards. osascript runs on its own thread, in order, so it never blocks dictation."""
    LEVEL = 0.3

    def __init__(self):
        self.saved = None
        self.q = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    @staticmethod
    def _osa(script):
        r = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=5)
        return r.stdout.strip()

    def _run(self):
        while True:
            what = self.q.get()
            try:
                if what == "duck" and self.saved is None:
                    vol = int(self._osa("output volume of (get volume settings)"))
                    self.saved = vol
                    self._osa(f"set volume output volume {int(vol * self.LEVEL)}")
                elif what == "restore" and self.saved is not None:
                    vol, self.saved = self.saved, None
                    self._osa(f"set volume output volume {vol}")
            except Exception as e:   # e.g. an output without volume control ("missing value")
                log.info("Volume %s skipped: %s", what, e)

    def duck(self):
        if CFG.get("duck_volume"):
            self.q.put("duck")

    def restore(self):
        self.q.put("restore")

    def restore_now(self):
        """On quit: put the volume back right away (the thread won't get to run)."""
        vol, self.saved = self.saved, None
        if vol is not None:
            try:
                self._osa(f"set volume output volume {vol}")
            except Exception:
                pass


def convert_audio_file(path):
    """Any audio/video file macOS can read -> 16 kHz mono WAV in a temp folder."""
    tmpdir = tempfile.mkdtemp(prefix="babel-file.")
    wav = os.path.join(tmpdir, "audio.wav")
    try:
        r = subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
                            str(path), wav], capture_output=True, text=True, timeout=900)
        if r.returncode != 0 or not os.path.exists(wav):
            raise RuntimeError((r.stderr or r.stdout).strip() or "afconvert failed")
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    return wav, tmpdir


def split_long(audio, sr, piece=300.0):
    """Long audio in ~5-minute pieces, each cut at the quietest moment of its last 10 s."""
    n, step, out, start = len(audio), int(piece * sr), [], 0
    while n - start > step:
        lo, hi = start + step - int(10 * sr), start + step
        win = max(1, int(0.1 * sr))
        best, cut = None, hi
        for i in range(lo, hi - win, win):
            level = float(np.abs(audio[i:i + win]).mean())
            if best is None or level < best:
                best, cut = level, i + win // 2
        out.append(audio[start:cut])
        start = cut
    out.append(audio[start:])
    return out


def now_ts():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")

# --------------------------------------------------------------------------- meetings
# Meeting transcripts: two tracks, your microphone ("You") and the call app's own sound
# ("Others", via a Core Audio process tap, macOS 14.2+). Each track is cut at pauses into
# chunks that the speech model transcribes while the call goes on. After the call a speaker
# model (pyannote community-1) splits "Others" into Speaker 1, 2, …
MEETING_MIN_MACOS = (14, 2)
# Call apps, by bundle id (a prefix ending in "." matches the app's helpers too) or process name.
MEETING_APPS = [
    ("Zoom", ("us.zoom.",)),
    ("Teams", ("com.microsoft.teams", "com.microsoft.teams2")),
    ("FaceTime", ("com.apple.FaceTime", "com.apple.avconferenced", "avconferenced")),
    ("Webex", ("com.cisco.webexmeetingsapp", "Cisco-Systems.Spark", "com.webex.")),
    ("Slack", ("com.tinyspeck.slackmacgap",)),
    ("Discord", ("com.hnc.Discord",)),
    ("WhatsApp", ("net.whatsapp.WhatsApp", "WhatsApp")),
    ("Telegram", ("ru.keepcoder.Telegram",)),
    ("Skype", ("com.skype.skype",)),
    ("Chrome", ("com.google.Chrome",)),
    ("Safari", ("com.apple.Safari", "com.apple.WebKit.GPU")),
    ("Firefox", ("org.mozilla.firefox", "org.mozilla.plugincontainer")),
    ("Arc", ("company.thebrowser.Browser",)),
    ("Edge", ("com.microsoft.edgemac",)),
    ("Brave", ("com.brave.Browser",)),
]


def meeting_app(bundle_id, name=""):
    """The call app a process belongs to ("Zoom"), or None."""
    b, n = str(bundle_id or ""), str(name or "")
    for app, ids in MEETING_APPS:
        for i in ids:
            if b == i or n == i or (i.endswith(".") and b.startswith(i)) or (b.startswith(i + ".") and "." in i):
                return app
    return None


def mac_version():
    import platform
    try:
        return tuple(int(x) for x in platform.mac_ver()[0].split(".")[:2])
    except ValueError:
        return (0, 0)


def meeting_supported():
    return sys.platform == "darwin" and mac_version() >= MEETING_MIN_MACOS


class CallDetector:
    """Decides when to ask "Transcribe this call?" from which call apps use the microphone.
    update() gets the set of call apps holding the mic and returns ("ask", app) or
    ("ended", app) events. It asks once per call; "Not now" holds until that app lets go."""
    SETTLE = 3.0       # the app must hold the mic this long (not just a quick check)
    GONE = 25.0        # the app let go this long: the call is over
    FORGET = 60.0      # after this long without the mic, a dismissed app may be asked again

    def __init__(self):
        self.since = {}        # app -> when it started holding the mic
        self.last_seen = {}    # app -> last time it held the mic
        self.asked = set()     # asked during this call
        self.meeting_app = None

    def update(self, now, apps, meeting_app=None):
        events = []
        self.meeting_app = meeting_app
        for a in apps:
            self.since.setdefault(a, now)
            self.last_seen[a] = now
        for a in list(self.last_seen):
            gone = now - self.last_seen[a]
            if a not in apps:
                self.since.pop(a, None)
                if a == meeting_app and gone >= self.GONE:
                    events.append(("ended", a))
                    self.meeting_app = None
                if gone >= self.FORGET:
                    self.last_seen.pop(a, None)
                    self.asked.discard(a)
        if meeting_app is None:
            for a in sorted(apps):
                if a not in self.asked and now - self.since.get(a, now) >= self.SETTLE:
                    self.asked.add(a)
                    events.append(("ask", a))
                    break
        return events


class Chunker:
    """Cuts a live track into pieces for the speech model, at pauses: after MIN seconds a
    pause of PAUSE seconds ends a piece; from TARGET on it cuts at the quietest moment of the
    last few seconds; at MAX it always cuts. Feed 16 kHz mono float32."""
    MIN, TARGET, MAX, PAUSE = 4.0, 15.0, 25.0, 0.8
    QUIET = 0.006       # RMS below this is a pause

    def __init__(self, sr=SAMPLE_RATE):
        self.sr = sr
        self.buf = np.zeros(0, dtype=np.float32)
        self.start = 0.0      # seconds since the meeting started, where buf begins

    def _rms(self, x):
        return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0

    def _quietest(self, lo, hi, win):
        best, at = None, hi
        step = max(1, win // 2)
        for i in range(max(0, lo), max(0, hi - win) + 1, step):
            r = self._rms(self.buf[i:i + win])
            if best is None or r < best:
                best, at = r, i + win // 2
        return at

    def feed(self, samples):
        """Returns [(start_s, end_s, audio), …] for the pieces that are complete."""
        self.buf = np.concatenate([self.buf, np.asarray(samples, dtype=np.float32).reshape(-1)])
        out, sr = [], self.sr
        while True:
            n = len(self.buf)
            secs = n / sr
            cut = None
            if secs >= self.MIN and self._rms(self.buf[n - int(self.PAUSE * sr):]) < self.QUIET:
                cut = n
            elif secs >= self.MAX:
                cut = self._quietest(n - int(10 * sr), n, int(0.3 * sr))
            elif secs >= self.TARGET:
                tail = self.buf[n - int(6 * sr):]
                win = int(0.3 * sr)
                quiet = min((self._rms(tail[i:i + win]) for i in range(0, len(tail) - win + 1, win // 2)), default=1)
                if quiet < self.QUIET * 1.5:
                    cut = self._quietest(n - int(6 * sr), n, win)
            if not cut:
                return out
            out.append(self._take(cut))

    def _take(self, cut):
        piece, self.buf = self.buf[:cut], self.buf[cut:]
        start = self.start
        self.start += len(piece) / self.sr
        return (round(start, 2), round(self.start, 2), piece)

    def flush(self):
        if len(self.buf) / self.sr < 0.5:
            self.start += len(self.buf) / self.sr
            self.buf = np.zeros(0, dtype=np.float32)
            return []
        return [self._take(len(self.buf))]


def has_speech(audio, level=0.012):
    """Worth sending to the speech model (it can invent words for silence)."""
    a = np.asarray(audio, dtype=np.float32)
    return len(a) > 0 and float(np.max(np.abs(a))) >= level


_WORD = re.compile(r"[\w']+", re.UNICODE)


def _words(text):
    return [w for w in _WORD.findall(_norm(text)) if len(w) > 1]


def echo_of(text, others):
    """True if `text` (heard by your mic) is mostly the other side, played by your speakers."""
    mine = _words(text)
    if not mine:
        return False
    theirs = set()
    for t in others:
        theirs.update(_words(t))
    same = sum(1 for w in mine if w in theirs)
    return same / len(mine) >= 0.6


class MeetingTurns:
    """The transcript: turns of {"s": speaker key, "t": start s, "e": end s, "x": text}.
    "you" is your mic, "others" the call; after the call "S1", "S2"… replace "others"."""
    SLACK = 3.0   # how far apart in time a mic turn and a call turn can be and still be an echo

    def __init__(self, turns=None, speakers=None):
        self.turns = list(turns or [])
        self.speakers = dict(speakers or {"you": "You", "others": "Others"})
        self.lock = threading.Lock()

    def _near(self, t, e, key):
        return [x["x"] for x in self.turns if x["s"] != "you" and x["t"] < e + self.SLACK and x["e"] > t - self.SLACK] \
            if key == "you" else [x for x in self.turns if x["s"] == "you" and x["t"] < e + self.SLACK and x["e"] > t - self.SLACK]

    def add(self, key, start, end, text):
        text = str(text or "").strip()
        if not text:
            return False
        with self.lock:
            if key == "you":
                if echo_of(text, self._near(start, end, "you")):
                    return False
            else:
                for mine in self._near(start, end, key):
                    if echo_of(mine["x"], [text]):
                        self.turns.remove(mine)
            self.turns.append({"s": key, "t": round(start, 2), "e": round(end, 2), "x": text})
            self.turns.sort(key=lambda x: (x["t"], x["s"] != "you"))
            return True

    def merged(self):
        """Back-to-back turns of the same speaker as one (for reading)."""
        out = []
        for x in sorted(self.turns, key=lambda x: x["t"]):
            if out and out[-1]["s"] == x["s"] and x["t"] - out[-1]["e"] < 2.5:
                out[-1] = dict(out[-1], e=x["e"], x=out[-1]["x"] + " " + x["x"])
            else:
                out.append(dict(x))
        return out

    def text(self):
        return "\n".join(f"{self.speakers.get(x['s'], x['s'])}: {x['x']}" for x in self.merged())


def speaker_segments(segments, min_len=0.4, gap=1.0, max_len=28.0):
    """Speaker model output [(start, end, label), …] -> pieces to transcribe, one speaker
    each: neighbours of one speaker joined, slivers dropped, long ones split. Labels become
    S1, S2… in order of first appearance."""
    names, out = {}, []
    for start, end, label in sorted(segments, key=lambda x: x[0]):
        key = names.setdefault(label, f"S{len(names) + 1}")
        if out and out[-1][2] == key and start - out[-1][1] <= gap:
            out[-1] = (out[-1][0], max(out[-1][1], end), key)
        else:
            out.append((start, end, key))
    pieces = []
    for start, end, key in out:
        if end - start < min_len:
            continue
        n = max(1, int(np.ceil((end - start) / max_len)))
        step = (end - start) / n
        pieces.extend((round(start + i * step, 2), round(start + (i + 1) * step, 2), key) for i in range(n))
    return pieces


def meeting_title(app):
    return f"{app} call" if app else "Meeting"


def install_extras(packages):
    """Install packages into Babel's environment without changing the speech engine's ones."""
    uv = APP_HOME / "runtime" / "bin" / "uv"
    py = APP_HOME / "runtime" / "venv" / "bin" / "python"
    if not uv.exists() or not py.exists():
        raise RuntimeError("Babel's environment isn't where it should be. Repair Babel and try again.")
    with tempfile.TemporaryDirectory() as tmp:
        cons = Path(tmp) / "engine.txt"
        cons.write_text("\n".join(ENGINE_PINS) + "\n", encoding="utf-8")
        r = subprocess.run([str(uv), "pip", "install", "--python", str(py), "-c", str(cons), *packages],
                           capture_output=True, text=True, timeout=1800)
    log.info("Installing %s: %s\n%s", packages, r.returncode, (r.stdout + r.stderr)[-3000:])
    if r.returncode != 0:
        raise RuntimeError("Couldn't install " + ", ".join(packages) + " (see the log).")
    import importlib
    importlib.invalidate_caches()


def extra_ready(module):
    import importlib.util
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def ensure_speaker_model(progress=None):
    """Download Babel's copy of the speaker model once; check every file it runs."""
    if SPEAKER_MODEL_DIR.is_dir() and check_speaker_model(SPEAKER_MODEL_DIR) is None:
        return SPEAKER_MODEL_DIR
    import tarfile
    import urllib.request
    tmp = SPEAKER_MODEL_DIR.with_name(SPEAKER_MODEL_DIR.name + ".download")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        if progress:
            progress("Downloading the speaker model (about 33 MB, once)…")
        tar_path = tmp / "model.tar.gz"
        req = urllib.request.Request(SPEAKER_MODEL_URL, headers={"User-Agent": f"Babel/{APP_VERSION}"})
        with urllib.request.urlopen(req, timeout=120) as r, open(tar_path, "wb") as f:
            shutil.copyfileobj(r, f)
        out = tmp / "model"
        with tarfile.open(tar_path) as t:
            for m in t.getmembers():
                if m.issym() or m.islnk() or os.path.isabs(m.name) or ".." in Path(m.name).parts:
                    raise RuntimeError("The speaker model download looks wrong.")
            try:
                t.extractall(out, filter="data")
            except tarfile.FilterError as e:
                raise RuntimeError(f"The speaker model download looks wrong ({e}).")
        problem = check_speaker_model(out)
        if problem:
            raise RuntimeError(f"The speaker model download isn't right: {problem}.")
        shutil.rmtree(SPEAKER_MODEL_DIR, ignore_errors=True)
        out.rename(SPEAKER_MODEL_DIR)
        return SPEAKER_MODEL_DIR
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_speaker_pipeline = None


def find_speakers(call_path, progress=None):
    """Who spoke when on the call track: [(start, end, label), …] (pyannote community-1)."""
    global _speaker_pipeline
    if not extra_ready("pyannote.audio"):
        if progress:
            progress("Getting the speaker model ready (once, a few minutes)…")
        install_extras(EXTRA_SPEAKERS)
    folder = ensure_speaker_model(progress)
    import soundfile as sf
    import torch
    if _speaker_pipeline is None:
        from pyannote.audio import Pipeline
        _speaker_pipeline = Pipeline.from_pretrained(str(folder))
        try:
            if torch.backends.mps.is_available() and CFG.get("device") != "cpu":
                _speaker_pipeline.to(torch.device("mps"))
        except Exception:
            log.warning("Speaker model: staying on the processor")
    audio, sr = sf.read(str(call_path), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if len(audio) < sr:
        return []
    wave = torch.from_numpy(np.ascontiguousarray(audio)).unsqueeze(0)
    try:
        out = _speaker_pipeline({"waveform": wave, "sample_rate": sr})
    except Exception:
        # some steps don't run on the graphics chip: once more on the processor
        log.exception("Speaker model failed on the graphics chip, trying the processor")
        _speaker_pipeline.to(torch.device("cpu"))
        out = _speaker_pipeline({"waveform": wave, "sample_rate": sr})
    ann = getattr(out, "exclusive_speaker_diarization", None) or getattr(out, "speaker_diarization", out)
    return [(float(seg.start), float(seg.end), str(label)) for seg, _, label in ann.itertracks(yield_label=True)]


class Meeting:
    """One meeting being transcribed: two tracks, their chunks, the turns so far.
    Audio arrives on capture threads; one thread writes it to disk and cuts the chunks;
    the dictation worker transcribes them in order. Saved to the history when it stops."""

    def __init__(self, app, dictation, processes=None):
        self.id = new_id()
        self.app = app or ""
        self.title = meeting_title(app)
        self.ts = now_ts()
        self.started = time.time()
        self.dictation = dictation
        self.processes = processes       # catap AudioProcess list to tap (None: all but Babel)
        self.turns = MeetingTurns()
        self.dir = MEETINGS_DIR / self.id
        self.inbox = queue.Queue()
        self.chunkers = {"you": Chunker(), "others": Chunker()}
        self.files = {}
        self.written = {"you": 0, "others": 0}     # samples written per track
        self.heard = {"you": 0.0, "others": 0.0}   # loudest sample per track
        self.pending = 0
        self.pending_lock = threading.Lock()
        self.stopping = False
        self.finished = False
        self.saved_id = None
        self.mic = None
        self.tap = None
        self.resamplers = {}
        self.silence_note = False
        self.error = None

    # ---- capture (macOS)
    def start(self):
        import soundfile as sf
        self.dir.mkdir(parents=True, exist_ok=True)
        for key in ("you", "others"):
            self.files[key] = sf.SoundFile(str(self.dir / f"{key}.flac"), "w", samplerate=SAMPLE_RATE,
                                           channels=1, format="FLAC", subtype="PCM_16")
        threading.Thread(target=self._pump, daemon=True).start()
        device, _missing = chosen_input_device()
        self.mic = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=device,
                                  callback=lambda data, frames, t, status: self.inbox.put(("you", data[:, 0].copy())))
        self.mic.start()
        import catap
        cb = (lambda buf: self.inbox.put(("others", buf)))
        if self.processes:
            self.tap = catap.record_processes(list(self.processes), mono=True, on_buffer=cb)
        else:
            me = catap.find_process_by_pid(os.getpid())
            self.tap = catap.record_system_audio(exclude=[me] if me else (), mono=True, on_buffer=cb)
        self.tap.start()
        self._save_live()

    def stop(self):
        """Stop recording. The last chunks are still transcribed; then it's saved."""
        if self.stopping:
            return
        self.stopping = True
        for s in (self.mic, self.tap):
            try:
                if s is not None:
                    s.stop()
                    if hasattr(s, "close"):
                        s.close()
            except Exception:
                log.exception("Stopping a meeting track")
        self.inbox.put(("end", None))

    def tap_silent(self):
        try:
            return bool(self.tap is not None and self.tap.captured_only_silence)
        except Exception:
            return False

    # ---- audio in, chunks out
    def _to_16k(self, buf):
        """A catap buffer (native rate, float or int PCM) as 16 kHz mono float32."""
        f = buf.format
        if f.is_float and f.bits_per_sample == 32:
            x = np.frombuffer(buf.data, dtype="<f4")
        elif f.is_float and f.bits_per_sample == 64:
            x = np.frombuffer(buf.data, dtype="<f8").astype(np.float32)
        elif f.is_signed_integer and f.bits_per_sample == 16:
            x = np.frombuffer(buf.data, dtype="<i2").astype(np.float32) / 32768.0
        elif f.is_signed_integer and f.bits_per_sample == 32:
            x = np.frombuffer(buf.data, dtype="<i4").astype(np.float32) / 2147483648.0
        else:
            return np.zeros(0, dtype=np.float32)
        if f.num_channels > 1:
            x = x.reshape(-1, f.num_channels).mean(axis=1)
        rate = int(round(f.sample_rate))
        if rate == SAMPLE_RATE:
            return x.astype(np.float32)
        import soxr
        rs = self.resamplers.get(rate)
        if rs is None:
            rs = self.resamplers[rate] = soxr.ResampleStream(rate, SAMPLE_RATE, 1, dtype="float32")
        return rs.resample_chunk(x.astype(np.float32))

    def feed(self, key, samples):
        """Write a track's audio and cut chunks; the first audio of a track is placed at the
        time it arrived, so both tracks line up."""
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if not len(samples):
            return
        if self.written[key] == 0:
            lead = int(max(0.0, self.elapsed() - len(samples) / SAMPLE_RATE) * SAMPLE_RATE)
            if lead:
                self._write(key, np.zeros(lead, dtype=np.float32))
                self.chunkers[key].start = lead / SAMPLE_RATE
        self._write(key, samples)
        self.heard[key] = max(self.heard[key], float(np.max(np.abs(samples))))
        for piece in self.chunkers[key].feed(samples):
            self._send(key, piece)

    def _write(self, key, samples):
        f = self.files.get(key)
        if f is not None:
            f.write(samples)
        self.written[key] += len(samples)

    def _send(self, key, piece):
        start, end, audio = piece
        if not has_speech(audio):
            return
        with self.pending_lock:
            self.pending += 1
        self.dictation.q.put(("meet", self, key, start, end, audio))

    def _pump(self):
        last_save = time.time()
        while True:
            key, data = self.inbox.get()
            try:
                if key == "end":
                    for k, c in self.chunkers.items():
                        for piece in c.flush():
                            self._send(k, piece)
                    for f in self.files.values():
                        f.close()
                    self.files = {}
                    self.chunk_done(count=False)
                    return
                self.feed(key, self._to_16k(data) if key == "others" else data)
                if time.time() - last_save > 30:
                    last_save = time.time()
                    self._save_live()
            except Exception:
                log.exception("Meeting audio")

    def elapsed(self):
        return time.time() - self.started

    # ---- transcripts in (dictation worker thread)
    def add(self, key, start, end, text):
        return self.turns.add(key, start, end, text)

    def chunk_done(self, count=True):
        with self.pending_lock:
            if count:
                self.pending -= 1
            done = self.stopping and self.pending <= 0 and not self.files and not self.finished
            if done:
                self.finished = True
        if done:
            self.finish()

    # ---- saving
    def entry(self):
        merged = self.turns.merged()
        seconds = round(max(self.written["you"], self.written["others"]) / SAMPLE_RATE, 1)
        return {"id": self.id, "ts": self.ts, "kind": "meeting", "app": self.app, "title": self.title,
                "text": self.turns.text(), "turns": merged, "speakers": dict(self.turns.speakers),
                "seconds": seconds, "delivered": "meeting"}

    def _save_live(self):
        try:
            MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
            tmp = MEETINGS_DIR / f"{self.id}.json.tmp"
            tmp.write_text(json.dumps(self.entry(), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, MEETINGS_DIR / f"{self.id}.json")
        except Exception:
            log.exception("Couldn't save the meeting so far")

    def finish(self):
        """Into the history (with its audio, per "Keep recordings"); then the speakers."""
        e = self.entry()
        call = self.dir / "others.flac"
        mine = self.dir / "you.flac"
        speakers = bool(CFG.get("meeting_speakers", True)) and self.heard["others"] >= 0.012 and \
            any(t["s"] == "others" for t in e["turns"])
        e["speakers_state"] = "pending" if speakers else "off"
        keep = AUDIO.planned(self.id)
        if keep:
            base = keep[:-len(".flac")]
            if call.exists() and self.heard["others"] > 0:
                e["audio"] = AUDIO.adopt(call, base + "-call.flac")
            if mine.exists() and self.heard["you"] > 0:
                e["audio_mic"] = AUDIO.adopt(mine, base + "-you.flac")
        e = {k: v for k, v in e.items() if v is not None}
        if e["turns"] or e.get("audio"):
            save_history(e)
            self.saved_id = self.id
            self.dictation.history_version += 1
            self.dictation.notes.put(f"{self.title} saved: it's in your history" +
                                     (". Sorting out the speakers…" if speakers else "."))
        else:
            self.dictation.notes.put("Nothing was said in that meeting, so nothing was saved.")
            speakers = False
        try:
            (MEETINGS_DIR / f"{self.id}.json").unlink()
        except FileNotFoundError:
            pass
        if speakers:
            src = AUDIO.path(e["audio"]) if e.get("audio") else call
            threading.Thread(target=self._speakers, args=(src,), daemon=True).start()
        else:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _speakers(self, call_path):
        """The speaker model in the background, then the worker transcribes each speaker's part."""
        try:
            segments = find_speakers(call_path, progress=self.dictation.notes.put)
            pieces = speaker_segments(segments)
            if not pieces:
                update_entry(self.id, speakers_state="done")
                self.dictation.history_version += 1
                shutil.rmtree(self.dir, ignore_errors=True)
                return
            self.dictation.q.put(("meet_speakers", self.id, str(call_path), pieces, str(self.dir)))
        except Exception as e:
            log.exception("Telling the speakers apart failed")
            update_entry(self.id, speakers_state="failed", speakers_error=str(e)[:200])
            self.dictation.history_version += 1
            self.dictation.notes.put("Couldn't tell the speakers apart; the meeting is saved as You and Others.")
            shutil.rmtree(self.dir, ignore_errors=True)

    def live(self):
        """For the windows while it runs."""
        merged = self.turns.merged()[-40:]
        return {"id": self.id, "app": self.app, "title": self.title, "seconds": int(self.elapsed()),
                "stopping": self.stopping, "speakers": dict(self.turns.speakers), "turns": merged}


def recover_meetings():
    """Meetings that were running when Babel stopped: into the history, as far as they got."""
    if not MEETINGS_DIR.is_dir():
        return 0
    n = 0
    for f in MEETINGS_DIR.glob("*.json"):
        try:
            e = json.loads(f.read_text(encoding="utf-8"))
            if e.get("turns") and not find_entry(e.get("id")):
                e["speakers_state"] = "off"
                e["recovered"] = True
                save_history(e)
                n += 1
            f.unlink()
        except Exception:
            log.exception("Couldn't recover %s", f)
    for d in MEETINGS_DIR.iterdir():
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
    return n


# The speaker model and the packages meeting mode needs, installed on first use into Babel's
# environment, next to the speech engine (whose versions they must not change).
EXTRA_CAPTURE = ["catap==0.6.2"]
EXTRA_SPEAKERS = ["pyannote.audio==4.2.0", "torchaudio==2.8.0", "torchcodec==0.7.0"]
ENGINE_PINS = ["torch==2.8.0", "numpy==2.4.6", "transformers==5.27.0", "huggingface_hub==2.5.0",
               "soundfile==0.14.0", "soxr==1.1.0", "librosa==0.11.0", "constriction==0.5.0"]
# pyannote/speaker-diarization-community-1 (CC BY 4.0), a copy published with Babel's releases
# (tools/mirror-speaker-model.py) so nobody needs a Hugging Face account. Every file it runs is
# checked against Hugging Face's own sha256 (revision 3533c8cf8e369892e6b79ff1bf80f7b0286a54ee).
SPEAKER_MODEL_URL = "https://github.com/smolwizard/babel/releases/download/speaker-model-1/speaker-model-1.tar.gz"
SPEAKER_MODEL_FILES = {
    "embedding/pytorch_model.bin": "6f10ff60898a1d185fa22e1d11e0bfa8a92efec811f11bca48cb8cafebefd929",
    "segmentation/pytorch_model.bin": "7ad24338d844fb95985486eb1a464e32d229f6d7a03c9abe60f978bacf3f816e",
    "plda/plda.npz": "9b77bcd840692710dd3496f62ecfeed8d8e5f002fd991b785079b244eab7d255",
    "plda/xvec_transform.npz": "325f1ce8e48f7e55e9c8aa47e05d2766b7c48c4b25b8de8dd751e7a4cc5fbe8f",
}
SPEAKER_PIPELINE = "pyannote.audio.pipelines.SpeakerDiarization"


def _sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_speaker_model(folder):
    """None if the model folder is the one Babel expects, else what's wrong."""
    folder = Path(folder)
    for rel, sha in SPEAKER_MODEL_FILES.items():
        p = folder / rel
        if not p.is_file():
            return f"{rel} is missing"
        if _sha256_file(p) != sha:
            return f"{rel} isn't the expected file"
    cfg = folder / "config.yaml"
    if not cfg.is_file():
        return "config.yaml is missing"
    try:
        import yaml
        conf = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    except Exception as e:
        return f"config.yaml can't be read ({e})"
    if not isinstance(conf, dict) or (conf.get("pipeline") or {}).get("name") != SPEAKER_PIPELINE:
        return "config.yaml names another pipeline"

    def values(x):
        if isinstance(x, dict):
            for v in x.values():
                yield from values(v)
        elif isinstance(x, list):
            for v in x:
                yield from values(v)
        else:
            yield x
    for v in values(conf.get("pipeline", {}).get("params", {})):
        if isinstance(v, str) and ("/" in v or "\\" in v) and not v.startswith("$model/"):
            return "config.yaml points outside the model"
    return None



# --------------------------------------------------------------------------- core
class Dictation:
    """Records and transcribes on a worker thread. Recovers by itself: if the worker
    stops responding or the model fails (e.g. after sleep), it's restarted (keeping the
    loaded model when the model wasn't the problem). Nothing you say is lost: each
    dictation is on disk while you speak (Spool) until its text is in the history, and one
    that can't be transcribed is kept there with its recording, to transcribe again."""

    def __init__(self):
        self.state = "loading"
        self.status = "Loading the speech model…"
        self.recorder = Recorder()
        self.target = (None, None, None)
        self.toasts = queue.Queue()      # transcripts with nowhere to go (shown on main thread)
        self.notes = queue.Queue()       # short messages for the on-screen pill
        self.history_version = 0
        self.nudge = False               # shortcut pressed while still loading
        self.cancel_note = None          # why the last recording was cancelled
        self.prepared = set()            # apps asked to expose their text fields
        self.gen = 0
        self.press_at = None             # shortcut pressed, recording not started yet
        self.busy_since = None
        self.busy_limit = 120
        self.audio_stale = False
        self.restarts = 0
        # Health checks: the worker answers a "ping" (and after a wake also runs the model on
        # a moment of silence). No answer in time means it's stuck, so it's restarted.
        self.ping_sent = None            # when the unanswered ping was sent
        self.ping_limit = 10
        self.next_ping = time.time() + 60
        self.last_watchdog = time.time()
        self.loading_since = time.time()
        self.load_failures = 0           # loads in a row that failed or hung
        self.retry_at = None             # when to try loading again after an error
        self.stop_requested_at = None    # shortcut released, worker hasn't stopped the mic yet
        self.engine = None
        self.engine_broken = False       # the model failed a check: the next restart loads it again
        self.inflight = None             # the dictation being transcribed: (spool, audio, rate, target, seconds)
        self.entry_lock = threading.Lock()
        self.mic_failures = 0            # the microphone didn't open, in a row
        self.relaunch_wanted = False     # the audio system is wedged: only a fresh start of Babel helps
        self.hands_free = False          # recording locked on (double-tap): no key is held
        self.paste_last_requested = False
        self.later = []                  # "transcribe again" / file jobs waiting for the mic to be free
        self.device_note_shown = False
        self.ducker = VolumeDucker()
        unsaved = sorted(UNSAVED_DIR.glob("*.f32")) if UNSAVED_DIR.is_dir() else []
        self.restart(first=True)
        if unsaved:
            threading.Thread(target=self._recover, args=(unsaved,), daemon=True).start()

    def _recover(self, files):
        """Recordings a previous run didn't get to transcribe: into the history, then transcribed."""
        ids = recover_unsaved(files)
        if ids:
            self.history_version += 1
            for entry_id in ids:
                self.q.put(("redo", entry_id, None))
            n = len(ids)
            self.notes.put(("A recording" if n == 1 else f"{n} recordings") +
                           " from before Babel restarted wasn't transcribed. Transcribing it now: "
                           "it'll be in your history.")

    def restart(self, first=False, reload=False):
        """Start a fresh worker. It keeps the loaded model if the model is fine and nobody is
        using it (the worker got stuck on the microphone, say): then Babel is ready again at
        once, instead of loading the model a second time."""
        self.gen += 1
        rec = getattr(self, "recorder", None)
        if rec is not None and not first and self.state == "recording":
            # Restarted while recording: what was said so far goes into the history, transcribed.
            rec.closed = True
            audio, rate = rec.audio()
            if audio.size >= rate * 0.3:
                threading.Thread(target=self._keep_failed, args=(rec.spool, audio, rate, self.target, None, True),
                                 daemon=True).start()
            elif rec.spool is not None:
                rec.spool.discard()
        # Closed in the background: a wedged audio system must not freeze the app.
        threading.Thread(target=self._close_quietly, args=(self.recorder,), daemon=True).start()
        self.recorder = Recorder()
        self.stop_requested_at = None
        # Meeting chunks waiting for the old worker go to the new one (nothing of a meeting is lost).
        carry = []
        old = getattr(self, "q", None)
        while old is not None and not old.empty():
            item = old.get_nowait()
            if isinstance(item, tuple) and item[0] in self.KEEP_JOBS:
                carry.append(item)
        self.q = queue.Queue()
        for item in carry:
            self.q.put(item)
        old = self.engine
        reuse = (not first and not reload and not self.engine_broken and old is not None
                 and getattr(old, "babel_ready", False) and not getattr(old, "babel_busy", False))
        self.engine_broken = False
        if old is not None and not reuse:
            old.close()           # the fast engine's babel-metal stops right away (it may be stuck)
        self.engine = old if reuse else Engine()
        inflight, self.inflight = self.inflight, None
        if inflight is not None and not first:
            # A transcription that hung: keep its recording in the history, to transcribe again.
            threading.Thread(target=self._keep_failed, args=inflight, daemon=True).start()
        self.press_at = None
        self.busy_since = None
        self.ping_sent = None
        self.retry_at = None
        self.hands_free = False
        self.ducker.restore()
        self.loading_since = time.time()
        if not first:
            self.restarts += 1
            log.warning("Restarting the speech engine (restart #%d, %s)", self.restarts,
                        "model kept" if reuse else "loading the model again")
        self._set("loading", "Loading the speech model…" if first else
                  "Getting ready again…" if reuse else "Restarting the speech model…")
        self.thread = threading.Thread(target=self._worker, args=(self.gen, self.q, self.engine, first), daemon=True)
        self.thread.start()

    @staticmethod
    def _close_quietly(recorder):
        try:
            recorder.stop()
        except Exception:
            pass

    def _rescue_stuck_recording(self):
        """The worker didn't stop the mic after the shortcut was released: keep what was
        recorded in the history straight away, start a fresh worker, and let it transcribe it."""
        rec = self.recorder
        audio, rate = rec.audio()
        log.warning("The recording didn't stop after the shortcut was released - rescuing %.1fs of audio",
                    audio.size / rate if rate else 0)
        self.audio_stale = True
        self.restart()               # keeps the recording and transcribes it (see restart)
        if audio.size >= rate * 0.3:
            self.notes.put("The microphone got stuck. Your recording is safe - transcribing it now.")
        else:
            self.notes.put("The microphone got stuck, so it was restarted. Try again.")

    def _keep_failed(self, spool, audio, sr, target, seconds=None, transcribe=False):
        """Put a recording that wasn't transcribed into the history ("Transcription failed",
        with Transcribe), whatever "Keep recordings" says. transcribe: and queue it to be
        transcribed (the text then shows in a toast). Its spool goes once it's saved."""
        entry_id = spool.id if spool is not None else new_id()
        try:
            if spool is not None:
                spool.close()
            target = target or (None, None, None)
            with self.entry_lock:
                if find_entry(entry_id) is not None:
                    return entry_id        # delivered meanwhile, after all
                rel = AUDIO.save(entry_id, audio, sr, AUDIO.rel_for(entry_id))
                if not rel:
                    log.warning("Couldn't keep the recording - it stays in %s for the next start", UNSAVED_DIR)
                    return None
                save_history({"id": entry_id, "ts": now_ts(), "text": "", "app": target[0] or "",
                              "bundle": target[2] or "", "seconds": seconds or round(audio.size / sr, 1),
                              "delivered": "failed", "failed": True, "audio": rel})
            if spool is not None:
                spool.discard()
            self.history_version += 1
            log.warning("Kept a %.1fs recording that wasn't transcribed (%s)", audio.size / sr, entry_id)
            if transcribe:
                self.q.put(("redo", entry_id, None))
            return entry_id
        except Exception:
            log.exception("Couldn't keep the recording that wasn't transcribed")
            return None

    # called from the key listener (main thread) - must return fast
    def fn_down(self):
        stopping = self.stop_requested_at is not None   # a quick second tap: the first is still stopping
        self.stop_requested_at = None
        if not self.thread.is_alive() or self.state == "error":
            self.restart()
            self.nudge = True
        elif self.state == "idle" or (self.state == "recording" and stopping):
            self.press_at = time.time()
            self.q.put("start")
        elif self.state == "loading":
            self.nudge = True

    def fn_up(self):
        self.hands_free = False
        if self.stop_requested_at is None:
            self.stop_requested_at = time.time()
        self.q.put("stop")

    def lock_hands_free(self):
        """Keep recording without the key held (double-tap, or shortcut + Space)."""
        if self.state == "recording" or self.press_at is not None:
            self.hands_free = True
            self.stop_requested_at = None
            log.info("Hands-free dictation")
            return True
        return False

    def cancel(self, why="shortcut"):
        """why: "shortcut" (another key was pressed with it) or "esc"."""
        self.hands_free = False
        self.q.put("cancel_esc" if why == "esc" else "cancel")

    def transcribe_again(self, entry_id, language=None):
        self.q.put(("redo", str(entry_id), language))

    def transcribe_file(self, path):
        """Convert in the background, then transcribe on the worker when the mic is free."""
        name = os.path.basename(str(path))

        def work():
            try:
                wav, tmpdir = convert_audio_file(path)
            except Exception as e:
                log.warning("Couldn't read %s: %s", path, e)
                self.notes.put(f"Babel can't read “{name}”. Try an audio file (m4a, mp3, wav, aiff, caf).")
                return
            self.notes.put(f"Transcribing “{name}”… it'll be in your history.")
            self.q.put(("file", wav, name, tmpdir))
        threading.Thread(target=work, daemon=True).start()

    def paste_last(self):
        """Type your last dictation again (Settings: paste_last)."""
        def work():
            try:
                import Quartz
                end = time.time() + 1.5     # wait until you let go of ⌃⌥ so they don't mix in
                while (time.time() < end and Quartz.CGEventSourceFlagsState(
                        Quartz.kCGEventSourceStateHIDSystemState) & GENERIC_MODS):
                    time.sleep(0.03)
            except Exception:
                pass
            last = next((e for e in reversed(read_history()) if e.get("text")), None)
            if last is None:
                self.notes.put("Nothing dictated yet.")
                return
            try:
                insert_text(last["text"] + (" " if CFG["trailing_space"] else ""))
            except Exception:
                log.exception("Paste last failed")
                self.toasts.put(last["text"])
        threading.Thread(target=work, daemon=True).start()

    def on_wake(self):
        self.audio_stale = True
        self.q.put("wake")
        # Check the model a few seconds after waking, before you need it.
        self.next_ping = min(self.next_ping, time.time() + 3)
        self.wake_check = True

    wake_check = False

    def _ping(self, now):
        check = self.wake_check
        self.wake_check = False
        self.ping_sent = now
        self.ping_limit = 45 if check else 10   # running the model can take a moment on CPU
        self.q.put("check" if check else "ping")

    def watchdog(self):
        """Called by the app ~10x a second."""
        now = time.time()
        if now - self.last_watchdog > 30:
            # The timer didn't run for a while: the Mac slept (sometimes without telling us).
            log.info("No timer for %.0fs - treating it as a wake from sleep", now - self.last_watchdog)
            self.on_wake()
        self.last_watchdog = now
        if self.state == "idle" and self.ping_sent is None and now >= self.next_ping:
            self._ping(now)
        if self.ping_sent and now - self.ping_sent > self.ping_limit:
            log.warning("The speech engine didn't answer a health check for %.0fs", now - self.ping_sent)
            self.restart()
            return
        if self.state == "loading" and now - self.loading_since > 240:
            log.warning("Loading the speech model hung for %.0fs", now - self.loading_since)
            self.load_failures += 1
            self.restart(reload=True)
            return
        if self.state == "error":
            if self.retry_at is None:
                # Try again by itself: 15 s, 30 s, 1 min… up to every 5 minutes.
                self.retry_at = now + min(300, 15 * 2 ** min(self.load_failures, 5))
            elif now >= self.retry_at:
                log.info("Trying to load the speech model again")
                self.restart(reload=True)
            return
        if (self.state == "recording" and self.stop_requested_at is not None
                and now - self.stop_requested_at > 4):
            self._rescue_stuck_recording()
            return
        if (self.press_at and self.state == "idle" and self.ping_sent is None
                and now - self.press_at > self.PRESS_LIMIT):
            log.warning("The speech engine didn't respond to the shortcut")
            self.restart()
            self.nudge = True
        elif self.state == "transcribing" and self.busy_since and now - self.busy_since > self.busy_limit:
            log.warning("Transcription hung for %.0fs", now - self.busy_since)
            self.notes.put("The speech model got stuck, so it's restarting. Your recording is kept: "
                           "click Transcribe in the history.")
            self.restart(reload=True)
        elif self.state not in ("error", "loading") and not self.thread.is_alive():
            log.warning("The speech engine stopped unexpectedly")
            self.restart()
        elif (self.state == "recording" and not self.recorder.restarted and
              now - self.recorder.started > 0.8 and self.recorder.callbacks == 0):
            self.recorder.restarted = True
            self.q.put("mic_restart")
        elif (self.state == "recording" and self.hands_free and self.stop_requested_at is None
              and now - self.recorder.last_sound > self.HANDS_FREE_SILENCE):
            log.info("Hands-free dictation heard nothing for %.0f minutes - finishing it",
                     self.HANDS_FREE_SILENCE / 60)
            self.notes.put("Hands-free dictation stopped: nothing was said for 10 minutes.")
            self.fn_up()

    HANDS_FREE_SILENCE = 600

    def _set(self, state, status):
        self.state, self.status = state, status

    def refresh_idle_status(self):
        dev = {"metal": "GPU, fast engine", "mps": "GPU"}.get(self.engine.device, "CPU")
        self._set("idle", f"Hold {hotkey_name(short=True)} to dictate · {dev}")

    @staticmethod
    def _transcribe(engine, audio, sr, language=None):
        """The model, marked busy while it runs (a restart never reuses a model that's busy)."""
        engine.babel_busy = True
        try:
            return engine.transcribe(audio, sr, language) if language else engine.transcribe(audio, sr)
        finally:
            engine.babel_busy = False

    @staticmethod
    def _load(engine):
        engine.babel_busy = True
        try:
            engine.babel_ready = False
            engine.load()
            engine.babel_ready = True
        finally:
            engine.babel_busy = False

    def _worker(self, gen, q, engine, first=False):
        if not getattr(engine, "babel_ready", False):
            try:
                self._load(engine)
            except Exception as e:
                log.exception("Model failed to load")
                if gen == self.gen:
                    self.load_failures += 1
                    self.retry_at = None
                    self._set("error", f"The speech model couldn't load ({e}). "
                                       f"Press {hotkey_name(short=True)} to try again.")
                return
        if gen != self.gen:
            return
        self.load_failures = 0
        if first:
            self._warm_mic()
        kept = []
        while not q.empty():  # drop presses made while loading (but not meeting work)
            item = q.get_nowait()
            if isinstance(item, tuple) and item[0] in self.KEEP_JOBS:
                kept.append(item)
        for item in kept:
            q.put(item)
        self.refresh_idle_status()

        while gen == self.gen:
            cmd = q.get()
            if gen != self.gen:
                return
            try:
                if cmd == "start" and self.state == "idle":
                    self.press_at = None
                    self.target = frontmost_app()
                    self._prepare(self.target[1])
                    rec = self.recorder
                    if self.audio_stale:
                        self.audio_stale = False
                        if not reset_audio():
                            self._mic_failed(gen)
                            continue
                    try:
                        rec.start()
                    except Exception:
                        self._mic_failed(gen)
                        continue
                    if gen != self.gen:      # given up on while the mic was opening
                        rec.stop()
                        return
                    self.mic_failures = 0
                    try:
                        rec.spool = Spool(rec, self.target[0], self.target[2])
                    except Exception:
                        log.exception("Couldn't write the recording to disk - recording in memory only")
                    engine.start_warming()
                    self._set("recording", f"Listening… release {hotkey_name(short=True)} to finish")
                    play("Tink")
                    self.ducker.duck()
                    if self.recorder.device_missing and not self.device_note_shown:
                        self.device_note_shown = True
                        self.notes.put(f"“{CFG.get('input_device')}” isn't connected, so Babel uses the Mac's default microphone.")
                elif cmd == "mic_restart" and self.state == "recording":
                    log.warning("Microphone delivered nothing - reopening it")
                    self.recorder.restart_stream()
                elif cmd == "wake" and self.state == "idle":
                    self.audio_stale = False
                    reset_audio()
                elif cmd in ("ping", "check"):
                    if cmd == "check" and self.state == "idle":
                        # The GPU can lose the model during a long sleep: try it once.
                        try:
                            self._transcribe(engine, np.zeros(SAMPLE_RATE // 2, dtype=np.float32), SAMPLE_RATE)
                            log.info("Health check after wake: model OK")
                        except Exception:
                            log.exception("Model broken after wake - starting a fresh one")
                            self.engine_broken = True
                            self.ping_limit = 0      # the watchdog restarts it right away
                            continue
                    if gen == self.gen:
                        self.ping_sent = None
                        self.next_ping = time.time() + 60
                elif cmd in ("cancel", "cancel_esc") and self.state == "recording":
                    engine.stop_warming()
                    self.recorder.stop()
                    if self.recorder.spool is not None:
                        self.recorder.spool.discard()
                    self.ducker.restore()
                    self.cancel_note = ("Cancelled - nothing was typed" if cmd == "cancel_esc" else
                                        f"Cancelled - you used {hotkey_name(short=True)} "
                                        f"as part of a shortcut")
                    self.refresh_idle_status()
                elif cmd == "stop" and self.state == "recording":
                    self._finish(gen)
                elif isinstance(cmd, tuple):
                    if self.state != "idle":
                        self.later.append(cmd)      # after this dictation
                    elif cmd[0] == "redo":
                        self._redo(gen, cmd[1], cmd[2])
                    elif cmd[0] == "file":
                        self._file(gen, *cmd[1:])
                    elif cmd[0] == "meet":
                        self._meet_chunk(*cmd[1:])
                    elif cmd[0] == "meet_speakers":
                        self._meet_speakers(gen, *cmd[1:])
                if cmd == "stop" and gen == self.gen:
                    self.stop_requested_at = None
                if self.later and self.state == "idle" and gen == self.gen:
                    q.put(self.later.pop(0))
            except Exception as e:
                log.exception("Dictation error")
                try:
                    self.recorder.stop()
                except Exception:
                    pass
                self.press_at = None
                self.busy_since = None
                self.ducker.restore()
                if gen == self.gen:
                    self.notes.put(f"Something went wrong ({e}). Try again.")
                    self.refresh_idle_status()

    def _mic_failed(self, gen):
        """The microphone didn't open (in time). Twice in a row means the audio system is
        wedged, which only a fresh start of Babel fixes (the app does that when you're idle)."""
        log.warning("The microphone didn't start", exc_info=True)
        self.press_at = None
        self.audio_stale = True
        self.mic_failures += 1
        if gen != self.gen:
            return
        if self.mic_failures >= 2:
            self.relaunch_wanted = True
            self.notes.put("The Mac's audio system isn't responding, so Babel restarts itself. One moment.")
        else:
            self.notes.put("The microphone didn't respond. Try again in a moment.")
        self.refresh_idle_status()

    TAP_SECONDS = 0.3   # a press shorter than this is a tap (two taps: hands-free)
    # The worker didn't start recording after a press: stuck. Longer than resetting the audio
    # system and opening the mic may take (both bounded), so those report for themselves.
    PRESS_LIMIT = 9.5
    KEEP_JOBS = ("meet", "meet_speakers", "redo", "file")   # survive a restart of the worker

    def _meet_chunk(self, meeting, key, start, end, audio):
        """One piece of a meeting track: transcribed quietly (the menu bar icon doesn't change)."""
        try:
            self.busy_limit = 60 + 3 * (len(audio) / SAMPLE_RATE)
            self.busy_since = time.time()
            text = self._transcribe(self.engine, audio, SAMPLE_RATE)
            text = apply_words(text or "", dict(CFG, snippets=[], spoken_commands=False))
            meeting.add(key, start, end, text)
        except Exception:
            log.exception("Meeting chunk failed")
        finally:
            self.busy_since = None
            meeting.chunk_done()

    def _meet_speakers(self, gen, entry_id, call_path, pieces, workdir):
        """After the call: transcribe each speaker's part of the call track, then put the
        speakers into the saved meeting in place of "Others"."""
        import soundfile as sf
        try:
            e = find_entry(entry_id)
            if e is None:
                return
            turns = MeetingTurns([t for t in e.get("turns", []) if t.get("s") == "you"], e.get("speakers"))
            names = dict(turns.speakers)
            with sf.SoundFile(call_path) as f:
                sr = f.samplerate
                for start, end, key in pieces:
                    if gen != self.gen:
                        return
                    f.seek(int(start * sr))
                    audio = f.read(int((end - start) * sr), dtype="float32", always_2d=False)
                    if not has_speech(audio):
                        continue
                    self.busy_limit = 60 + 3 * (len(audio) / sr)
                    self.busy_since = time.time()
                    text = self._transcribe(self.engine, audio, sr)
                    text = apply_words(text or "", dict(CFG, snippets=[], spoken_commands=False))
                    if text and turns.add(key, start, end, text):
                        names.setdefault(key, f"Speaker {key[1:]}")
            self.busy_since = None
            turns.speakers = {k: v for k, v in names.items() if k != "others"}
            if not any(t["s"] not in ("you", "others") for t in turns.turns):
                update_entry(entry_id, speakers_state="done")
            else:
                update_entry(entry_id, turns=turns.merged(), speakers=turns.speakers, text=turns.text(),
                             speakers_state="done", speakers_error=None)
                n = len({t["s"] for t in turns.turns if t["s"] != "you"})
                self.notes.put(f"Speakers sorted: you and {n} other{'s' if n != 1 else ''}. Rename them in your history.")
            self.history_version += 1
        except Exception as e:
            log.exception("Speaker transcription failed")
            update_entry(entry_id, speakers_state="failed", speakers_error=str(e)[:200])
            self.history_version += 1
        finally:
            self.busy_since = None
            shutil.rmtree(workdir, ignore_errors=True)

    def _finish(self, gen):
        rec = self.recorder
        held = time.time() - rec.started
        audio, sr = rec.stop()
        self.ducker.restore()
        if gen != self.gen:
            return   # the mic hung and the watchdog already rescued this recording
        self._set("transcribing", "Transcribing…")   # the mic is off: never "Listening" from here on
        if rec.close_hung:
            self.audio_stale = True                  # reset the audio system before the next one
        shortest = CFG["min_hold_seconds"]
        if CFG.get("hands_free") == "double_tap":
            shortest = max(shortest, self.TAP_SECONDS)   # the first tap of a double-tap isn't a dictation
        if held < shortest or audio.size < sr * 0.2:
            if rec.spool is not None:
                rec.spool.discard()
            self.refresh_idle_status()
            return
        try:
            self._deliver(gen, audio, sr, rec.spool)
        except Exception:
            # Whatever went wrong, the recording stays: in the history, to transcribe again.
            if gen == self.gen and self.inflight is not None:
                self.inflight = None
                self._keep_failed(rec.spool, audio, sr, self.target)
            raise

    def _deliver(self, gen, audio, sr, spool=None):
        """Transcribe a finished recording and put the text where you're typing. spool: the
        recording on disk, removed once the text is saved."""
        if not np.any(audio):
            # pure digital silence: the mic wasn't really delivering (typical right after wake)
            if spool is not None:
                spool.discard()
            reset_audio()
            self.notes.put("The microphone wasn't ready, so nothing was recorded. It's fixed now - try again.")
            self.refresh_idle_status()
            return
        play("Pop")
        seconds = round(audio.size / sr, 1)
        self.busy_limit = 60 + 3 * seconds
        self.busy_since = time.time()
        self._set("transcribing", "Transcribing…")
        t0 = time.time()
        engine = self.engine
        entry_id = spool.id if spool is not None else new_id()
        if gen == self.gen:
            self.inflight = (spool, audio, sr, self.target, seconds)
        try:
            text = self._transcribe(engine, audio, sr)
        except Exception:
            log.exception("Transcription failed - reloading the model and trying again")
            if gen == self.gen:
                self._set("transcribing", "Reloading the speech model…")
            self.busy_since = time.time()
            try:
                self._load(engine)
                text = self._transcribe(engine, audio, sr)
            except Exception:
                # Keep the recording, so it can be retried from the history.
                log.exception("Transcription failed twice - the recording is kept for a retry")
                if gen == self.gen:
                    self.inflight = None
                if self._keep_failed(spool, audio, sr, self.target, seconds) is None:
                    raise
                self.busy_since = None
                self.next_ping = 0          # check the engine right away
                if gen == self.gen:
                    self.notes.put("Transcription failed. Your recording is kept: click Transcribe in the history.")
                    self.refresh_idle_status()
                return
        log.info("%.1fs audio -> %.2fs transcribe", seconds, time.time() - t0)
        raw = text
        try:
            text = apply_words(text)
        except Exception:
            log.exception("Dictionary/snippets failed - typing what was heard")
            text = raw
        extra = {"raw": raw} if text != raw else {}
        abandoned = gen != self.gen   # the watchdog gave up on us and started a new engine
        if gen == self.gen:
            self.busy_since = None
        if not text:
            if not abandoned:
                self.inflight = None
                if spool is not None:
                    spool.discard()
                self.notes.put("Didn't catch anything")
                self.refresh_idle_status()
            return
        rel = AUDIO.planned(entry_id)     # written after typing, so it never delays your text
        if rel:
            extra["audio"] = rel
        if abandoned:
            # The watchdog gave up on this one and kept the recording in the history: fill it in.
            with self.entry_lock:
                if find_entry(entry_id) is not None:
                    update_entry(entry_id, text=text, failed=None, delivered="popup", **extra)
                    rel = None            # its recording is already kept
                else:
                    save_history(dict({
                        "id": entry_id, "ts": now_ts(),
                        "text": text, "app": "", "seconds": seconds, "delivered": "popup",
                    }, **extra))
            self.history_version += 1
            self.toasts.put(text)
            if rel:
                AUDIO.save(entry_id, audio, sr, rel)
            if spool is not None:
                spool.discard()
            return

        # Where are you now? (You may have clicked into another app or field
        # while talking or while it was transcribing.)
        front = frontmost_app()
        if front[1]:
            if self._prepare(front[1]):
                time.sleep(0.25)   # give a browser/Electron app a moment to expose its fields
            self.target = front
        app_name, pid, bundle = self.target
        mode = CFG.get("delivery", "auto")
        if mode == "popup":
            delivered = "popup"
        elif mode == "type":
            delivered = "type"
        else:
            target = has_text_target(pid)
            if target is False and pid:
                # Apps that build their accessibility lazily (browsers, Electron) can say
                # "no field" the first time: nudge them and look once more.
                prepare_accessibility(pid)
                time.sleep(0.3)
                target = has_text_target(pid)
            delivered = "popup" if target is False else "type"

        # Save first, so nothing is lost even if typing fails.
        entry = dict({
            "id": entry_id, "ts": now_ts(),
            "text": text, "app": app_name or "", "bundle": bundle or "", "seconds": seconds, "delivered": delivered,
        }, **extra)
        with self.entry_lock:
            if gen != self.gen and find_entry(entry_id) is not None:
                # restarted meanwhile, and the recording was kept as "failed": fill that in
                update_entry(entry_id, **dict(entry, id=None, ts=None, failed=None))
            else:
                save_history(entry)
        if gen == self.gen:
            self.inflight = None
        self.history_version += 1
        if spool is not None and not rel:
            spool.discard()               # the text is saved (with a recording: after it's written)

        if delivered == "type":
            try:
                insert_text(text + (" " if CFG["trailing_space"] else ""))
            except Exception:
                log.exception("Typing failed, showing toast instead")
                delivered = "popup"
        if delivered == "popup":
            self.toasts.put(text)
        if rel:
            AUDIO.save(entry_id, audio, sr, rel)
            self.history_version += 1     # the ▶ button appears once the file is there
            if spool is not None:
                spool.discard()
        self.refresh_idle_status()

    def _redo(self, gen, entry_id, language):
        """Transcribe a kept recording again (another language, or a failed one)."""
        e = find_entry(entry_id)
        if not e or not e.get("audio") or not AUDIO.exists(e["audio"]):
            self.notes.put("That recording isn't kept any more.")
            return
        audio, sr = AUDIO.load(e["audio"])
        self.busy_limit = 60 + 3 * (len(audio) / sr)
        self.busy_since = time.time()
        self._set("transcribing", "Transcribing again…")
        try:
            text = self._transcribe(self.engine, audio, sr, language or None)
        finally:
            if gen == self.gen:
                self.busy_since = None
        text = apply_words(text) if text else ""
        if e.get("failed"):
            if text:
                keep = int(CFG.get("keep_audio_days", 14)) != 0
                update_entry(entry_id, text=text, raw=None, failed=None, recovered=None, delivered="popup",
                             audio=None if not keep else e["audio"])
                if not keep:
                    AUDIO.delete(e["audio"])   # it was only kept until it was transcribed
                self.toasts.put(text)
            else:
                self.notes.put("Still nothing heard in that recording.")
        else:
            update_entry(entry_id, alt=text, alt_lang=language or CFG.get("language", "auto"))
        self.history_version += 1
        if gen == self.gen:
            self.refresh_idle_status()

    def _file(self, gen, wav, name, tmpdir):
        """Transcribe an audio file (converted by transcribe_file) into the history."""
        try:
            import soundfile as sf
            audio, sr = sf.read(wav, dtype="float32", always_2d=False)
            seconds = round(len(audio) / sr, 1)
            pieces = split_long(audio, sr)
            texts = []
            for i, piece in enumerate(pieces):
                if gen != self.gen:
                    return
                self.busy_limit = 60 + 3 * (len(piece) / sr)
                self.busy_since = time.time()
                part = f" ({i + 1}/{len(pieces)})" if len(pieces) > 1 else ""
                self._set("transcribing", f"Transcribing {name}{part}…")
                t = self._transcribe(self.engine, piece, sr)
                if t:
                    texts.append(t.strip())
            self.busy_since = None
            text = apply_words(" ".join(texts), dict(CFG, snippets=[], spoken_commands=False))
            if not text:
                self.notes.put(f"No speech found in “{name}”.")
                return
            save_history({"ts": now_ts(), "text": text, "app": f"File: {name}",
                          "seconds": seconds, "delivered": "file"})
            self.history_version += 1
            self.notes.put(f"“{name}” is transcribed: it's in your history.")
        finally:
            self.busy_since = None
            shutil.rmtree(tmpdir, ignore_errors=True)
            if gen == self.gen:
                self.refresh_idle_status()

    def _prepare(self, pid):
        """Ask the app to expose its text fields. Returns True if it was just asked."""
        if pid and pid not in self.prepared:
            self.prepared.add(pid)
            prepare_accessibility(pid)
            return True
        return False

    def _warm_mic(self):
        """Open the mic once at startup so macOS asks for permission now."""
        try:
            s = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32")
            s.start()
            time.sleep(0.1)
            s.stop()
            s.close()
        except Exception as e:
            log.warning("Mic check failed: %s", e)


# --------------------------------------------------------------------------- fn key
class HotkeyListener:
    """Watches your dictation shortcut with a Quartz event tap (needs Accessibility).

    Mouse clicks never cancel a dictation. Pressing another key while holding a
    modifier shortcut (e.g. fn+F1, Right ⌘+C) cancels it, because that's a shortcut."""

    def __init__(self, dictation):
        self.d = dictation
        self.tap = None
        self.held = False
        self.recording = False      # waiting for the user to press a new shortcut
        self.record_started = 0.0
        self.rec_candidate = None
        self.result = None          # (hotkey or None, error) from the last recording
        self.swallow_up = set()
        self.press_time = 0.0
        self.last_tap_end = None    # when the last short tap ended (double-tap: hands-free)
        self.pending_lock = False   # this press is the second tap
        self.ignore_release = False # this press finished a hands-free dictation

    # ---- pressing and releasing the shortcut
    def _press(self):
        now = time.time()
        if self.d.hands_free:
            # A press while hands-free finishes the dictation; its release does nothing.
            self.held, self.ignore_release = True, True
            self.d.fn_up()
            return
        self.held = True
        self.press_time = now
        self.pending_lock = (CFG.get("hands_free") == "double_tap" and self.last_tap_end is not None
                             and now - self.last_tap_end < 0.35)
        self.d.fn_down()

    def _release(self):
        now = time.time()
        self.held = False
        if self.ignore_release:
            self.ignore_release = False
            return
        short = now - self.press_time < Dictation.TAP_SECONDS
        if self.pending_lock and short:
            self.pending_lock, self.last_tap_end = False, None
            if self.d.lock_hands_free():
                return
        self.pending_lock = False
        self.last_tap_end = now if short else None
        self.d.fn_up()

    def _paste_last_match(self, code, flags):
        mods = PASTE_LAST.get(CFG.get("paste_last"))
        return mods is not None and code == V_KEYCODE and (flags & GENERIC_MODS) == mods

    def start(self):
        import Quartz
        mask = ((1 << Quartz.kCGEventFlagsChanged) |
                (1 << Quartz.kCGEventKeyDown) |
                (1 << Quartz.kCGEventKeyUp) |
                (1 << NX_SYSDEFINED))
        self.tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap,
            Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionDefault,
            mask,
            self._callback,
            None,
        )
        if self.tap is None:
            return False
        source = Quartz.CFMachPortCreateRunLoopSource(None, self.tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetMain(), source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(self.tap, True)
        self._source = source
        log.info("shortcut listener active (%s)", hotkey_name())
        return True

    def healthy(self):
        """macOS can switch the listener off (after sleep, or if the app was busy)."""
        import Quartz
        if self.tap is None:
            return False
        try:
            if not Quartz.CFMachPortIsValid(self.tap):
                return False
            if not Quartz.CGEventTapIsEnabled(self.tap):
                Quartz.CGEventTapEnable(self.tap, True)
                return bool(Quartz.CGEventTapIsEnabled(self.tap))
            return True
        except Exception:
            log.exception("listener check failed")
            return False

    def restart(self):
        import Quartz
        log.warning("Shortcut listener was switched off - restarting it")
        try:
            if getattr(self, "_source", None) is not None:
                Quartz.CFRunLoopRemoveSource(Quartz.CFRunLoopGetMain(), self._source,
                                             Quartz.kCFRunLoopCommonModes)
            if self.tap is not None:
                Quartz.CFMachPortInvalidate(self.tap)
        except Exception:
            pass
        self.tap, self._source = None, None
        if self.held:
            self.held = False
            self.d.fn_up()
        return self.start()

    # ---- recording a new shortcut (from Settings)
    def begin_record(self):
        if self.held or self.d.hands_free:
            self.held = False
            self.d.fn_up()
        self.recording = True
        self.record_started = time.time()
        self.rec_candidate = None
        self.result = None

    def cancel_record(self, error=""):
        if self.recording:
            self.recording = False
            self.result = (None, error)

    def _finish_record(self, hk, error=None):
        self.recording = False
        self.result = (None, error) if error else (hk, "")

    def _record(self, etype, event, code, flags):
        import Quartz
        if etype == Quartz.kCGEventFlagsChanged:
            if code in MOD_KEYS:
                if flags & MOD_KEYS[code][2]:
                    self.rec_candidate = code
                elif self.rec_candidate == code:
                    self._finish_record({"kind": "mod", "code": code})
            return event
        if etype == Quartz.kCGEventKeyDown:
            self.rec_candidate = None   # a modifier + key combination, not the modifier alone
            if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
                return None
            self.swallow_up.add(code)
            mods = flags & GENERIC_MODS
            if code == ESC_KEYCODE and not mods:
                self.cancel_record()
                return None
            hk = {"kind": "key", "code": code, "mods": mods, "name": mods_label(mods) + key_label(event, code)}
            self._finish_record(hk, hotkey_problem(hk))
            return None
        if etype == Quartz.kCGEventKeyUp and code in self.swallow_up:
            self.swallow_up.discard(code)
            return None
        return event

    # ---- the event tap
    def _callback(self, proxy, etype, event, refcon):
        import Quartz
        try:
            if etype in (Quartz.kCGEventTapDisabledByTimeout,
                         Quartz.kCGEventTapDisabledByUserInput):
                Quartz.CGEventTapEnable(self.tap, True)
                return event
            code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
            flags = Quartz.CGEventGetFlags(event)
            if self.recording:
                return self._record(etype, event, code, flags)
            hk = CFG["hotkey"]

            if etype == Quartz.kCGEventFlagsChanged:
                if hk["kind"] == "mod" and code == hk["code"]:
                    down = bool(flags & MOD_KEYS[code][2])
                    if down and not self.held:
                        self._press()
                    elif not down and self.held:
                        self._release()
                return event

            if etype == Quartz.kCGEventKeyDown:
                recording = self.d.state == "recording" and (self.held or self.d.hands_free)
                if code == ESC_KEYCODE and recording:
                    # Esc cancels the recording: nothing typed, nothing saved.
                    self.d.cancel("esc")
                    if self.held:
                        self.ignore_release = True
                    self.swallow_up.add(code)
                    return None
                if (hk["kind"] == "mod" and self.held and code == SPACE_KEYCODE
                        and CFG.get("hands_free") == "chord" and self.d.state == "recording"):
                    # Shortcut + Space: keep recording after you let go.
                    if self.d.lock_hands_free():
                        self.ignore_release = True
                    self.swallow_up.add(code)
                    return None
                if not self.held and not self.d.hands_free and self._paste_last_match(code, flags):
                    if not Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
                        self.d.paste_last_requested = True
                    self.swallow_up.add(code)
                    return None
                if hk["kind"] == "key":
                    if code == hk["code"] and (self.held or (flags & GENERIC_MODS) == hk.get("mods", 0)):
                        if not self.held:
                            self._press()
                        return None          # don't type the shortcut key itself
                    return event
                if self.held:
                    self.d.cancel()          # e.g. fn+F1, Right ⌘+C: a shortcut, not a dictation
                return event

            if etype == Quartz.kCGEventKeyUp:
                if code in self.swallow_up:
                    self.swallow_up.discard(code)
                    return None
                if hk["kind"] == "key" and self.held and code == hk["code"]:
                    self._release()
                    return None
                return event

            if etype == NX_SYSDEFINED and self.held and hk["kind"] == "mod":
                # Mouse clicks also arrive here (subtype 7) - those must NOT cancel.
                # Only media keys (subtype 8: brightness, volume…) count as a shortcut.
                if system_event_subtype(event) == 8:
                    self.d.cancel()
            return event
        except Exception:
            log.exception("key callback error")
            return event

    def check_still_held(self):
        """Safety net, called ~10x a second while recording: if macOS dropped the
        key-release event, stop anyway instead of recording forever."""
        if not self.held:
            return
        import Quartz
        hk = CFG["hotkey"]
        state = Quartz.kCGEventSourceStateHIDSystemState
        pressed = bool(Quartz.CGEventSourceKeyState(state, hk["code"]))
        if hk["kind"] == "mod":
            pressed = pressed or bool(Quartz.CGEventSourceFlagsState(state) & MOD_KEYS[hk["code"]][2])
        if pressed:
            self.release_misses = 0
            return
        self.release_misses = getattr(self, "release_misses", 0) + 1
        if self.release_misses >= 3:
            self.release_misses = 0
            if self.d.hands_free or self.ignore_release:
                self.held, self.ignore_release = False, False   # hands-free: letting go is fine
                return
            log.info("Shortcut release was missed - stopping the recording")
            self.held = False
            self.d.fn_up()


FnKeyListener = HotkeyListener


def system_event_subtype(event):
    try:
        from AppKit import NSEvent
        return int(NSEvent.eventWithCGEvent_(event).subtype())
    except Exception:
        return -1


def key_label(event, code):
    if code in FKEYS:
        return FKEYS[code]
    if code in SPECIAL_KEYS:
        return SPECIAL_KEYS[code]
    try:
        from AppKit import NSEvent
        ch = str(NSEvent.eventWithCGEvent_(event).charactersIgnoringModifiers() or "").strip()
        if ch:
            return ch.upper()
    except Exception:
        pass
    return f"Key {code}"


def ask_accessibility():
    try:
        AS = _ax()
        return bool(AS.AXIsProcessTrustedWithOptions({AS.kAXTrustedCheckOptionPrompt: True}))
    except Exception as e:
        log.warning("Accessibility check unavailable: %s", e)
        return False


# --------------------------------------------------------------------------- app bundle helpers
def running_as_bundle():
    try:
        from Foundation import NSBundle
        return str(NSBundle.mainBundle().bundleIdentifier() or "") == BUNDLE_ID
    except Exception:
        return False


def bundle_path():
    if os.environ.get("BABEL_APP_BUNDLE"):
        return os.environ["BABEL_APP_BUNDLE"]
    if running_as_bundle():
        from Foundation import NSBundle
        return str(NSBundle.mainBundle().bundlePath())
    return str(DEFAULT_BUNDLE)


# --------------------------------------------------------------------------- background helper
# A per-user launchd agent runs Babel: it starts it at login (if enabled) and
# restarts it automatically if it ever crashes. Quitting Babel keeps it quit.
AGENT_LABEL = "com.local.babel"
AGENT_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"
SHOW_FLAG = APP_HOME / ".show-window"
STARTS_FILE = APP_HOME / ".starts"


def is_managed():
    return os.environ.get("BABEL_MANAGED") == "1"


def _launchctl(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=10)


def _job():
    return f"gui/{os.getuid()}/{AGENT_LABEL}"


def agent_state():
    """None (not loaded), 'running' or 'waiting'."""
    try:
        r = _launchctl("print", _job())
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return "running" if "state = running" in r.stdout else "waiting"


def _read_agent():
    try:
        import plistlib
        return plistlib.loads(AGENT_PLIST.read_bytes())
    except Exception:
        return None


def write_agent(run_at_load=None):
    """Create/refresh the agent file. Returns True if it changed."""
    import plistlib
    old = _read_agent()
    if run_at_load is None:
        run_at_load = old.get("RunAtLoad", True) if old else True
    data = {
        "Label": AGENT_LABEL,
        "ProgramArguments": [str(Path(bundle_path()) / "Contents" / "MacOS" / APP_NAME)],
        "RunAtLoad": bool(run_at_load),
        "KeepAlive": {"SuccessfulExit": False},     # restart after a crash, not after Quit
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",
        "EnvironmentVariables": {"BABEL_MANAGED": "1"},
        "StandardErrorPath": str(APP_HOME / "babel-crash.log"),
    }
    if old == data:
        return False
    AGENT_PLIST.parent.mkdir(parents=True, exist_ok=True)
    AGENT_PLIST.write_bytes(plistlib.dumps(data))
    return True


def login_item_enabled():
    data = _read_agent()
    return bool(data and data.get("RunAtLoad"))


def set_login_item(on):
    try:
        write_agent(run_at_load=bool(on))
        return True
    except Exception:
        log.exception("Couldn't change open-at-login")
        return False


def remove_legacy_login_item():
    """Babel 3.0 used a different login mechanism; two would start Babel twice."""
    try:
        from ServiceManagement import SMAppService
        svc = SMAppService.mainAppService()
        if int(svc.status()) == 1:
            svc.unregisterAndReturnError_(None)
            log.info("Removed the old login item (the background helper replaces it)")
    except Exception:
        pass


def other_instances():
    try:
        from AppKit import NSRunningApplication
        apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID)
        return [a for a in apps if int(a.processIdentifier()) != os.getpid()]
    except Exception:
        return []


def post_show():
    try:
        from Foundation import NSDistributedNotificationCenter
        NSDistributedNotificationCenter.defaultCenter().postNotificationName_object_userInfo_deliverImmediately_(
            f"{AGENT_LABEL}.show", None, None, True)
    except Exception:
        pass


def hand_off():
    """You opened Babel yourself. Let the background helper run it (so it's restarted
    if it ever crashes) and exit. Returns True if this process should exit."""
    if is_managed() or not running_as_bundle():
        return False
    try:
        SHOW_FLAG.touch()
    except Exception:
        pass
    if other_instances():
        post_show()
        return True
    try:
        remove_legacy_login_item()
        changed = write_agent()
        state = agent_state()
        if state is not None and changed:
            _launchctl("bootout", _job())   # the app moved or was updated: reload the agent
            time.sleep(0.5)
            state = None
        if state is None:
            _launchctl("bootstrap", f"gui/{os.getuid()}", str(AGENT_PLIST))
        _launchctl("kickstart", _job())
        for _ in range(30):
            if agent_state() == "running":
                log.info("Handed off to the background helper")
                return True
            time.sleep(0.1)
    except Exception:
        log.exception("Hand-off to the background helper failed")
    try:
        SHOW_FLAG.unlink()
    except Exception:
        pass
    log.warning("Running without the background helper (no automatic restart)")
    return False


def crash_loop():
    """True if the helper restarted Babel 5 times in 5 minutes: stop instead of looping."""
    now = time.time()
    try:
        starts = [float(x) for x in STARTS_FILE.read_text().split()]
    except Exception:
        starts = []
    starts = [t for t in starts if now - t < 300] + [now]
    try:
        STARTS_FILE.write_text(" ".join(f"{t:.0f}" for t in starts))
    except Exception:
        pass
    return len(starts) >= 5


def show_crash_alert():
    try:
        from AppKit import NSAlert, NSApplication
        NSApplication.sharedApplication()
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Babel keeps stopping")
        alert.setInformativeText_("It was restarted several times in a few minutes, so it won't try again "
                                  "for now. Open Babel to start it, or check the log.")
        alert.addButtonWithTitle_("Open Log")
        alert.addButtonWithTitle_("OK")
        if alert.runModal() == 1000:
            open_path(LOG_FILE, True)
    except Exception:
        log.exception("Couldn't show the crash alert")


def open_path(path_or_url, text_editor=False):
    subprocess.Popen(["/usr/bin/open"] + (["-t"] if text_editor else []) + [str(path_or_url)])


def model_name():
    if wanted_model() == "transcribe2":
        return "Cohere Transcribe 2 Nano by Cohere (Apache 2.0)"
    return "Underdog Bark 3.0 by Conway Research (CC BY 4.0)"


def clear_history():
    with _history_lock:
        if HISTORY_FILE.exists():
            HISTORY_FILE.replace(APP_HOME / "history-cleared.jsonl")   # one level of undo


# --------------------------------------------------------------------------- updates
# app/update.sh does the work, from one of two places:
#   git:     the checkout Babel was installed from (fetch, fast-forward). The developer's Mac.
#   release: the download site in feed.conf; a signed latest.txt names the newest zip.
# install.sh --code-only then copies the new code. Updates that also change the app shell
# or the speech engine need the full installer, in Terminal.
UPDATE_SCRIPT = APP_HOME / "app" / "update.sh"
SOURCE_FILE = APP_HOME / "app" / "source-dir"
FEED_FILE = APP_HOME / "app" / "feed.conf"
BUILD_FILE = APP_HOME / "app" / "BUILD"
UPDATE_FIRST_CHECK = 60          # seconds after start
UPDATE_EVERY = 4 * 3600          # then every 4 hours
UPDATE_RETRY = 30 * 60           # after a failed automatic check


def read_kv(text):
    """key=value lines -> dict; repeated "change" and "reason" lines collect in lists."""
    out = {"changes": [], "reasons": []}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if not sep:
            continue
        k, v = k.strip(), v.strip()
        if k == "change":
            out["changes"].append(v)
        elif k == "reason":
            out["reasons"].append(v)
        else:
            out[k] = v
    return out


def build_info():
    try:
        return read_kv(BUILD_FILE.read_text())
    except Exception:
        return {}


def version_label():
    """3.3, or 3.3 (abc1234) when installed from a checkout."""
    b = build_info()
    commit = b.get("commit", "")[:7]
    if not commit:
        return APP_VERSION
    extra = ""
    if b.get("branch") and b["branch"] != "main":
        extra += f" on {b['branch']}"
    if b.get("dirty") == "1":
        extra += ", with local edits"
    return f"{APP_VERSION} ({commit}{extra})"


def source_dir():
    try:
        return SOURCE_FILE.read_text().strip()
    except Exception:
        return ""


def _last_line(r, fallback):
    lines = (r.stderr or "").strip().splitlines()
    return lines[-1] if lines else fallback


class Updater:
    """Checks for and installs new versions on a background thread. The app's timer
    calls tick(), pushes the UI when .changed is set and restarts when .restart_now is."""

    def __init__(self):
        self.state = "idle"     # idle | checking | current | available | installing | terminal | error
        self.info = {}
        self.error = ""
        self.reason = ""        # terminal: "app" and/or "engine"
        self.installer = ""     # terminal: folder whose install.sh finishes the update
        self.checked_at = None
        self.next_check = time.time() + UPDATE_FIRST_CHECK
        self.announced = None   # commit last shown in a toast
        self.changed = False
        self.restart_now = False
        self.busy = False

    @staticmethod
    def supported():
        return UPDATE_SCRIPT.exists() and (bool(source_dir()) or FEED_FILE.exists())

    def _run(self, arg, timeout):
        env = dict(os.environ, BABEL_HOME=str(APP_HOME))
        return subprocess.run(["/bin/bash", str(UPDATE_SCRIPT), arg], capture_output=True, text=True,
                              timeout=timeout, env=env, stdin=subprocess.DEVNULL)

    def _start(self, target, state):
        if self.busy or not self.supported():
            return False
        self.busy = True
        self.state, self.error = state, ""
        self.changed = True
        threading.Thread(target=self._guard, args=(target,), daemon=True).start()
        return True

    def _guard(self, target):
        try:
            target()
        except subprocess.TimeoutExpired:
            self.state, self.error = "error", "It took too long. Check your connection and try again."
        except Exception as e:
            log.exception("Update step failed")
            self.state, self.error = "error", str(e)
        finally:
            self.busy = False
            self.changed = True

    def check(self, auto=False):
        def work():
            r = self._run("--check", 120)
            self.checked_at = time.time()
            info = read_kv(r.stdout)
            if r.returncode != 0:
                self.error = info.get("error") or _last_line(r, "The check failed.")
                log.warning("Update check failed: %s", self.error)
                self.state = "error"
                if auto:
                    self.next_check = time.time() + UPDATE_RETRY
                return
            self.info = info
            self.state = "available" if int(info.get("new") or 0) > 0 else "current"
            log.info("Update check: %s (%s new)", self.state, info.get("new"))
        self.next_check = time.time() + UPDATE_EVERY
        return self._start(work, "checking")

    def install(self):
        def work():
            r = self._run("--app", 900)
            info = read_kv(r.stdout)
            if r.returncode == 0:
                log.info("Update installed, restarting")
                self.restart_now = True
            elif r.returncode == 3:
                self.reason = " ".join(info["reasons"])
                self.installer = info.get("installer") or source_dir()
                log.info("Update needs the full installer (%s)", self.reason)
                self.state = "terminal"
            else:
                self.error = info.get("error") or _last_line(r, "The update failed.")
                log.warning("Update failed: %s", self.error)
                self.state = "error"
        return self._start(work, "installing")

    def open_installer(self):
        """The update needs install.sh: run it in Terminal, where it can show progress and ask."""
        src = self.installer or source_dir()
        if not src or not (Path(src) / "install.sh").exists():
            log.warning("No installer to open (%r)", src)
            return
        cmd = APP_HOME / "update-babel.command"
        quoted = "'" + src.replace("'", "'\\''") + "'"
        cmd.write_text("#!/bin/bash\n"
                       "# Written by Babel: finishes an update that needs the full installer.\n"
                       f"cd {quoted} && bash install.sh\n")
        cmd.chmod(0o755)
        subprocess.Popen(["/usr/bin/open", "-a", "Terminal", str(cmd)])

    def tick(self, now):
        if CFG.get("check_updates") and not self.busy and now >= self.next_check:
            if self.state in ("idle", "current", "available", "error"):
                self.check(auto=True)
            else:
                self.next_check = now + UPDATE_EVERY

    def payload(self):
        supported = self.supported()
        return {
            "supported": supported,
            "state": self.state if supported else "unsupported",
            "version": version_label(),
            "new": int(self.info.get("new") or 0),
            "latest": (self.info.get("latest") or "")[:7],
            "latestVersion": self.info.get("version") or "",
            "branch": self.info.get("branch") or build_info().get("branch") or "",
            "changes": self.info.get("changes", [])[:8],
            "error": self.error,
            "reason": self.reason,
            "checkedAt": int(self.checked_at * 1000) if self.checked_at else 0,
            "busy": self.busy,
        }


# --------------------------------------------------------------------------- popover page
# The history's search, calendar and stats, shared by the popover and the window. Pure
# functions, no page needed: tests/history_lib_test.js runs them in node.
HISTORY_LIB = r"""<script>
const BabelHistory = (() => {
  const MARKS = /[̀-ͯ]/g;
  const ASCII = /^[\x00-\x7f]*$/;
  const foldChar = c => ASCII.test(c) ? c.toLowerCase() : c.toLowerCase().normalize('NFD').replace(MARKS, '').replace(/ß/g, 'ss');
  const fold = s => foldChar(String(s || ''));
  // Folded text plus, for each folded character, where it came from (for highlighting).
  function foldMap(text){
    let f = '', map = [];
    for (let i = 0; i < text.length; i++) {
      const c = foldChar(text[i]);
      for (let j = 0; j < c.length; j++) { f += c[j]; map.push(i); }
    }
    map.push(text.length);
    return {f, map};
  }
  const TOKEN = /[\p{L}\p{N}]+/gu;
  const dayKey = ts => String(ts || '').slice(0, 10);          // "2026-12-08": the day it was said
  const wordCount = t => (String(t || '').match(TOKEN) || []).length;

  // Each dictation's folded text and words, kept between updates (only new or edited ones are redone)
  const CACHE = new Map();
  // entries: oldest first, as Babel sends them
  function index(entries){
    const byDay = new Map(), vocab = new Set(), seen = new Set();
    for (const e of entries) {
      let c = CACHE.get(e.id);
      if (!c || c.text !== e.text || c.app !== e.app) {
        const f = fold(e.text), toks = f.match(TOKEN) || [];
        c = {text: e.text, app: e.app, f, t: ' ' + toks.join(' ') + ' ', toks: [...new Set(toks)], a: fold(e.app), w: toks.length};
        if (e.id) CACHE.set(e.id, c);
      }
      seen.add(e.id);
      e._f = c.f; e._t = c.t; e._a = c.a; e._day = dayKey(e.ts); e._w = c.w;
      for (const t of c.toks) vocab.add(t);
      if (!byDay.has(e._day)) byDay.set(e._day, []);
      byDay.get(e._day).push(e);
    }
    if (CACHE.size > seen.size) for (const id of CACHE.keys()) if (!seen.has(id)) CACHE.delete(id);
    const days = [...byDay.keys()].sort();
    const byLen = new Map();
    for (const t of vocab) { if (!byLen.has(t.length)) byLen.set(t.length, []); byLen.get(t.length).push(t); }
    return {entries, byDay, vocab, byLen, days};
  }

  // words, "exact phrases", -exclude, -"exclude phrase", app:name
  function parse(q){
    const out = {words: [], phrases: [], not: [], app: null};
    const re = /(-?)"([^"]*)"?|(-?)(\S+)/g; let m;
    while ((m = re.exec(String(q || '')))) {
      if (m[2] !== undefined) { const ph = fold(m[2]).trim(); if (ph) (m[1] ? out.not : out.phrases).push(ph); continue; }
      let w = m[4];
      if (/^app:/i.test(w)) { out.app = fold(w.slice(4)); continue; }
      const toks = fold(w).match(TOKEN) || [];
      for (const t of toks) (m[3] ? out.not : out.words).push(t);
    }
    return out;
  }

  // edit distance; swapping two neighbouring letters counts as one
  function distance(a, b, max){
    if (Math.abs(a.length - b.length) > max) return max + 1;
    let pp = null, prev = Array.from({length: b.length + 1}, (_, i) => i);
    for (let i = 1; i <= a.length; i++) {
      const cur = [i]; let best = i;
      for (let j = 1; j <= b.length; j++) {
        cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
        if (pp && i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) cur[j] = Math.min(cur[j], pp[j - 2] + 1);
        if (cur[j] < best) best = cur[j];
      }
      if (best > max) return max + 1;
      pp = prev; prev = cur;
    }
    return prev[b.length];
  }

  // filters: {app: exact app name, notTyped: bool, day: "YYYY-MM-DD"}. Rows come newest first.
  function search(idx, q, filters){
    filters = filters || {};
    const p = parse(q), fuzzy = {};
    const terms = p.words.map(w => {
      let hit = false;
      for (const t of idx.vocab) if (t.startsWith(w)) { hit = true; break; }
      if (hit || w.length < 4) return {w, alts: null};
      const max = w.length >= 8 ? 2 : 1, alts = [];
      for (let len = w.length - max; len <= w.length + max; len++)
        for (const t of idx.byLen.get(len) || []) if (distance(w, t, max) <= max) alts.push(t);
      if (alts.length) fuzzy[w] = alts;
      return {w, alts: alts.length ? alts : null};
    });
    // what to look for in each dictation's " word word " string
    const needles = terms.map(t => t.alts ? t.alts.map(a => ' ' + a + ' ') : ' ' + t.w);
    const nots = p.not.map(n => n.includes(' ') ? {phrase: n} : {word: ' ' + n + ' '});
    const rows = [];
    const list = filters.day ? (idx.byDay.get(filters.day) || []) : idx.entries;
    outer: for (let i = list.length - 1; i >= 0; i--) {
      const e = list[i];
      if (filters.app && e.app !== filters.app) continue;
      if (filters.notTyped && e.delivered !== 'popup' && e.delivered !== 'failed') continue;
      if (p.app && !e._a.startsWith(p.app)) continue;
      for (const nd of needles) {
        if (typeof nd === 'string') { if (!e._t.includes(nd)) continue outer; }
        else if (!nd.some(a => e._t.includes(a))) continue outer;
      }
      for (const ph of p.phrases) if (!e._f.includes(ph)) continue outer;
      for (const n of nots) if (n.phrase ? e._f.includes(n.phrase) : e._t.includes(n.word)) continue outer;
      rows.push(e);
    }
    const hits = new Map();
    for (const e of rows) hits.set(e._day, (hits.get(e._day) || 0) + 1);
    return {rows, hits, fuzzy, terms, phrases: p.phrases, empty: !terms.length && !p.phrases.length && !p.not.length && !p.app};
  }

  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  // The text as HTML with the matches in <mark>
  function highlight(text, res){
    text = String(text || '');
    if (!res || (!res.terms.length && !res.phrases.length)) return esc(text);
    const {f, map} = foldMap(text), spans = [];
    TOKEN.lastIndex = 0; let m;
    while ((m = TOKEN.exec(f))) {
      for (const t of res.terms) {
        const len = t.alts ? (t.alts.includes(m[0]) ? m[0].length : 0) : (m[0].startsWith(t.w) ? t.w.length : 0);
        if (len) spans.push([m.index, m.index + len]);
      }
    }
    for (const ph of res.phrases) { let i = f.indexOf(ph); while (i >= 0) { spans.push([i, i + ph.length]); i = f.indexOf(ph, i + 1); } }
    if (!spans.length) return esc(text);
    spans.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
    let out = '', pos = 0;
    for (const [s, e] of spans) {
      const a = map[s], b = map[e];
      if (a < pos) continue;
      out += esc(text.slice(pos, a)) + '<mark>' + esc(text.slice(a, b)) + '</mark>'; pos = b;
    }
    return out + esc(text.slice(pos));
  }

  // Stats for the days from..to (inclusive, "YYYY-MM-DD")
  function stats(idx, from, to){
    let words = 0, count = 0, seconds = 0, streak = 0, best = 0, prev = null;
    const apps = new Map();
    for (const day of idx.days) {
      if (day < from || day > to) continue;
      for (const e of idx.byDay.get(day)) {
        if (e.kind === 'meeting') continue;   // other people's words aren't typing you saved
        words += e._w; count++; seconds += Number(e.seconds) || 0;
        const a = e.app || 'Other'; apps.set(a, (apps.get(a) || 0) + e._w);
      }
      streak = prev && daysBetween(prev, day) === 1 ? streak + 1 : 1;
      if (streak > best) best = streak;
      prev = day;
    }
    const minutes = seconds / 60;
    return {words, count, minutes, saved: Math.max(0, words / 40 - minutes), streak: best,
            wpm: minutes > 0 ? Math.round(words / minutes) : 0,
            apps: [...apps.entries()].sort((a, b) => b[1] - a[1]).map(([app, w]) => ({app, words: w}))};
  }
  function daysBetween(a, b){
    const [y1, m1, d1] = a.split('-').map(Number), [y2, m2, d2] = b.split('-').map(Number);
    return Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 864e5);
  }
  const pad = n => String(n).padStart(2, '0');
  const keyOf = d => d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  // A month as weeks (Monday first): [[null, null, "2026-12-01", …], …]
  function monthGrid(year, month){
    const first = new Date(year, month, 1), lead = (first.getDay() + 6) % 7;
    const days = new Date(year, month + 1, 0).getDate(), cells = [];
    for (let i = 0; i < lead; i++) cells.push(null);
    for (let d = 1; d <= days; d++) cells.push(keyOf(new Date(year, month, d)));
    while (cells.length % 7) cells.push(null);
    const weeks = [];
    for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7));
    return weeks;
  }
  // 0..1 shading for a day, by words (square root, so quiet days still show)
  function heat(idx, day){
    if (!idx._max) { idx._max = 1; for (const [, es] of idx.byDay) idx._max = Math.max(idx._max, es.reduce((s, e) => s + e._w, 0)); }
    const es = idx.byDay.get(day); if (!es) return 0;
    return Math.sqrt(es.reduce((s, e) => s + e._w, 0) / idx._max);
  }
  // previous / next day that has dictations
  function stepDay(idx, day, dir){
    const ds = idx.days;
    if (dir > 0) { for (const d of ds) if (d > day) return d; return null; }
    for (let i = ds.length - 1; i >= 0; i--) if (ds[i] < day) return ds[i];
    return null;
  }
  // The words you changed in an edit, if it's a small fix worth remembering
  function learnOffer(before, after){
    const a = String(before).split(/\s+/), b = String(after).split(/\s+/);
    let s = 0; while (s < a.length && s < b.length && a[s] === b[s]) s++;
    let ea = a.length - 1, eb = b.length - 1;
    while (ea >= s && eb >= s && a[ea] === b[eb]) { ea--; eb--; }
    const strip = x => x.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, '');
    const from = strip(a.slice(s, ea + 1).join(' ')), to = strip(b.slice(s, eb + 1).join(' '));
    if (!from || !to || from === to || from.split(' ').length > 4 || to.split(' ').length > 4) return null;
    const x = fold(from).replace(/ /g, ''), y = fold(to).replace(/ /g, '');
    // a misheard word or name: the spelling stays close (not a rewrite like dentist -> doctor)
    const limit = Math.max(2, Math.ceil(Math.max(x.length, y.length) / 2));
    if (distance(x, y, limit) > limit) return null;
    return {from, to};
  }
  // A day (or any list) as plain text, for "Copy day"
  function dayText(entries){
    return entries.map(e => {
      const t = new Date(e.ts);
      return pad(t.getHours()) + ':' + pad(t.getMinutes()) + (e.app ? ' · ' + e.app : '') + '\n' + (e.text || '');
    }).join('\n\n');
  }
  return {fold, parse, index, search, highlight, stats, monthGrid, heat, stepDay, learnOffer, dayText, distance, dayKey, keyOf, wordCount, esc};
})();
if (typeof module !== 'undefined') module.exports = BabelHistory;
</script>"""


POPOVER_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:light dark;--sel:rgba(0,0,0,.55);--fg:#1d1d1f;--muted:rgba(60,60,67,.62);--fill:rgba(120,120,128,.10);
 --fill2:rgba(120,120,128,.18);--line:rgba(60,60,67,.12);--green:#30d158;--red:#ff453a;--amber:#ff9f0a;--blue:#0a84ff}
@media(prefers-color-scheme:dark){:root{--fg:#f5f5f7;--muted:rgba(235,235,245,.6);--fill:rgba(255,255,255,.07);
 --fill2:rgba(255,255,255,.13);--line:rgba(255,255,255,.09);--sel:rgba(255,255,255,.7)}}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:transparent;color:var(--fg);
 font:13px/1.42 -apple-system,BlinkMacSystemFont,sans-serif;-webkit-user-select:none;cursor:default;overflow:hidden}
.app{display:flex;flex-direction:column;height:100%;padding:14px 12px 10px}
.view{display:flex;flex-direction:column;flex:1;min-height:0}
body[data-view=settings] #historyView,body:not([data-view=settings]) #settingsView{display:none}
header{display:flex;align-items:center;gap:10px;padding:0 4px 12px}
.logo{flex:none;width:32px;height:32px;filter:drop-shadow(0 1px 2px rgba(0,0,0,.18))}
.logo img{display:block;width:32px;height:32px}
.title{flex:1;min-width:0}
.title b{display:block;font-size:13.5px;font-weight:600;letter-spacing:-.01em}
.title span{display:block;font-size:11.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.chip{flex:none;display:flex;align-items:center;gap:6px;font-size:11.5px;font-weight:500;padding:4px 10px 4px 9px;border-radius:999px;background:var(--fill)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--muted)}
.chip[data-s=idle] .dot{background:var(--green)}
.chip[data-s=recording] .dot{background:var(--red);animation:pulse 1s ease-in-out infinite}
.chip[data-s=transcribing] .dot{background:var(--blue);animation:pulse .8s ease-in-out infinite}
.chip[data-s=loading] .dot,.chip[data-s=noperm] .dot{background:var(--amber);animation:pulse 1.2s ease-in-out infinite}
.chip[data-s=error] .dot{background:var(--red)}
@keyframes pulse{50%{opacity:.3}}
.setup{display:none;margin:0 2px 10px;padding:10px 12px 6px;border-radius:14px;background:rgba(255,159,10,.12)}
.setup.show{display:block}
.setup>b{display:block;font-size:12px;margin:0 0 6px 2px}
.step{display:flex;align-items:center;gap:10px;padding:6px 2px;border-top:1px solid var(--line)}
.step .ck{flex:none;width:18px;height:18px;border-radius:50%;border:1.5px solid var(--muted);display:grid;place-items:center;font-size:11px;color:#fff}
.step.done .ck{background:var(--green);border-color:var(--green)}
.step.done .ck::after{content:"✓"}
.step .l{flex:1;min-width:0;font-size:12px;line-height:1.3}
.step .l small{display:block;color:var(--muted);font-size:11px}
.step.done .l{opacity:.55}
.step.done button{display:none}
.skip{border:0;background:none;color:var(--muted);font:inherit;font-size:11px;padding:2px 4px;text-decoration:underline}
.search{display:flex;align-items:center;gap:7px;margin:0 2px 8px;padding:7px 12px;border-radius:999px;background:var(--fill)}
.search svg{flex:none;opacity:.55}
.search input{flex:1;min-width:0;border:0;background:transparent;font:inherit;color:inherit;outline:none;-webkit-user-select:text}
.search input::placeholder{color:var(--muted)}
.list,.scroll{flex:1;overflow-y:auto;padding:0 2px}
.list::-webkit-scrollbar,.scroll::-webkit-scrollbar{width:0}
.day{font-size:11px;font-weight:600;color:var(--muted);margin:12px 10px 6px}
.day:first-child{margin-top:4px}
.row{position:relative;padding:9px 12px 8px;border-radius:14px;margin-bottom:5px;background:var(--fill);transition:background .12s}
.row:hover{background:var(--fill2)}
.t{display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word;padding-right:54px}
.row.open .t{display:block}
.m{font-size:11px;color:var(--muted);margin-top:3px}
.m .nt{color:var(--amber)}
.copy{position:absolute;top:7px;right:7px;opacity:0;border:0;border-radius:999px;padding:3px 10px;font:inherit;
 font-size:11.5px;font-weight:500;background:var(--fill2);color:var(--fg);transition:opacity .12s,background .12s}
.row:hover .copy{opacity:1}
.copy.done{opacity:1;background:var(--green);color:#fff}
.empty{text-align:center;color:var(--muted);padding:56px 24px;font-size:12.5px;line-height:1.5}
.empty b{display:block;color:var(--fg);font-size:13px;margin-bottom:4px;font-weight:600}
footer{display:flex;align-items:center;gap:6px;padding:10px 4px 0;margin-top:6px;border-top:1px solid var(--line)}
.btn{border:0;border-radius:999px;padding:5px 11px;font:inherit;font-size:12px;font-weight:500;background:var(--fill);color:var(--fg);white-space:nowrap}
.btn:hover{background:var(--fill2)}
.btn.danger{color:var(--red)}
.btn.armed{background:var(--red);color:#fff}
.sp{flex:1}
input.tg{appearance:none;-webkit-appearance:none;flex:none;width:32px;height:19px;border-radius:999px;background:var(--fill2);position:relative;margin:0;transition:background .15s}
input.tg::after{content:"";position:absolute;top:2px;left:2px;width:15px;height:15px;border-radius:50%;background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.25);transition:transform .15s}
input.tg:checked{background:var(--green)}
input.tg:checked::after{transform:translateX(13px)}
.sw{display:flex;align-items:center;gap:7px;font-size:12px;color:var(--muted)}
/* settings */
.shead{display:flex;align-items:center;gap:8px;padding:0 2px 12px}
.shead b{font-size:15px;font-weight:650}
.group{margin:0 0 16px}
.gt{font-size:11px;font-weight:600;color:var(--muted);margin:0 12px 6px}
.card{background:var(--fill);border-radius:14px}
.item{display:flex;align-items:center;gap:12px;padding:9px 14px;min-height:42px}
.item+.item{border-top:1px solid var(--line)}
.item .l{flex:1;min-width:0}
.item .l small{display:block;color:var(--muted);font-size:11px;line-height:1.3;margin-top:1px}
select{font:inherit;font-size:12px;border:0;border-radius:8px;padding:4px 6px;background:var(--fill2);color:var(--fg);max-width:55%}
.btns{display:flex;flex-wrap:wrap;gap:6px;padding:10px 12px}
.restart{display:none;align-items:center;gap:10px;margin:0 0 14px;padding:10px 14px;border-radius:14px;background:rgba(10,132,255,.13);font-size:12px}
.restart.show{display:flex}
.restart span{flex:1}
.about{color:var(--muted);font-size:11px;text-align:center;padding:4px 0 12px;line-height:1.5}
.upbar{display:none;align-items:center;gap:8px;margin:0 2px 10px;padding:8px 8px 8px 12px;border-radius:14px;background:rgba(10,132,255,.13);font-size:12px}
.upbar.show{display:flex}
.upbar span{flex:1;min-width:0}
.btn.primary{background:var(--blue);color:#fff}
.btn.primary:hover{background:var(--blue);filter:brightness(1.08)}
.btn:disabled{opacity:.5}
.upst{font-size:11px;color:var(--muted);line-height:1.35;margin-top:1px}
.upst.err{color:var(--red)}
.upst.new{color:var(--blue);font-weight:500}
.uplog{margin:0;padding:0 14px 10px 30px;font-size:11.5px;line-height:1.45;color:var(--muted)}
.uplog:empty{display:none}
.upbtns{display:none;gap:6px;padding:0 12px 12px}
.upbtns.show{display:flex}
.hkmsg{display:none;padding:0 14px 10px;font-size:11.5px;line-height:1.35;color:var(--muted)}
.hkmsg.show{display:block}
.hkmsg.err{color:var(--red)}
.hkmsg.rec{color:var(--blue);font-weight:500}
select.rec{outline:2px solid var(--blue);outline-offset:1px}
body.popover footer .sw{display:none}
/* the window: calendar and stats on the left, the day's dictations on the right */
.side,.chips,.dayhead,.kbd,.ai{display:none}
.main{display:flex;flex-direction:column;flex:1;min-height:0;min-width:0}
body.window .app{flex-direction:row;padding:0}
body.window header,body.window footer,body.window .row .copy{display:none}
body.window .side{display:flex;flex-direction:column;flex:none;width:268px;border-right:1px solid var(--line)}
body.window .main{padding:6px 26px 0}
.sscroll{flex:1;overflow-y:auto;padding:6px 14px 8px}
.sscroll::-webkit-scrollbar{width:0}
.seg{display:flex;padding:2px;border-radius:9px;background:var(--fill);margin:0 0 14px}
.seg button{flex:1;border:0;border-radius:7px;padding:4px 0;background:none;color:var(--fg);font:inherit;font-size:12.5px;font-weight:500}
.seg button.on{background:var(--fill2);box-shadow:0 1px 2px rgba(0,0,0,.18)}
.calhead{display:flex;align-items:center;justify-content:space-between;margin:0 0 6px}
.calhead b{font-size:14.5px;font-weight:650;cursor:pointer}
.nav{border:0;background:none;color:var(--muted);padding:4px 6px;border-radius:6px;display:grid;place-items:center}
.nav:hover{background:var(--fill);color:var(--fg)}
.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:4px}
.cal .wd{font-size:11px;color:var(--muted);text-align:center;padding:2px 0}
.d{position:relative;aspect-ratio:1;border:0;border-radius:8px;background:none;color:var(--fg);font:inherit;font-size:13px;display:grid;place-items:center;padding:0}
.d:hover{background:var(--fill2)}
.l1,.mg span.l1{background:rgba(48,209,88,.2)}.l2,.mg span.l2{background:rgba(48,209,88,.38)}.l3,.mg span.l3{background:rgba(48,209,88,.6)}.l4,.mg span.l4{background:rgba(48,209,88,.85)}
.d.l3,.d.l4{color:#fff}
.d.l1:hover,.d.l2:hover,.d.l3:hover,.d.l4:hover{filter:brightness(1.12)}
.d.fut{opacity:.4}
.d.today{font-weight:750}
.d.today::after{content:"";position:absolute;bottom:3px;left:50%;width:4px;height:4px;margin-left:-2px;border-radius:50%;background:currentColor}
.d.sel{box-shadow:inset 0 0 0 2px var(--sel)}
.searching .d{background:none;color:var(--muted)}
.searching .d.hit{background:rgba(255,159,10,.32);color:var(--fg)}
.searching .d.hit.many{background:rgba(255,159,10,.7);color:#fff}
.d .cnt{position:absolute;top:1px;right:3px;font-size:8.5px;font-weight:600;opacity:.85}
.legend{display:flex;align-items:center;justify-content:flex-end;gap:4px;font-size:11px;color:var(--muted);margin:10px 0 0}
.legend i{width:10px;height:10px;border-radius:3px}
.legend i.h{background:rgba(255,159,10,.7)}
.yr{display:grid;grid-template-columns:repeat(3,1fr);gap:12px 10px}
.mm b{display:block;font-size:11px;font-weight:600;margin:0 0 4px 1px;cursor:pointer}
.mm b:hover{color:var(--green)}
.mm.cur b{color:var(--green)}
.mg{display:grid;grid-template-columns:repeat(7,1fr);gap:2px}
.mg span{aspect-ratio:1;border-radius:2px;background:var(--fill)}
.mg span.e{background:none}
.mg span.fut{opacity:.4}
.mg span.sel{box-shadow:0 0 0 1.5px var(--sel)}
.mg span.hit{background:rgba(255,159,10,.7)}
.sect{font-size:10.5px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin:20px 2px 8px}
.tiles{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.tile{position:relative;padding:10px 12px 9px;border-radius:12px;background:var(--fill);border:1px solid var(--line);min-width:0}
.tile b{display:block;font-size:17px;font-weight:650;letter-spacing:-.01em;white-space:nowrap}
.tile span{display:block;font-size:11.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tile .ic{position:absolute;top:10px;right:10px;opacity:.55;display:flex}
.ta{display:grid;grid-template-columns:minmax(0,78px) 1fr 32px;align-items:center;gap:10px;font-size:12.5px;padding:3px 2px}
.ta span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ta i{display:block;height:6px;border-radius:3px;background:var(--green)}
.ta em{font-style:normal;color:var(--muted);text-align:right;font-size:11.5px}
.sfoot{display:flex;align-items:center;gap:8px;padding:8px 14px 10px;border-top:1px solid var(--line)}
.sfoot .chip{background:none;padding-left:0}
body.window .search{padding:9px 14px;margin:6px 0 10px;font-size:14px;border:1px solid var(--line)}
body.window .search svg{width:15px;height:15px}
body.window .kbd{display:block;flex:none;font:11px -apple-system,sans-serif;color:var(--muted);background:var(--fill2);border-radius:5px;padding:2px 6px}
body.window .chips{display:flex;gap:6px;align-items:center;overflow-x:auto;margin:0 -26px;padding:0 26px 12px;border-bottom:1px solid var(--line)}
.chips::-webkit-scrollbar{height:0}
.pill{flex:none;display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:999px;padding:4px 11px;background:var(--fill);color:var(--fg);font:inherit;font-size:12.5px;white-space:nowrap}
.pill:hover{background:var(--fill2)}
.pill.on{background:var(--fill2);border-color:var(--sel)}
.pill .ai{width:15px;height:15px;font-size:9px}
.vsep{flex:none;width:1px;height:18px;background:var(--line);margin:0 2px}
body.window .ai{display:inline-grid;place-items:center;flex:none;width:17px;height:17px;border-radius:4px;color:#fff;font-size:10px;font-weight:700;vertical-align:-3px}
img.ai{object-fit:contain}
body.window .dayhead{display:flex;align-items:center;gap:8px;padding:14px 0 12px;flex-wrap:wrap}
.dayhead b{font-size:16px;font-weight:650;letter-spacing:-.01em;margin:0 4px}
.dayhead .cnt{color:var(--muted);font-size:12.5px;white-space:nowrap}
.sq{border:1px solid var(--line);background:var(--fill);color:var(--fg);border-radius:8px;width:30px;height:28px;display:grid;place-items:center;padding:0}
.sq:hover{background:var(--fill2)}
.sq:disabled{opacity:.35}
.dayhead .btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line)}
.dayhead select.more{appearance:none;-webkit-appearance:none;flex:none;width:34px;height:28px;border:1px solid var(--line);border-radius:999px;background:var(--fill);color:var(--fg);padding:0;font-size:12px;max-width:none;text-align:center;text-align-last:center}
.dayhead select.more:hover{background:var(--fill2)}
.confirm{display:flex;align-items:center;gap:8px;margin:0 0 10px;padding:8px 12px;border-radius:12px;background:rgba(255,69,58,.14);font-size:12.5px}
.confirm span{flex:1}
body.window .list{padding:0 0 16px}
body.window .day{font-size:12px;margin:16px 4px 8px;cursor:pointer}
body.window .day:hover{color:var(--fg)}
body.window .day:first-child{margin-top:2px}
body.window .row{padding:11px 16px 12px;border:1px solid var(--line);border-radius:12px;margin-bottom:10px}
body.window .t{font-size:14.5px;line-height:1.5;-webkit-line-clamp:10;padding-right:28px;-webkit-user-select:text;cursor:text}
body.window .m{display:flex;align-items:center;gap:6px;font-size:12.5px;margin:0 0 5px}
body.window .m .an{color:var(--fg);opacity:.8}
.cp{display:none}
body.window .cp{display:grid;place-items:center;position:absolute;top:9px;right:10px;width:26px;height:26px;border:0;border-radius:7px;background:none;color:var(--muted);padding:0}
body.window .cp:hover{background:var(--fill2);color:var(--fg)}
body.window .cp.done{color:var(--green)}
body.window .scroll{padding:6px 0 0}
body.window #groups,body.window #settingsView .group,body.window .shead,body.window .restart,body.window .about{max-width:640px;width:100%;margin-left:auto;margin-right:auto}
body.window .shead{padding:10px 0 14px}
@media(max-width:700px){body.window .side{display:none}}
/* history rows: search hits, actions, second transcripts */
.row mark{background:rgba(255,159,10,.32);color:inherit;border-radius:3px;padding:0 1px}
.hint{font-size:11px;color:var(--muted);margin:-2px 12px 6px;min-height:0}
.hint:empty{display:none}
.hint b{color:var(--amber);font-weight:600}
.acts{display:none;flex-wrap:wrap;gap:5px;margin-top:7px}
.row.open .acts{display:flex}
.acts .btn{font-size:11px;padding:3px 9px;background:var(--fill2)}
.acts select{font-size:11px;padding:2px 4px;max-width:none}
.row .t[contenteditable=true]{-webkit-line-clamp:unset;display:block;outline:2px solid var(--blue);border-radius:6px;padding:2px 4px;margin:-2px -4px;-webkit-user-select:text;cursor:text}
.note{margin-top:7px;padding:7px 10px;border-radius:10px;background:rgba(10,132,255,.14);font-size:12px;display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.note .q{flex:1 1 180px}
.note .btn{font-size:11px;padding:3px 9px}
.row.failed .t{color:var(--muted);font-style:italic}
.more{display:block;margin:6px auto 10px}
/* settings: your words */
.wl{padding:0 14px}
.wl:empty{display:none}
.wr{display:flex;align-items:center;gap:8px;padding:6px 0;border-top:1px solid var(--line);font-size:12px}
.wr .h,.wr .w{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.wr .h{color:var(--muted)}
.wr .w{white-space:pre-wrap;max-height:3.9em}
.wr .tagl{font-size:10px;color:var(--blue);flex:none}
.wr .x{flex:none;border:0;background:none;color:var(--muted);font:inherit;font-size:13px;padding:0 4px}
.wr .x:hover{color:var(--red)}
.wadd{display:flex;gap:6px;align-items:flex-start;padding:8px 14px 12px;border-top:1px solid var(--line)}
.wadd input,.wadd textarea,.wfilter{flex:1;min-width:0;font:inherit;font-size:12px;border:0;border-radius:8px;padding:5px 8px;background:var(--fill2);color:var(--fg);outline:none;-webkit-user-select:text}
.wadd textarea{min-height:44px;resize:vertical}
.wadd span{color:var(--muted);padding-top:4px}
.wfilter{display:block;width:calc(100% - 28px);margin:0 14px 6px;flex:none}
.wfilter[hidden]{display:none}
.usage{font-size:11px;color:var(--muted)}
/* meetings */
.meetbar{display:none;align-items:center;gap:8px;margin:0 2px 10px;padding:8px 8px 8px 12px;border-radius:14px;background:rgba(255,69,58,.13);font-size:12px}
.meetbar.show{display:flex}
.meetbar .dot{width:8px;height:8px;border-radius:50%;background:var(--red);animation:pulse 1s ease-in-out infinite;flex:none}
.meetbar span{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meetlive{display:none;margin:-4px 2px 10px;padding:6px 12px;border-radius:12px;background:var(--fill);font-size:12px;max-height:150px;overflow-y:auto}
.meetlive.show{display:block}
.meetlive::-webkit-scrollbar{width:0}
.turn{display:flex;gap:8px;padding:2px 0}
.turn .who{flex:none;min-width:58px;max-width:110px;font-weight:600;font-size:11.5px;padding-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.turn .w{flex:1;min-width:0;word-break:break-word}
.turn .at{flex:none;color:var(--muted);font-size:10.5px;padding-top:2px}
.who.k-you{color:var(--green)}.who.k-others,.who.k-S1{color:#64d2ff}.who.k-S2{color:#bf5af2}.who.k-S3{color:var(--amber)}.who.k-S4{color:#ff6482}.who.k-S5{color:#5e5ce6}.who.k-S6{color:#ac8e68}
.row.meeting .t{display:block;-webkit-line-clamp:unset;padding-right:28px}
.row.meeting .turns{max-height:9.5em;overflow:hidden;position:relative}
.row.meeting.open .turns{max-height:none}
.row.meeting:not(.open) .turns.long::after{content:"";position:absolute;left:0;right:0;bottom:0;height:2.2em;background:linear-gradient(transparent,var(--fill))}
.spk{display:flex;flex-wrap:wrap;gap:5px;margin:4px 0 6px}
.spk button{border:1px solid var(--line);border-radius:999px;background:none;color:var(--fg);font:inherit;font-size:11px;padding:1px 9px}
.spk button:hover{background:var(--fill2)}
.spk input{font:inherit;font-size:11px;border:0;border-radius:999px;padding:2px 9px;background:var(--fill2);color:var(--fg);outline:2px solid var(--blue);width:110px;-webkit-user-select:text}
.mstate{font-size:11px;color:var(--muted);margin:2px 0 4px}
.mstate.err{color:var(--amber)}
body.window .row.meeting .turns{max-height:15em}
.sw{white-space:nowrap}
</style></head><body><div class="app">
<aside class="side" id="side">
 <div class="sscroll">
  <div class="seg" id="seg"><button data-m="month" class="on">Month</button><button data-m="year">Year</button></div>
  <div class="calhead"><button class="nav" id="calPrev" title="Earlier"><svg width="9" height="14" viewBox="0 0 9 14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 1L1.5 7 7 13"/></svg></button><b id="calTitle"></b><button class="nav" id="calNext" title="Later"><svg width="9" height="14" viewBox="0 0 9 14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 1l5.5 6L2 13"/></svg></button></div>
  <div id="cal"></div>
  <div class="legend" id="legend"></div>
  <div class="sect" id="statTitle"></div>
  <div class="tiles" id="tiles"></div>
  <div class="sect" id="appsTitle">Top apps</div>
  <div id="topApps"></div>
 </div>
 <div class="sfoot"><div class="chip" id="chip2" data-s="loading"><span class="dot"></span><span id="chiptext2">Starting</span></div><span class="sp"></span><button class="btn" id="settingsBtn2">Settings</button></div>
</aside>
<div class="main">
<header>
 <div class="logo"><img alt="" src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAVlUlEQVR42tWbe7QldXXnP/tXdZ733d2330BDNzR0JIrDIO8GebriYGtsAYdojI6jS82aMRMnuKKicTSDxskQzCgzwdGJmpBBCQsxKsbpKEEeIo9GwAa7m3735b7Po6pO/X57/qg6deqce2/f2+JKyFnr3FXnnKq6v733d7++v13C3Jds3brV27Hj+QLsDwF34YUXjqxdu3aTqvyabdnT47h1snNujaouc6oDqlpV1TKKD3iqagAjAspLewmgyU2ciDjAIsQiEohIw4jMipFxY7xDBb+w2/jeM57jqadffPq5x3c8PgV469evL27cuLG1Y8cOS8+SpOdYTjrppOLevXsdoNdff/3ZcWTfGATBZWEYbbbO9qlTnHOoKk4dKGi6wvzflyz5fJpID9qHIgIiGBFEBGMMYgTP82rFYvHZcqV8nzGFu+6446s/SWUze/fujQDXe1sBzKpVq8pHjhwJt2/ffoaq3DgzPfPmOI4LrVarLbSmVkBEZJ57/FO9tPdYUyuoqhERMcZQKBTwfT8aGhz6G0f86TvvvPPZVatWlY4cOdJMr1NpW350dLQ6NjYWbd++/ZpmI/h8rVZfGYYhYiQ2IgZE/omFfIkKUnWqTlX9UrHEQH//4Upf+b133HHHvaOjo8WxsbEG4AQwa9asKR86dMht27btmqAZ/eXM9EwB0VjEeP+ChF5QGc45KyL+4OBgVK4Ur7/rrrvuXbNmjTl06FDgbdq0qfjCCy94V1565Ran3DE9Pd0nIlbE+AlC/sXLLyLGADYMwoLvFy5ft27tvTt37pzctGkTHtDXbDa9zWec8af1Wv1VzrpYED/xkCXGpX9+vB/7x+QEo6qxc66/v39gdNeun98N+AL0n3/+ReeXi8V7642GeMYYnU84eXkpQ4/zhFQmtc5pf1+fbQTB6x544EcP+oDp76u8sdmIPBTrXCeZdQJ95w4LCa4vJ+v3Ct9J04Kqa7XiQn+1bxvwkD86OrqyFdutrTgCQTR3dftCSfJe943lmHpZAB2yMGR07gc9HuF7T1ad/3oRabUi/IJ3yeDg4Er/xBNP3hxHrVOsjRExZr7Fpgk2d492Bk1xdSxXkPlWKUsz3QJQnv8LzS/xWPeW2FlardbGjRs3nupXq6UtNnYl51RFXIZ6oZ0A5to3LTnSX7qtqt1F2wL40EUQkPtKdG5xqUuwdFdJAO2zVBFVVWtdpa/Sd4aPmk3ORkmVB6KpZTVdpKQXzi385keG5IVWIR9G8sft33QeqdrfJX2AZL9JauWlWFozweeNCeqsE69Q2OSrcyfEsUXV4egUe5IuMkO6thUyFxn5QKgqidKkvWChfYlqUrcbz6CqxHGMEdOFhja6OgvvHPdGBl3I0tqLlq7IlvxvG+P73gm+dbrSWptoFgVJoK1tYTUVUXKLyJAhuQJZuiwu+cZFEwR5nkfUalGfmcH3PZYtGyEKI5xzGTykRzolUajOQUQq6DwK6wamzoMGxarFFd1KX9UOW2c7Hqupd6crb0O6I5BmyOgsTDoXZ2elCxfwTGLxiclJli0b5srLr+a1Wy9gy5bN3PiRT/HoT59kYKAf61xPH5z3cW2Lkllada5g2hUQewJjJ16IqMU5N+y72PU5a0Ek+5+IpLJ0C4pIphCjoG3zaxs5kkJes3t5YgjDCHWOG65/E//unTewfO2JxLUpPC9xCWcdoqnysxWni2/ncM0LlcaCtqlV0/42J7DO50baFbusdX2+VVe2zmVBrp3iMstngqYLTBXiDKAm9feOIvJB0BghtjGVcolP3vQhLr7iMr57z7d57m/u4trffAODg/1Ya5MbS5enIakidU6q09QBNKcU1wmOmvf4XiR0FKSqWGsrvrWu6JzDpBpI4K9Z8SOZzwvaRoYIagWR1HdF8ykgiw9GfCamZ3jfe97BxVdczbe+eSf//v2/T7PZ5JQNJ3L1669C0SQwGsG6PNxTNOTeqm0k5FDQi4zM+nn3mBsjnCrqXNFXtb5zDozpiqaS5ijpwAJJXUCQFDGdcrCTJjWrENpCrFg+AgjPP7+HYqFI0S8wNT0DxqNRbzBbq+P5PqViERHp8lvt6me6q1TNRYZepcypEbrrBXHOYZ3zfWutUecyjiizYebH3YhQSYQ1kiDCpJZX58DInPQoAr7vMzFxlP0HDrJsZJjTN29kw0nraU7P8P73vhNrLeMTk/y3W76IcxYR02P5nrfrHLt2DNBcUNT502iXcziHOufJljNeEQdB4EkGd8mXzTlB0nye8m/td4eP6/6+4PtEUcT4xARv2vYbnH7aJtatXc2vn7mF0RXLKVcrhM0AVaVUKjE5OcWb3/ouavUGRd/HuY5QSiK0yynBuY4Cuq3vupVAPrB2kKCqlCvllo+qUXWASYNPpwxLipo0KBnJAlPb30UENSZjbtuq84xhamqadetW84H3/g4XnH8O69etoVAoEIYhUdTiO9/7ASuWL+OVv/4KwnCG2VqNOI4Ty2iWEsiSfQ8a2sek53fFh1RhXW1VTzmt6lDnjJ9BJ+dlwjxdsOvwQ6bDtSQLSbXkgIJnmJqZ4bWXXMjHPvx7rD55A4QBk+MT1Gp1hoeH+PwXv8RHP/FfWbN6JXd+/XZOO3UjU9MzmWAi0GrFGONl/u26cnzO76HLHdqpU7W7+uuqDtvXOCXxf6dtn0hK4jbE0s9K++YO8lBs/66JFYwIs7U6r9iymc986iMsXzbM7V/4X9z65/8TEfA8D+csDz/yKOvWrEYQDh06gu/7XX7daDYpl0qEQYCzroMC53LnubYVO7HAabb+REHJ7x13cpmc7e+M5iyvWV3h5vGvjiXQHiu0ISoQBAFv+DdX079iOX/x5a/xwQ99lI98/I95+JHHqFTKCIb+/v42ZZ24WrpwY4TZWo2rrriUO+/8Cu/6nRtoNBpZWah0XEJ71kAbJb3r1bzC6GH6FOOyjQ43T37NBRzn5o/IuajsbCLEyPAQcRjyyE8eZ9WqlaxZtQoESqUiR8fGOHz4COMTE7RaLfqqFWIbI8bgnNJqxVxy8QWMjq7gsksvpFQqEsdxVoy7hdaQjw1tVM9bM3Qjw2/rRLWbsBCZS2y0A52iiJjks3QV7jjn8H0PvzxMoeAzOTlFX7XC//3mPXz///2QKIx49avO5PWvu5JNGzdw6qZTKBWL/GL3XsbHx/F9jzAI0DAkCEKsc/ieRxCGSaYxhrmslXZF/w6HoHO6zHyLBIo/f3/dKRm7evwcWZIJ325MSLemgD179/G/b/sfHDp8hOu2b+O8c8/mhHVrWDk6yrp1q+kbGQHPg1aLoFbnsSd28umb/xTP87Cx7eYjndKMAk48YR1TUzPMzM5mMaPTJ2RsQc6N86Uy85I6qnQQcExGr11apn2fYjL2RxU8zwDK+PgEQ0MDPP3Mzzn3nH/Ff//sJ1m7ZhWqEMcx5VKJffsPcN/3d7B7zz5e2L+fQ4eO8MijjxMEAWvXrCYImpmfGxHqjTrnveZsvnDrZ3niiad4z+9+CGtdSqZoVyVIzo3np4/m8uX+sRiWPGMjPXyLJP8P8ZJuD5Rrt7+Bt711O2ecfhrOWeqNJpNT0zjnGBwY4Kt//Q1u/tytjE9MJP7neagqJ284kQ0nncDOnz1LGmqy2qMZhGw5YzN9fVU2bTqZ5cuWsf/AQUrlEjjpiU05qkDzOX9BBJglIKC3Qe98NiJJIOuv8qmb/oCrrriUZjPg2Z/vYs3qVTiXcExDAwP86IGH+P0P38TgwADr1qzBeAYbW5xzfOZTH+O888/hP9/4cf7iy1/DM92lcBiE2NgShRHWWsIoIVFi6ygVi715rMfyx0aA6UTIY7zp/kwaAxCh0Wjwgfe+k8suvZgDBw/zgd/7MFuvfCO3f+XrVKtVolYMRvjG336Lgl9gZHiYmZkaExNTBEFIX18f69auxrZanHbqRlpRq+NeSQjItnCNZwjCkBPXr+Pr/+eL/PYNb6FWb+B5Hr7nd/l275rnf6cK6Nbe0t4iio1jqtUKp5+2kSiKePyJndxz7/fwfZ8f7Lgf5yzVaplKtYK1lkqlTL1e56ortvK2t74ZVaXVimi1WqAQhmHaxua13TlOYkKDc895NedcdCHbrrmaUqlIrVbjxYmJhFuYg4aF36qLxIAFeVdNyc40L8ZxTGxjwjBieGgII0J/Xx/NZsDuPS8wPfMEu/e8wOHDY1x6yYV88uM3Mjg8xP6Dh/nh/T/GeB6a9hj5YmW+thhNagVXnyUMI5rNJq/516/mogvO5bbb/5J6o5lScOTIjwVjgFtaDOhpEHp77mq1wtDgIGEYMTY+zkB/P7ue/wW/+5/+EHWO4eEhLt16AW/5zWu44LxzCIOQ5myN4aEB4th2mpX8inPIzFNf7RrfGIMRIQxD3vn267jmLdfy+BM7ufvb9zEyNIiL3UvPAr2nm546wTMGp5Yf3v8gX/rKX7Fv30He8VvXcc7ZZ7HplA0sGxlmxYpl9FWrxNYiIjSbTZpBgOd5tOK4hz6hw07nCrSs2CHfuHVSc9SKiesTSTVpXVccWAQBi9QB2s1Tt5dqxKDqmJyaYcXyEZ56+lkuv+QiLjz/NaxcuQJ1jjCKKPgFgjDk4KEjjAwPUW800mJJumnrNKWqdtPdmfD5FJdRZWkHqo5isYBfKqXQd93ZQBdFgHYTBou8jDEEYYQxwg3XvYnrr93G5lM3UiwUaAYBk5OTOJe4xRM7n+Kjf/QZDh0+wluvfRPve/dvE4RhO77nHbsrgWsuSOVZ4u7vkre1ll3P/YKpsXH2vLCfQqGQcItd/OD8ccw5lyjg2K6vuLQVMSKEQcjIyFCS9y/fSqsVE8cx080g8UvjISa5+Uc+cTOPPPo4y5eNcPPnPs8rX7GFiy86j+npma5U5fLHue0v7Qq6uQJJBBtbYuvo7+/nc7fcxu1f+SuOHH2RSqWCdTZbuy7m1rpId6W5/9zuHG/68Ae54rKLuPtb3+W33vV+bvr0n9BoNvE8g3OWgucxPjHJkaNjrFo5ysBAP5Vymed3783OcVkF57qsm/kDnc6uO1VDvd7AGxxCncWlqe/o2HhSFB2LS5xHLl+XMmIiZDn4lWeewXnnns1DjzzGf/yDm5iZrdFsNmhFLW7+5B8SBAFGDNbaJL25MC2akna46BfwPJ9KpZxVlOpclg26m5mEZWovOI4tfX1Vvvv9HXz0xo/x0MM/xTpHyfcoGZO09T3bYLrI5IyfEgHeUvJAHMeMDA1RKZV4+tld1Gp11q5exexsjSefeoZarU65XGZ4aBAxSakcW0crimhFLcYnJtl34CBRq8WPH/oJDzz4MNVqmVKpSHVwIGn+2gxQZ9oNEcFZi7OOgu8ThhGfu+WLFAtFqn0VXJzb29Tu3aFjFDOg6vzFsmDel1QV6yxOXTaZGVuLU6WvWkWM8OTOp3nyqafZ+bNnOTo2TqVSplQusWHDidx9z3f45t3fJmpFHD58lGYQYq3l1i98iddd+Vr+9p7vUK6UsdZ17fw0g4Dq8BDFqWmaQYhfKLByoJ9WbLP9xIS2695FXkwuVVVfXcoVLVoEdCKyjS02tunmSVIJPvmzZ7j2be8hCEI2nHQCZ245ndv+7GZOWL+W4eEhqink49hSq9eZnp5h/4FDPPbkU/zDj37M1/76G4BQLpWS+IBgraWvWuHe7/w9v3bbl3nyqWc4ePAw1WqFKGp1pcjjsj4ZcWp9hVihuJTyF4Q4tpRKRSqVMrO1Os4pm0/byFWXbeXSi8/jNWefxcCKZRDHTLw4wdGxF9m9Zy9jL44zNTVDrV4njCJUlYLvMzI8xG9cfTmnbTqFf3zwEfYfPNzh+JzD832mZ2b5Dx/6GMYYBgb6u/cM5tspXnzGKCniRWJf0AjV6rHmndr51FnLQH8f/3D/g/yXz9zC2WedyQc/8G5ed+VrqVbK7H5hP/f83X08+vhOnn52F/v2H2RicopGvUl73njuqIxQ8AsM9PdRKpeyTZhWHCf7DigFv8DoimU464idy7HS7epwgZ3hRafQXeQrBIgsekHsHNW+Cg8/+gT/+OAjvO/db+ffvmUbz+/eyx//ya386IGH2fX8bqampnGqFAuFJOoXk0Dle/2dnSOkp7fQLMXG1lKr1ekfXUEQJLxgqVikFdtsdwg0qRzJI6Cb7VviK/BBG0tpBlSTVDg7W+Ndb7+OKGrx+u3vYNdzu4laLcqlIpVKhWUjIylFlte2pDSWHHOo0qpQKpa45Qu38+LEJH/3vR8Qt2KKxWJa43cs3oG8zimrj2PIsC4rV656tNWKz0qrD3Ms0KhzlMslrLOMjY1RqVSpVispGdFLpEr3nmJutkgWmBNsrz0IAmZmZqlWK1Sr1WwDVLs2PucpdXXJ1ncgplDwH/aBMWEpHWGSj5tBgACjK0ZxKTOb8fY5QTWdGBHpnSlaJD0plIpFVq0cxVqXWD6L2vkhqF5rH5/1E0Zbx3zn9KAeh+e05wLiOO4abFJRRHNTQwqSKiEZGpOMr5c5M3M91nMQpyXunHEY5psE0+Me1U0D7EEf3G4BnFMRkSU7T8YOt/9qZ0gqm0xWclNj2u0C+WFJZc5Obu/Wti4wAQa/FKMlCFiru/0oinb5XiFKaoHjvVNbnZoRpe1psc7WunaNy2XDFguNwS6ojN4dXj1mrb/IsgUI4jh6zm80GnsGB4b2CpxKMmxljudmDjK4J5/bE2aaY9ITMkWEJS1adf7JUaUzuZq1xscvvxMwIHsajcZeP47jcUQfRORUbU8V/BIj6x2450iu/Eiw5LLEAsvu8mSdfxp0PrL0eJdrxKDog3EcT/iAbbVa9/le4frYqpElFEXHri9zsSCb9OxeqR7PsHSPUvQlP4OoRnyJ4yi6D3AeMBxF0XSlUjld0ZMVtcfrBseOtr07NkvG1PEXNou/rBgxxsj3p2emvwo0PZJGqOhhDhT8whXW2kpaKPxKnvvs2rNbVBFzSdG5W3K/tO0diuf7/lQziD4Rx62DwHT7sbhiK27V/YJ31PP9i51zvgi/UiT8M7+sKp7ve1FsW3/UaNQfBmaBGS8XzEtRFB0oFIr7fd87K30euP2bvsweFFu6DyUPuRrf9yasjT9dq9X+HqgD40Dg5S6wQDGKwgOgPy0U/EEROQFoo0Tm2YJ9OT04pj2GkvQR2pYxsiMMg882m8225V8EGkDcFswAJaAPWAYMAQOVSuVMY/wLRHgVqusVKXdXX/oyMXj+OQVBoSki+0Efsza+v9ls7kwFnwYmgBoQtR+dJaeEIlABBoFhoAyUPc9b7nneCb7vn4TIeoFVIjICDIBUVLUE+CLip/eRX3H8yCPPqWoMxCISqmpThFlVnVDlKOi+OI73RlG0LxU2SN9TwAzQbAsP6P8HZkyrH+Z37SAAAAAASUVORK5CYII="></div>
 <div class="title"><b>Babel</b><span id="sub">Starting…</span></div>
 <div class="chip" id="chip" data-s="loading"><span class="dot"></span><span id="chiptext">Starting</span></div>
</header>

<div class="view" id="historyView">
 <div class="setup" id="setup"><b>Finish setting up</b>
  <div class="step" id="st-access"><span class="ck"></span><div class="l">Allow Accessibility<small>So Babel can hear your shortcut and type for you.</small></div><button class="btn" data-a="access">Open Settings</button></div>
 </div>
 <div class="meetbar" id="meetBar"><span class="dot"></span><span id="meetText">Transcribing</span><button class="btn" id="meetStop">Stop</button></div>
 <div class="meetlive" id="meetLive"></div>
 <div class="upbar" id="upBar"><span id="upBarText">A new version of Babel is ready.</span><button class="btn" id="upBarMore" data-a="settings">Details</button><button class="btn primary" id="upBarInstall" data-a="installUpdate">Install</button></div>
 <label class="search"><svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2"><circle cx="7" cy="7" r="5.2"/><path d="M11 11l3.5 3.5" stroke-linecap="round"/></svg><input id="q" placeholder="Search dictations" spellcheck="false" autocomplete="off"><span class="kbd">⌘F</span></label>
 <div class="chips" id="chips"></div>
 <div class="dayhead" id="dayhead"></div>
 <div class="hint" id="hint"></div>
 <div class="list" id="list"></div>
 <footer>
  <label class="sw"><input type="checkbox" class="tg" id="login">Open at login</label>
  <span class="sp"></span>
  <button class="btn" id="meetBtn" title="Transcribe the call you're in">● Meeting</button>
  <button class="btn" data-a="window">Open window</button>
  <button class="btn" id="settingsBtn">Settings</button>
  <button class="btn" data-a="quit">Quit</button>
 </footer>
</div>

<div class="view" id="settingsView">
 <div class="shead"><button class="btn" id="backBtn">‹ History</button><span class="sp"></span><b>Settings</b><span class="sp"></span><span style="width:70px"></span></div>
 <div class="scroll" id="settingsScroll">
  <div class="restart" id="restartBar"><span>Restart Babel to apply this change.</span><button class="btn" data-a="restart">Restart</button></div>
  <div id="groups"></div>
  <div class="group"><div class="gt">Updates</div><div class="card">
   <div class="item"><div class="l"><span id="upTitle">Babel</span><div class="upst" id="upStatus"></div></div><button class="btn" id="upCheck" data-a="checkUpdates">Check now</button></div>
   <ul class="uplog" id="upLog"></ul>
   <div class="upbtns" id="upBtns"><span class="sp"></span><button class="btn" id="upTerm" data-a="updateInTerminal">Open in Terminal</button><button class="btn primary" id="upInstall" data-a="installUpdate">Install &amp; Restart</button></div>
   <div class="item"><div class="l">Check for updates automatically<small>A few times a day. Babel never installs without asking.</small></div><input type="checkbox" class="tg" id="upAuto"></div>
  </div></div>
  <div class="group"><div class="gt">Your data</div><div class="card"><div class="btns">
   <button class="btn" id="exportAll">Export all dictations</button>
   <button class="btn" data-a="reveal">Show data folder</button>
   <button class="btn" data-a="log">Open log</button>
   <button class="btn" data-a="repair">Repair Babel…</button>
   <button class="btn danger" id="clearBtn">Clear history</button>
  </div></div></div>
  <div class="about" id="about"></div>
 </div>
</div>
</div>
</div>
<!--history-lib-->
<script>
const post = (action, extra) => { try { window.webkit.messageHandlers.bark.postMessage(Object.assign({action}, extra || {})); } catch (e) {} };
const LABELS = {idle:'Ready', recording:'Listening', transcribing:'Transcribing', loading:'Starting', error:'Error', noperm:'Needs access'};
const $ = id => document.getElementById(id);
const IS_WINDOW = document.body.classList.contains('window');
let HISTORY = [], IDX = BabelHistory.index([]), CFG = {}, STATUS = {}, LIMIT = 200;

const HOTKEY_PRESETS = [['mod:63','fn (🌐)'],['mod:61','Right ⌥ Option'],['mod:54','Right ⌘ Command'],
 ['mod:62','Right ⌃ Control'],['mod:59','Left ⌃ Control'],['mod:60','Right ⇧ Shift']];
let HK = {value:'mod:63', name:'fn (🌐)', short:'fn', recording:false, error:''};
const SETTINGS = [
 {group:'Shortcut', items:[
  {k:'hotkey', label:'Hold to dictate', hint:'Hold it, speak, and let go.', type:'hotkey'},
  {k:'hands_free', label:'Hands-free dictation', hint:'Talk without holding the key. Press it again to finish; Esc cancels any recording.', type:'select', opts:[['double_tap','Double-tap the shortcut'],['chord','Shortcut + Space'],['off','Off']]},
  {k:'paste_last', label:'Type your last dictation again', hint:'For when it went to the wrong place.', type:'select', opts:[['ctrl_alt_v','⌃⌥V'],['ctrl_cmd_v','⌃⌘V'],['ctrl_shift_v','⌃⇧V'],['off','Off']]},
 ]},
 {group:'Typing', items:[
  {k:'delivery', label:'Where your words go', type:'select', opts:[['auto','Text field, or a toast if none'],['type','Always type them'],['popup','Only show a toast']]},
  {k:'insert_method', label:'How text is entered', hint:'Typing keeps your clipboard untouched.', type:'select', opts:[['type','Typed in'],['paste','Pasted (⌘V)']]},
  {k:'trailing_space', label:'Add a space after each dictation', type:'toggle'},
  {k:'spoken_commands', label:'Say “new line” or “new paragraph”', hint:'Also “neue Zeile” and “neuer Absatz”.', type:'toggle'},
 ]},
 {group:'Your words', custom:'words'},
 {group:'Microphone', items:[
  {k:'input_device', label:'Microphone', type:'device'},
  {k:'duck_volume', label:'Turn the volume down while you dictate', hint:'Back up as soon as you finish.', type:'toggle'},
 ]},
 {group:'Meetings', items:[
  {k:'meeting_ask', label:'Ask to transcribe calls', hint:'When Zoom, Teams, FaceTime, Meet or another call app starts using the microphone. Off: start it yourself with ● Meeting.', type:'toggle'},
  {k:'meeting_speakers', label:'Tell the other speakers apart', hint:'After the call: Speaker 1, 2… that you can rename. Downloads a small speaker model once.', type:'toggle'},
  {k:'_meeting', type:'meeting'},
 ]},
 {group:'Recordings', items:[
  {k:'keep_audio_days', label:'Keep recordings', hint:'To play them back or transcribe them again. They stay on this Mac.', type:'select', opts:[[0,'Don’t keep them'],[7,'For 7 days'],[14,'For 14 days'],[30,'For 30 days'],[90,'For 90 days'],[-1,'Until I delete them']]},
  {k:'_audio', type:'audio'},
 ]},
 {group:'Feedback', items:[
  {k:'sounds', label:'Sounds when recording starts and stops', type:'toggle'},
  {k:'show_hud', label:'Show the “Listening…” pill', hint:'At the top of the screen while you talk.', type:'toggle'},
  {k:'toast_seconds', label:'Keep the toast on screen for', type:'select', opts:[[5,'5 seconds'],[10,'10 seconds'],[20,'20 seconds'],[30,'30 seconds']]},
 ]},
 {group:'App', items:[
  {k:'show_in_dock', label:'Show in Dock', hint:'Off: Babel lives only in the menu bar.', type:'toggle'},
  {k:'_login', label:'Open at login', type:'toggle'},
 ]},
 {group:'Speech', items:[
  {k:'model', label:'Speech model', hint:'Transcribe 2 Nano is more accurate and knows 14 languages.', type:'select', restart:true, opts:[['transcribe2','Cohere Transcribe 2 Nano'],['bark','Underdog Bark 3.0']]},
  {k:'language', label:'Language you speak', hint:'Transcribe 2 Nano. Choosing it helps with short dictations.', type:'select', opts:[['auto','Detect automatically'],['en','English'],['de','German'],['fr','French'],['es','Spanish'],['it','Italian'],['pt','Portuguese'],['nl','Dutch'],['pl','Polish'],['el','Greek'],['ar','Arabic'],['zh','Chinese'],['ja','Japanese'],['ko','Korean'],['vi','Vietnamese']]},
  {k:'transcript_mode', label:'Filler words', hint:'Transcribe 2 Nano.', type:'select', opts:[['clean','Leave out “uh” and repeats'],['verbatim','Keep everything as spoken']]},
 ]},
 {group:'Advanced', items:[
  {k:'fast_engine', label:'Fast engine', hint:'Runs Transcribe 2 Nano on Metal kernels written for Apple’s GPUs: the same text, several times faster, less memory. Needs macOS 26. Gets its model ready by itself the first time (a minute or two, about 1 GB).', type:'toggle', restart:true},
  {k:'device', label:'Run the speech model on', type:'select', restart:true, opts:[['auto','Automatic'],['mps','Graphics chip (faster)'],['cpu','Processor']]},
  {k:'min_hold_seconds', label:'Ignore shortcut taps shorter than', type:'select', opts:[[0.2,'0.2 seconds'],[0.3,'0.3 seconds'],[0.5,'0.5 seconds']]},
 ]},
];

function buildSettings(){
  const root = $('groups');
  for (const g of SETTINGS) {
    const grp = document.createElement('div'); grp.className = 'group';
    grp.innerHTML = '<div class="gt"></div><div class="card"></div>';
    grp.firstChild.textContent = g.group;
    if (g.custom === 'words') { buildWords(grp.lastChild); root.appendChild(grp); continue; }
    for (const it of g.items) {
      if (it.type === 'meeting') {
        const row = document.createElement('div'); row.className = 'item';
        const l = document.createElement('div'); l.className = 'l';
        const u = document.createElement('span'); u.className = 'usage'; u.id = 'meetNote';
        u.textContent = 'Babel records your microphone and the call’s sound, on this Mac only. Tell everyone before you start.';
        l.appendChild(u);
        const b = button('Transcribe a meeting', () => post('meetingStart')); b.id = 'meetStart';
        row.append(l, b); grp.lastChild.appendChild(row);
        continue;
      }
      if (it.type === 'audio') {
        const row = document.createElement('div'); row.className = 'item';
        const l = document.createElement('div'); l.className = 'l';
        const u = document.createElement('span'); u.className = 'usage'; u.id = 'audioUsage'; l.appendChild(u);
        const del = button('Delete all', () => {}, 'danger'); del.id = 'audioDel';
        armButton(del, 'Delete all', 'Click again to delete', () => post('deleteAudio'));
        row.append(l, button('Transcribe a file…', () => post('transcribeFile')), del);
        grp.lastChild.appendChild(row);
        continue;
      }
      const row = document.createElement('div'); row.className = 'item';
      const l = document.createElement('div'); l.className = 'l'; l.textContent = it.label;
      if (it.hint) { const s = document.createElement('small'); s.textContent = it.hint; l.appendChild(s); }
      let ctl;
      if (it.type === 'hotkey') {
        ctl = document.createElement('select'); ctl.id = 'hkSel';
        for (const [v, txt] of HOTKEY_PRESETS) { const o = document.createElement('option'); o.value = v; o.textContent = txt; ctl.appendChild(o); }
        const c = document.createElement('option'); c.value = 'custom'; c.id = 'hkCustom'; c.hidden = true; ctl.appendChild(c);
        const sep = document.createElement('option'); sep.disabled = true; sep.textContent = '──────────'; ctl.appendChild(sep);
        const r = document.createElement('option'); r.value = 'record'; r.textContent = 'Record a key or combination…'; ctl.appendChild(r);
        ctl.addEventListener('change', () => {
          if (ctl.value === 'record') { HK.recording = true; HK.error = ''; showHotkey(); post('recordHotkey'); }
          else if (ctl.value !== 'custom') post('set', {key:'hotkey', value: ctl.value});
        });
        row.append(l, ctl); grp.lastChild.appendChild(row);
        const msg = document.createElement('div'); msg.className = 'hkmsg'; msg.id = 'hkMsg'; grp.lastChild.appendChild(msg);
        continue;
      } else if (it.type === 'toggle') {
        ctl = document.createElement('input'); ctl.type = 'checkbox'; ctl.className = 'tg';
        ctl.addEventListener('change', () => setValue(it, ctl.checked));
      } else if (it.type === 'device') {
        ctl = document.createElement('select'); ctl.id = 'devSel';
        ctl.addEventListener('change', () => setValue(it, ctl.value));
      } else {
        ctl = document.createElement('select');
        for (const [v, txt] of it.opts) { const o = document.createElement('option'); o.value = String(v); o.textContent = txt; ctl.appendChild(o); }
        ctl.addEventListener('change', () => setValue(it, ctl.value));
      }
      ctl.dataset.k = it.k; row.append(l, ctl); grp.lastChild.appendChild(row);
    }
    root.appendChild(grp);
  }
}
function showHotkey(){
  const sel = $('hkSel'), msg = $('hkMsg'), custom = $('hkCustom');
  if (!sel) return;
  custom.hidden = HK.value !== 'custom'; custom.textContent = HK.name;
  sel.value = HK.recording ? 'record' : HK.value;
  sel.disabled = HK.recording; sel.classList.toggle('rec', HK.recording);
  msg.className = 'hkmsg';
  if (HK.recording) { msg.textContent = 'Press the key or combination you want to hold (Esc cancels)…'; msg.classList.add('show', 'rec'); }
  else if (HK.error) { msg.textContent = HK.error; msg.classList.add('show', 'err'); }
  document.querySelectorAll('.hkname').forEach(e => e.textContent = HK.short);
}
function setValue(it, v){
  if (it.k === '_login') { post('login', {on: v}); return; }
  post('set', {key: it.k, value: v});
  if (it.restart) $('restartBar').classList.add('show');
}
function fillDevices(){
  const sel = $('devSel'); if (!sel) return;
  const cur = CFG.input_device || '', names = (STATUS.devices || []).slice();
  if (cur && !names.includes(cur)) names.push(cur);
  const opts = [['', 'The Mac’s default']].concat(names.map(n => [n, n + (STATUS.devices && !STATUS.devices.includes(n) ? ' (not connected)' : '')]));
  sel.innerHTML = '';
  for (const [v, txt] of opts) { const o = document.createElement('option'); o.value = v; o.textContent = txt; sel.appendChild(o); }
  sel.value = cur;
}
function fillAudio(){
  const u = STATUS.audio, el = $('audioUsage'); if (!el || !u) return;
  const mb = u.bytes / 1048576;
  el.textContent = u.files ? u.files + (u.files === 1 ? ' recording, ' : ' recordings, ') + (mb >= 1000 ? (mb / 1024).toFixed(1) + ' GB' : Math.max(1, Math.round(mb)) + ' MB') : 'No recordings kept.';
  $('audioDel').disabled = !u.files;
}
// Your words: the Dictionary and Snippets
const WORDS = {
  dictionary: {a: 'heard', b: 'write', title: 'Dictionary', hint: 'Names and words Babel gets wrong: what it hears, and how you write it. Correcting a dictation in your history can add them too.', pa: 'Babel hears…', pb: 'Write it as…'},
  snippets: {a: 'say', b: 'text', title: 'Snippets', hint: 'Say the phrase and Babel types the text: an address, a link, a sign-off.', pa: 'When I say…', pb: 'Type this…', multi: true},
};
function buildWords(card){
  for (const kind of ['dictionary', 'snippets']) {
    const w = WORDS[kind];
    const head = document.createElement('div'); head.className = 'item';
    head.innerHTML = '<div class="l"></div>'; head.firstChild.textContent = w.title;
    const s = document.createElement('small'); s.textContent = w.hint; head.firstChild.appendChild(s);
    const filter = document.createElement('input'); filter.className = 'wfilter'; filter.placeholder = 'Find…'; filter.id = kind + 'Filter'; filter.hidden = true;
    const list = document.createElement('div'); list.className = 'wl'; list.id = kind + 'List';
    const add = document.createElement('div'); add.className = 'wadd';
    const ia = document.createElement('input'); ia.placeholder = w.pa;
    const ib = document.createElement(w.multi ? 'textarea' : 'input'); ib.placeholder = w.pb;
    const arrow = document.createElement('span'); arrow.textContent = '→';
    const btn = document.createElement('button'); btn.className = 'btn'; btn.textContent = 'Add';
    const doAdd = () => {
      const a = ia.value.trim(), b = w.multi ? ib.value.replace(/\s+$/, '') : ib.value.trim();
      if (!a || !b) return;
      const items = (CFG[kind] || []).filter(x => x[w.a].toLowerCase() !== a.toLowerCase());
      const e = {}; e[w.a] = a; e[w.b] = b;
      saveWords(kind, [e].concat(items)); ia.value = ''; ib.value = ''; ia.focus();
    };
    btn.addEventListener('click', doAdd);
    ia.addEventListener('keydown', ev => { if (ev.key === 'Enter') { ev.preventDefault(); ib.focus(); } });
    ib.addEventListener('keydown', ev => { if (ev.key === 'Enter' && (!w.multi || ev.metaKey)) { ev.preventDefault(); doAdd(); } });
    filter.addEventListener('input', () => fillWords(kind));
    add.append(ia, arrow, ib, btn);
    card.append(head, filter, list, add);
  }
}
function saveWords(kind, items){ CFG[kind] = items; fillWords(kind); post('set', {key: kind, value: items}); }
function fillWords(kind){
  const w = WORDS[kind], list = $(kind + 'List'), filter = $(kind + 'Filter');
  if (!list) return;
  const items = CFG[kind] || [];
  filter.hidden = items.length <= 10;
  const f = BabelHistory.fold(filter.value.trim());
  list.innerHTML = '';
  for (const e of items) {
    if (f && !BabelHistory.fold(e[w.a] + ' ' + e[w.b]).includes(f)) continue;
    const r = document.createElement('div'); r.className = 'wr';
    const h = document.createElement('span'); h.className = 'h'; h.textContent = e[w.a];
    const ar = document.createElement('span'); ar.textContent = '→'; ar.className = 'h'; ar.style.flex = 'none';
    const v = document.createElement('span'); v.className = 'w'; v.textContent = e[w.b];
    r.append(h, ar, v);
    if (e.learned) { const t = document.createElement('span'); t.className = 'tagl'; t.textContent = 'learned'; r.appendChild(t); }
    const x = document.createElement('button'); x.className = 'x'; x.textContent = '✕'; x.title = 'Remove';
    x.addEventListener('click', () => saveWords(kind, items.filter(i => i !== e)));
    r.appendChild(x); list.appendChild(r);
  }
}
// A button that asks for a second click instead of a dialog
function armButton(b, label, armedLabel, action){
  let timer = null;
  b.addEventListener('click', ev => {
    ev.stopPropagation();
    if (b.classList.contains('armed')) { clearTimeout(timer); b.classList.remove('armed'); b.textContent = label; action(); }
    else { b.classList.add('armed'); b.textContent = armedLabel; timer = setTimeout(() => { b.classList.remove('armed'); b.textContent = label; }, 4000); }
  });
}
function fillSettings(){
  fillDevices(); fillAudio(); fillWords('dictionary'); fillWords('snippets');
  document.querySelectorAll('#groups [data-k]').forEach(c => {
    const k = c.dataset.k, v = k === '_login' ? CFG._login : CFG[k];
    if (v === undefined || c.id === 'devSel') return;
    if (c.type === 'checkbox') c.checked = !!v; else c.value = String(v);
  });
}
function showView(v){
  if (v === 'settings' && !IS_WINDOW) { post('settings'); return; }
  document.body.dataset.view = v;
  if (v === 'settings') { $('settingsScroll').scrollTop = 0; post('devices'); }
}

function showUpdate(u){
  const st = $('upStatus'), log = $('upLog'), btns = $('upBtns');
  $('upTitle').textContent = 'Babel ' + u.version;
  $('upAuto').checked = !!CFG.check_updates;
  $('upCheck').disabled = u.busy || !u.supported;
  st.className = 'upst'; log.innerHTML = ''; btns.classList.remove('show');
  $('upInstall').hidden = true; $('upTerm').hidden = true;
  const when = u.checkedAt ? ' · checked ' + new Date(u.checkedAt).toLocaleTimeString(undefined, {hour:'2-digit', minute:'2-digit'}) : '';
  const on = u.branch && u.branch !== 'main' ? ' (branch ' + u.branch + ')' : '';
  let banner = '';
  if (u.state === 'unsupported') {
    st.textContent = 'This copy has nowhere to get updates from. Install the newest Babel download (or a git checkout) once to get them here.';
  } else if (u.state === 'checking') {
    st.textContent = 'Checking for updates…';
  } else if (u.state === 'installing') {
    st.textContent = 'Installing the update… Babel restarts by itself.';
  } else if (u.state === 'available') {
    const n = u.new === 1 ? '1 change' : u.new + ' changes';
    st.textContent = 'Update available: ' + n + (u.latestVersion ? ', version ' + u.latestVersion : '') + ' (' + u.latest + ')' + on;
    st.classList.add('new');
    for (const c of u.changes) { const li = document.createElement('li'); li.textContent = c; log.appendChild(li); }
    btns.classList.add('show'); $('upInstall').hidden = false;
    banner = 'Babel update ready: ' + n + '.';
  } else if (u.state === 'terminal') {
    const what = (u.reason || '').includes('app') ? 'the app itself' : 'the speech engine';
    st.textContent = 'This update also changes ' + what + ', so the installer has to run in Terminal. It keeps your history and settings.';
    st.classList.add('new');
    btns.classList.add('show'); $('upTerm').hidden = false;
    banner = 'Babel update: finish it in Terminal.';
  } else if (u.state === 'error') {
    st.textContent = u.error || 'The update check failed.'; st.classList.add('err');
  } else if (u.state === 'current') {
    st.textContent = 'Up to date' + on + when;
  } else {
    st.textContent = CFG.check_updates ? 'Checks for updates by itself.' : 'Automatic checks are off.';
  }
  $('upBar').classList.toggle('show', !!banner);
  if (banner) $('upBarText').textContent = banner;
  $('upBarInstall').hidden = u.state !== 'available';
  $('upBarMore').textContent = u.state === 'terminal' ? 'Finish' : 'Details';
}

window.barkUpdate = p => {
  if (p.status) {
    const s = p.status;
    $('chip').dataset.s = s.state; $('chiptext').textContent = LABELS[s.state] || s.state;
    $('chip2').dataset.s = s.state; $('chiptext2').textContent = LABELS[s.state] || s.state; $('chip2').title = s.text || '';
    $('sub').textContent = s.text || '';
    $('login').checked = !!s.login;
    $('st-access').classList.toggle('done', !!s.access);
    $('setup').classList.toggle('show', !s.access);
    STATUS = s;
    if (s.settings) { CFG = Object.assign({}, s.settings, {_login: !!s.login}); fillSettings(); }
    if (PLAYING !== (s.playing || null)) { PLAYING = s.playing || null; render(); }
    showMeeting(s.meeting || null, s.meetings !== false);
    if (s.about) $('about').textContent = s.about;
    if (s.hotkey) { HK = s.hotkey; showHotkey(); }
    if (s.update) showUpdate(s.update);
  }
  if (p.icons) { Object.assign(APP_ICONS, p.icons); if (IS_WINDOW) render(); }
  if (p.history) { HISTORY = p.history; IDX = BabelHistory.index(HISTORY); GOT_HISTORY = true; render(); }
  if (p.view) showView(p.view);
};

function dayLabel(d){
  const t = new Date(); t.setHours(0,0,0,0);
  const x = new Date(d); x.setHours(0,0,0,0);
  const diff = Math.round((t - x) / 864e5);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return x.toLocaleDateString(undefined, x.getFullYear() === t.getFullYear() ? {weekday:'long', day:'numeric', month:'long'} : {weekday:'long', day:'numeric', month:'long', year:'numeric'});
}

const LANGS = [['auto','Detect language'],['en','English'],['de','German'],['fr','French'],['es','Spanish'],['it','Italian'],['pt','Portuguese'],['nl','Dutch'],['pl','Polish'],['el','Greek'],['ar','Arabic'],['zh','Chinese'],['ja','Japanese'],['ko','Korean'],['vi','Vietnamese']];
let PLAYING = null, OPEN = new Set(), EDITING = null, OFFERS = {};
function button(label, fn, cls){
  const b = document.createElement('button'); b.className = 'btn' + (cls ? ' ' + cls : ''); b.textContent = label;
  b.addEventListener('click', ev => { ev.stopPropagation(); fn(b); }); return b;
}
function render(){
  if (IS_WINDOW) { renderWindow(); return; }
  const q = $('q').value, res = BabelHistory.search(IDX, q), rows = res.rows;
  const list = $('list'), hint = $('hint'); list.innerHTML = ''; hint.innerHTML = '';
  if (!rows.length) {
    list.innerHTML = HISTORY.length ? '<div class="empty">No matches.</div>'
      : '<div class="empty"><b>No dictations yet</b>Hold <span class="hkname"></span>, talk, and let go.<br>Everything you say shows up here.</div>';
    document.querySelectorAll('.hkname').forEach(e => e.textContent = HK.short);
    return;
  }
  if (!res.empty) {
    const days = res.hits.size, fz = Object.entries(res.fuzzy);
    hint.innerHTML = '<b>' + rows.length + '</b> ' + (rows.length === 1 ? 'dictation' : 'dictations') + ' on <b>' + days + '</b> ' + (days === 1 ? 'day' : 'days') +
      (fz.length ? ' · no exact match for ' + fz.map(([w, a]) => '“' + BabelHistory.esc(w) + '”, showing ' + a.slice(0, 3).map(BabelHistory.esc).join(', ')).join('; ') : '');
  }
  let lastDay = null;
  for (const e of rows.slice(0, LIMIT)) {
    const d = new Date(e.ts), label = dayLabel(d);
    if (label !== lastDay) { const h = document.createElement('div'); h.className = 'day'; h.textContent = label; list.appendChild(h); lastDay = label; }
    list.appendChild(rowFor(e, d, res));
  }
  if (rows.length > LIMIT) list.appendChild(button('Show more (' + (rows.length - LIMIT) + ')', () => { LIMIT += 200; render(); }, 'more'));
}
function rowFor(e, d, res){
  if (e.kind === 'meeting') return meetingRow(e, d, res);
  const row = document.createElement('div'); row.className = 'row' + (OPEN.has(e.id) ? ' open' : '') + (e.failed ? ' failed' : '');
  const t = document.createElement('div'); t.className = 't';
  if (EDITING === e.id) { t.contentEditable = 'true'; t.textContent = e.text; }
  else if (e.failed) t.textContent = e.recovered ? 'Not transcribed yet: Babel stopped before it could. The recording is kept.' : 'Not transcribed: something went wrong. The recording is kept.';
  else t.innerHTML = BabelHistory.highlight(e.text, res);
  const m = document.createElement('div'); m.className = 'm';
  m.textContent = d.toLocaleTimeString(undefined, {hour:'2-digit', minute:'2-digit'}) + (e.app ? ' · ' + e.app : '') + (e.edited ? ' · edited' : '');
  if (e.delivered === 'popup') { const nt = document.createElement('span'); nt.className = 'nt'; nt.textContent = ' · not typed'; m.appendChild(nt); }
  const b = document.createElement('button'); b.className = 'copy'; b.textContent = 'Copy';
  b.onclick = ev => {
    ev.stopPropagation(); post('copy', {text: e.text});
    b.textContent = 'Copied'; b.classList.add('done');
    setTimeout(() => { b.textContent = 'Copy'; b.classList.remove('done'); }, 1200);
  };
  row.onclick = () => {
    if (EDITING === e.id) return;
    const s = window.getSelection && window.getSelection();
    if (s && s.type === 'Range') return;   // selecting text, not opening the row
    OPEN.has(e.id) ? OPEN.delete(e.id) : OPEN.add(e.id); row.classList.toggle('open');
  };
  if (IS_WINDOW) {
    m.textContent = '';
    if (e.app) { m.appendChild(appIcon(e.app)); const an = document.createElement('span'); an.className = 'an'; an.textContent = e.app; m.appendChild(an); }
    const rest = document.createElement('span');
    rest.textContent = (e.app ? '· ' : '') + d.toLocaleTimeString(undefined, {hour:'2-digit', minute:'2-digit'}) +
      (e.failed ? '' : ' · ' + plural(e._w || 0, 'word', 'words')) + (e.edited ? ' · edited' : '');
    m.appendChild(rest);
    if (e.delivered === 'popup') { const nt = document.createElement('span'); nt.className = 'nt'; nt.textContent = '· not typed'; m.appendChild(nt); }
    row.append(m, t);
    if (!e.failed) {
      const cp = document.createElement('button'); cp.className = 'cp'; cp.title = 'Copy'; cp.innerHTML = SVG.copy;
      cp.addEventListener('click', ev => {
        ev.stopPropagation(); post('copy', {text: e.text});
        cp.innerHTML = SVG.check; cp.classList.add('done');
        setTimeout(() => { cp.innerHTML = SVG.copy; cp.classList.remove('done'); }, 1200);
      });
      row.appendChild(cp);
    }
  } else {
    row.append(t, m);
    if (!e.failed) row.appendChild(b);
  }
  // actions, shown when the row is open
  const acts = document.createElement('div'); acts.className = 'acts';
  if (EDITING === e.id) {
    acts.append(button('Save', () => {
      const text = t.innerText.replace(/\s+$/, '');
      EDITING = null;
      if (text && text !== e.text) { const o = BabelHistory.learnOffer(e.text, text); if (o) OFFERS[e.id] = o; post('edit', {id: e.id, text}); }
      render();
    }, 'primary'), button('Cancel', () => { EDITING = null; render(); }));
    setTimeout(() => { t.focus(); const r = document.createRange(); r.selectNodeContents(t); r.collapse(false); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); }, 0);
  } else {
    if (e.failed && e.audio) acts.appendChild(button('Transcribe', () => post('redo', {id: e.id}), 'primary'));
    if (!e.failed) acts.appendChild(button('Edit', () => { EDITING = e.id; OPEN.add(e.id); render(); }));
    if (e.audio) {
      acts.appendChild(PLAYING === e.id ? button('■ Stop', () => post('stopPlay')) : button('▶ Play', () => post('play', {id: e.id})));
      if (!e.failed) {
        acts.appendChild(button('Transcribe again', () => post('redo', {id: e.id})));
        const sel = document.createElement('select');
        const first = document.createElement('option'); first.textContent = 'In another language…'; first.value = ''; sel.appendChild(first);
        for (const [v, txt] of LANGS) { const o = document.createElement('option'); o.value = v; o.textContent = txt; sel.appendChild(o); }
        sel.addEventListener('click', ev => ev.stopPropagation());
        sel.addEventListener('change', () => { if (sel.value) post('redo', {id: e.id, language: sel.value}); sel.value = ''; });
        acts.appendChild(sel);
      }
    }
    const del = button('Delete', () => {}, 'danger');
    armButton(del, 'Delete', 'Click again to delete', () => { OPEN.delete(e.id); post('delete', {id: e.id}); });
    acts.appendChild(del);
  }
  row.appendChild(acts);
  // a second transcript (Transcribe again) to compare
  if (e.alt !== undefined && EDITING !== e.id) {
    const n = document.createElement('div'); n.className = 'note';
    const q = document.createElement('span'); q.className = 'q';
    q.textContent = (e.alt ? 'Transcribed again' + (e.alt_lang && e.alt_lang !== 'auto' ? ' (' + e.alt_lang + ')' : '') + ': “' + e.alt + '”' : 'Transcribed again: nothing heard.');
    n.append(q);
    if (e.alt) n.append(button('Use this', () => post('keepAlt', {id: e.id}), 'primary'));
    n.append(button(e.alt ? 'Keep the old one' : 'OK', () => post('dropAlt', {id: e.id})));
    n.addEventListener('click', ev => ev.stopPropagation());
    row.appendChild(n);
  }
  // after a correction: offer to remember the word
  const o = OFFERS[e.id];
  if (o) {
    const n = document.createElement('div'); n.className = 'note';
    const q = document.createElement('span'); q.className = 'q';
    q.textContent = 'Always write “' + o.to + '” instead of “' + o.from + '”?';
    n.append(q, button('Add to Dictionary', () => { delete OFFERS[e.id]; post('addWord', {heard: o.from, write: o.to, learned: true}); render(); }, 'primary'),
             button('No', () => { delete OFFERS[e.id]; render(); }));
    n.addEventListener('click', ev => ev.stopPropagation());
    row.appendChild(n);
  }
  return row;
}


// ---- the window: a calendar and stats on the left, one day (or your search) on the right
const SVG = {
  doc: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="3" y="1.7" width="10" height="12.6" rx="2"/><path d="M5.6 5.5h4.8M5.6 8h4.8M5.6 10.5h3" stroke-linecap="round"/></svg>',
  mic: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><rect x="5.5" y="1.5" width="5" height="8.5" rx="2.5"/><path d="M3 7.5a5 5 0 0 0 10 0M8 12.5v2"/></svg>',
  wave: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><path d="M2 6.5v3M5 4v8M8 2v12M11 4v8M14 6.5v3"/></svg>',
  bolt: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="M9 1.5L3.5 9H8l-1 5.5L12.5 7H8z"/></svg>',
  flame: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="M8 14.5c-2.8 0-4.5-1.9-4.5-4.3 0-2.6 2.2-3.9 2.6-6.7 1.6 1 2.3 2.4 2.4 3.6.6-.4 1-1.1 1.1-2 1.7 1.4 2.9 3.2 2.9 5.1 0 2.4-1.7 4.3-4.5 4.3z"/></svg>',
  gauge: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><path d="M2.3 12a6.2 6.2 0 1 1 11.4 0"/><path d="M8 9.8l3-3.2"/><circle cx="8" cy="9.8" r=".9" fill="currentColor"/></svg>',
  copy: '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><rect x="5" y="4.5" width="8.5" height="10" rx="1.8"/><path d="M3.5 11.5h-.2a1.8 1.8 0 0 1-1.8-1.8V3.3a1.8 1.8 0 0 1 1.8-1.8h5.4a1.8 1.8 0 0 1 1.8 1.8v.2"/></svg>',
  check: '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5l3.2 3L13 4.5"/></svg>',
  left: '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M13.5 8h-11M7 3L2 8l5 5"/></svg>',
  right: '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 8h11M9 3l5 5-5 5"/></svg>',
};
// SEL: the day on the right. SEL_AUTO: Babel picked it (today, or your last day), so it follows new dictations.
// SCOPED: while searching or filtering, show only SEL's matches instead of every day's.
let SEL = null, SEL_AUTO = true, CAL = null, MODE = 'month', FILTER = {app: null, notTyped: false}, SCOPED = false;
let GOT_HISTORY = false, CONFIRM = null, NAV = {prev: null, next: null}, SHOWN = [];
const APP_ICONS = {}, ICONS_ASKED = new Set();
const todayKey = () => BabelHistory.keyOf(new Date());
const parseDay = k => { const [y, m, d] = k.split('-').map(Number); return new Date(y, m - 1, d); };
const monthKey = (y, m) => y + '-' + String(m + 1).padStart(2, '0');
const plural = (n, one, many) => Number(n).toLocaleString() + ' ' + (n === 1 ? one : many);
const WEEKDAYS = Array.from({length: 7}, (_, i) => new Date(2024, 0, 1 + i).toLocaleDateString(undefined, {weekday: 'short'}).slice(0, 2));
function fmtMin(m){
  if (!(m > 0)) return '0 min';
  if (m < 1) return '<1 min';
  const total = Math.round(m), h = Math.floor(total / 60), r = total % 60;
  return h ? h + ' h' + (r ? ' ' + r + ' min' : '') : r + ' min';
}
function isSearching(){
  const p = BabelHistory.parse($('q').value);
  return !!(p.words.length || p.phrases.length || p.not.length || p.app || FILTER.app || FILTER.notTyped);
}
function el(tag, cls, text){ const x = document.createElement(tag); if (cls) x.className = cls; if (text !== undefined) x.textContent = text; return x; }
function appIcon(name){
  const src = APP_ICONS[name];
  if (src) { const i = el('img', 'ai'); i.src = src; i.alt = ''; return i; }
  const s = el('span', 'ai');
  let h = 0; for (const c of String(name)) h = (h * 31 + c.charCodeAt(0)) % 360;
  s.style.background = 'hsl(' + h + ',50%,46%)';
  s.textContent = (String(name).replace(/^File: /, '').trim()[0] || '?').toUpperCase();
  return s;
}
// Babel looks the icons up once per app (by the bundle id it saved, else by name)
function askIcons(){
  const want = [];
  for (let i = HISTORY.length - 1; i >= 0 && want.length < 60; i--) {
    const e = HISTORY[i], a = e.app;
    if (!a || a.startsWith('File: ') || ICONS_ASKED.has(a)) continue;
    ICONS_ASKED.add(a); want.push({app: a, bundle: e.bundle || ''});
  }
  if (want.length) post('appIcons', {apps: want});
}
function selectDay(k, scoped){
  SEL = k; SEL_AUTO = false;
  const d = parseDay(k); CAL = {y: d.getFullYear(), m: d.getMonth()};
  SCOPED = scoped !== undefined ? scoped : isSearching();
  CONFIRM = null; EDITING = null; LIMIT = 200;
  if (document.body.dataset.view === 'settings') showView('history');
  render(); $('list').scrollTop = 0;
}
function renderWindow(){
  if (SEL_AUTO && GOT_HISTORY) {
    const t = todayKey();
    SEL = IDX.byDay.has(t) || !IDX.days.length ? t : IDX.days[IDX.days.length - 1];
    if (!CAL || MODE === 'month') { const d = parseDay(SEL); CAL = {y: d.getFullYear(), m: d.getMonth()}; }
  }
  if (!SEL) SEL = todayKey();
  if (!CAL) { const d = parseDay(SEL); CAL = {y: d.getFullYear(), m: d.getMonth()}; }
  const res = BabelHistory.search(IDX, $('q').value, {app: FILTER.app, notTyped: FILTER.notTyped});
  const searching = isSearching(), allDays = searching && !SCOPED;
  const rows = allDays ? res.rows : res.rows.filter(e => e._day === SEL);
  SHOWN = rows;
  renderChips(); renderSide(res, searching); renderDayHead(rows, res, searching, allDays);
  const list = $('list'), hint = $('hint'); list.innerHTML = ''; hint.innerHTML = '';
  const fz = Object.entries(res.fuzzy);
  if (fz.length) hint.innerHTML = 'No exact match for ' + fz.map(([w, a]) => '“' + BabelHistory.esc(w) + '”, showing <b>' + a.slice(0, 3).map(BabelHistory.esc).join(', ') + '</b>').join('; ');
  if (CONFIRM === SEL && !allDays && rows.length) {
    const c = el('div', 'confirm');
    c.append(el('span', '', 'Delete all ' + plural(rows.length, 'dictation', 'dictations') + ' from ' + parseDay(SEL).toLocaleDateString(undefined, {weekday: 'long', day: 'numeric', month: 'long'}) + ', with their recordings?'),
      button('Delete', () => { post('deleteDay', {day: CONFIRM}); CONFIRM = null; render(); }, 'armed'),
      button('Cancel', () => { CONFIRM = null; render(); }));
    list.appendChild(c);
  }
  if (!rows.length) {
    const today = todayKey();
    list.innerHTML = !HISTORY.length ? '<div class="empty"><b>No dictations yet</b>Hold <span class="hkname"></span>, talk, and let go.<br>Everything you say shows up here, day by day.</div>'
      : searching ? '<div class="empty"><b>No matches' + (allDays ? '' : ' on this day') + '</b>' + (allDays ? 'Try fewer words, or clear the filter.' : 'Days with matches are marked in the calendar.') + '</div>'
      : '<div class="empty"><b>' + (SEL > today ? 'This day hasn’t happened yet' : 'No dictations on this day') + '</b>Days you dictated are green in the calendar.</div>';
    document.querySelectorAll('.hkname').forEach(x => x.textContent = HK.short);
    askIcons();
    return;
  }
  let lastDay = null;
  for (const e of rows.slice(0, LIMIT)) {
    if (allDays && e._day !== lastDay) {
      const h = el('div', 'day', dayLabel(new Date(e.ts)) + ' · ' + plural(res.hits.get(e._day) || 0, 'match', 'matches'));
      const day = e._day; h.title = 'Show only this day'; h.addEventListener('click', () => selectDay(day, true));
      list.appendChild(h); lastDay = e._day;
    }
    list.appendChild(rowFor(e, new Date(e.ts), res));
  }
  if (rows.length > LIMIT) list.appendChild(button('Show more (' + (rows.length - LIMIT) + ')', () => { LIMIT += 200; render(); }, 'more'));
  askIcons();
}
function renderChips(){
  const box = $('chips'); box.innerHTML = '';
  const pill = (label, on, fn, icon) => { const b = el('button', 'pill' + (on ? ' on' : '')); if (icon) b.appendChild(icon); b.append(label); b.addEventListener('click', fn); return b; };
  box.append(pill('All', !FILTER.app && !FILTER.notTyped, () => { FILTER = {app: null, notTyped: false}; SCOPED = false; render(); }), el('span', 'vsep'),
    pill('Not typed', FILTER.notTyped, () => { FILTER.notTyped = !FILTER.notTyped; SCOPED = false; render(); }));
  if (!IDX._apps) {
    const n = new Map();
    for (const e of HISTORY) if (e.app && !e.app.startsWith('File: ')) n.set(e.app, (n.get(e.app) || 0) + 1);
    IDX._apps = [...n.entries()].sort((a, b) => b[1] - a[1]).slice(0, 10).map(x => x[0]);
  }
  const apps = IDX._apps.slice();
  if (FILTER.app && !apps.includes(FILTER.app)) apps.push(FILTER.app);
  for (const a of apps) box.appendChild(pill(a, FILTER.app === a, () => { FILTER.app = FILTER.app === a ? null : a; SCOPED = false; render(); }, appIcon(a)));
}
function dayTip(k, res, searching){
  if (searching) { const n = res.hits.get(k); return n ? plural(n, 'match', 'matches') : 'No matches'; }
  const es = IDX.byDay.get(k);
  return es ? plural(es.length, 'dictation', 'dictations') + ' · ' + plural(es.reduce((s, e) => s + e._w, 0), 'word', 'words') : 'No dictations';
}
function renderSide(res, searching){
  const today = todayKey(), cal = $('cal'); cal.innerHTML = '';
  cal.className = (MODE === 'year' ? 'yr' : 'cal') + (searching ? ' searching' : '');
  for (const b of $('seg').querySelectorAll('button')) b.classList.toggle('on', b.dataset.m === MODE);
  const cls = k => {
    let c = '';
    if (searching) { const n = res.hits.get(k); if (n) c += ' hit' + (n >= 3 ? ' many' : ''); }
    else { const h = BabelHistory.heat(IDX, k); if (h > 0) c += ' l' + Math.min(4, Math.ceil(h * 4)); }
    if (k > today) c += ' fut';
    if (k === SEL) c += ' sel';
    return c;
  };
  if (MODE === 'month') {
    $('calTitle').textContent = new Date(CAL.y, CAL.m, 1).toLocaleDateString(undefined, {month: 'long', year: 'numeric'});
    for (const w of WEEKDAYS) cal.appendChild(el('div', 'wd', w));
    for (const week of BabelHistory.monthGrid(CAL.y, CAL.m)) for (const k of week) {
      if (!k) { cal.appendChild(el('span')); continue; }
      const b = el('button', 'd' + cls(k) + (k === today ? ' today' : ''), String(Number(k.slice(8))));
      b.title = dayTip(k, res, searching);
      const n = searching && res.hits.get(k);
      if (n > 1) b.appendChild(el('span', 'cnt', n > 99 ? '99+' : String(n)));
      b.addEventListener('click', () => selectDay(k));
      cal.appendChild(b);
    }
  } else {
    $('calTitle').textContent = String(CAL.y);
    for (let m = 0; m < 12; m++) {
      const mm = el('div', 'mm' + (SEL.slice(0, 7) === monthKey(CAL.y, m) ? ' cur' : ''));
      const t = el('b', '', new Date(CAL.y, m, 1).toLocaleDateString(undefined, {month: 'short'}));
      t.title = 'Show this month'; t.addEventListener('click', () => { MODE = 'month'; CAL = {y: CAL.y, m}; render(); });
      const g = el('div', 'mg');
      for (const week of BabelHistory.monthGrid(CAL.y, m)) for (const k of week) {
        if (!k) { g.appendChild(el('span', 'e')); continue; }
        const c = el('span', cls(k).trim()); c.title = parseDay(k).toLocaleDateString(undefined, {day: 'numeric', month: 'short'}) + ': ' + dayTip(k, res, searching);
        c.addEventListener('click', () => selectDay(k));
        g.appendChild(c);
      }
      mm.append(t, g); cal.appendChild(mm);
    }
  }
  $('legend').innerHTML = searching ? '<i class="h"></i> days with matches' : 'less <i class="l1"></i><i class="l2"></i><i class="l3"></i><i class="l4"></i> more words';
  // stats for the month or year on screen
  const from = MODE === 'year' ? CAL.y + '-01-01' : monthKey(CAL.y, CAL.m) + '-01';
  const to = MODE === 'year' ? CAL.y + '-12-31' : monthKey(CAL.y, CAL.m) + '-31';
  const st = BabelHistory.stats(IDX, from, to);
  $('statTitle').textContent = 'In ' + (MODE === 'year' ? CAL.y : new Date(CAL.y, CAL.m, 1).toLocaleDateString(undefined, {month: 'long'}));
  const tiles = $('tiles'); tiles.innerHTML = '';
  for (const [v, label, icon, tip] of [
    [st.words.toLocaleString(), st.words === 1 ? 'word' : 'words', 'doc'],
    [st.count.toLocaleString(), st.count === 1 ? 'dictation' : 'dictations', 'mic'],
    [fmtMin(st.minutes), 'spoken', 'wave'],
    [fmtMin(st.saved), 'saved vs. typing', 'bolt', 'Compared with typing 40 words a minute'],
    [plural(st.streak, 'day', 'days'), 'longest streak', 'flame', 'Days in a row with a dictation'],
    [st.wpm ? st.wpm + ' wpm' : '–', 'speaking speed', 'gauge', 'Words per minute while you talk'],
  ]) {
    const t = el('div', 'tile'); if (tip) t.title = tip;
    const ic = el('i', 'ic'); ic.innerHTML = SVG[icon];
    t.append(el('b', '', v), el('span', '', label), ic); tiles.appendChild(t);
  }
  const box = $('topApps'); box.innerHTML = '';
  const top = st.apps.slice(0, 5), max = top.length ? top[0].words || 1 : 1;
  $('appsTitle').hidden = !top.length;
  for (const a of top) {
    const r = el('div', 'ta'), bar = el('div'), fill = el('i');
    fill.style.width = Math.max(2, Math.round(a.words / max * 100)) + '%'; bar.appendChild(fill);
    r.append(el('span', '', a.app), bar, el('em', '', Math.round(a.words / (st.words || 1) * 100) + '%'));
    r.title = plural(a.words, 'word', 'words'); box.appendChild(r);
  }
}
function renderDayHead(rows, res, searching, allDays){
  const h = $('dayhead'); h.innerHTML = '';
  const copyBtn = label => {
    const b = el('button', 'btn'); b.innerHTML = SVG.copy; b.append(label); b.disabled = !rows.length;
    b.addEventListener('click', () => {
      post('copy', {text: BabelHistory.dayText(rows.filter(e => !e.failed).slice().reverse())});
      b.innerHTML = SVG.check; b.append('Copied'); setTimeout(() => { b.innerHTML = SVG.copy; b.append(label); }, 1200);
    });
    return b;
  };
  if (allDays) {
    NAV = {prev: null, next: null};
    h.append(el('b', '', 'All days'), el('span', 'cnt', plural(rows.length, 'dictation', 'dictations') + ' on ' + plural(res.hits.size, 'day', 'days')), el('span', 'sp'), copyBtn('Copy all'));
    return;
  }
  const days = searching ? [...res.hits.keys()].sort() : IDX.days;
  NAV = {prev: null, next: null};
  for (const d of days) { if (d < SEL) NAV.prev = d; else if (d > SEL) { NAV.next = d; break; } }
  const nav = (dir) => { const b = el('button', 'sq'); b.innerHTML = dir < 0 ? SVG.left : SVG.right; const to = dir < 0 ? NAV.prev : NAV.next;
    b.disabled = !to; b.title = to ? (dir < 0 ? 'Earlier: ' : 'Later: ') + parseDay(to).toLocaleDateString(undefined, {day: 'numeric', month: 'long'}) + ' (' + (dir < 0 ? '←' : '→') + ')' : '';
    b.addEventListener('click', () => { if (to) selectDay(to, SCOPED); }); return b; };
  const today = todayKey();
  const tb = button('Today', () => selectDay(today, SCOPED)); tb.disabled = SEL === today; tb.title = 'T';
  const words = rows.reduce((s, e) => s + (e._w || 0), 0);
  h.append(nav(-1), nav(1), el('b', '', parseDay(SEL).toLocaleDateString(undefined, {weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'})), tb,
    el('span', 'cnt', searching ? plural(rows.length, 'match', 'matches') : plural(rows.length, 'dictation', 'dictations') + ' · ' + plural(words, 'word', 'words')));
  if (searching) h.appendChild(button('All days', () => { SCOPED = false; render(); }));
  h.append(el('span', 'sp'), copyBtn('Copy day'));
  const more = el('select', 'more'); more.title = 'Export or delete';
  const month = parseDay(SEL).toLocaleDateString(undefined, {month: 'long', year: 'numeric'});
  for (const [v, txt] of [['', '•••'], ['day', 'Export this day'], ['month', 'Export ' + month], ['all', 'Export all dictations'], ['del', 'Delete this day…']]) {
    if (v === 'del' && (searching || !rows.length)) continue;
    const o = el('option', '', txt); o.value = v; if (!v) { o.disabled = true; o.hidden = true; } more.appendChild(o);
  }
  more.value = '';
  more.addEventListener('change', () => {
    const v = more.value; more.value = '';
    if (v === 'day') post('export', {scope: 'day:' + SEL, format: 'md'});
    else if (v === 'month') post('export', {scope: 'month:' + SEL.slice(0, 7), format: 'md'});
    else if (v === 'all') post('export', {scope: 'all', format: 'md'});
    else if (v === 'del') { CONFIRM = SEL; render(); }
  });
  h.appendChild(more);
}


// ---- meetings: the live bar, and saved meetings in the history
let MEETING = null, MEETING_AT = 0, RENAMING = null;
const fmtClock = s => (s >= 3600 ? Math.floor(s / 3600) + ':' + String(Math.floor(s / 60) % 60).padStart(2, '0') : Math.floor(s / 60)) + ':' + String(s % 60).padStart(2, '0');
function turnEl(t, names, res){
  const r = document.createElement('div'); r.className = 'turn';
  const w = document.createElement('span'); w.className = 'who k-' + t.s; w.textContent = names[t.s] || t.s;
  const x = document.createElement('span'); x.className = 'w'; x.innerHTML = BabelHistory.highlight(t.x, res);
  r.append(w, x); return r;
}
function showMeeting(m, supported){
  MEETING = m; MEETING_AT = Date.now();
  const bar = $('meetBar'), live = $('meetLive');
  bar.classList.toggle('show', !!m); live.classList.toggle('show', !!(m && m.turns && m.turns.length));
  const mb = $('meetBtn'); mb.hidden = !!m || !supported;
  const ms = $('meetStart'); if (ms) { ms.disabled = !!m || !supported; }
  const mn = $('meetNote'); if (mn && !supported) mn.textContent = 'Needs macOS 14.2 or later.';
  if (!m) return;
  $('meetStop').disabled = !!m.stopping;
  $('meetStop').textContent = m.stopping ? 'Finishing…' : 'Stop';
  tickMeeting();
  live.innerHTML = '';
  for (const t of (m.turns || []).slice(-6)) live.appendChild(turnEl(t, m.speakers || {}, null));
  live.scrollTop = 1e6;
}
function tickMeeting(){
  if (!MEETING) return;
  const secs = (MEETING.seconds || 0) + (MEETING.stopping ? 0 : Math.floor((Date.now() - MEETING_AT) / 1000));
  $('meetText').textContent = (MEETING.stopping ? 'Finishing the ' : 'Transcribing the ') + MEETING.title + ' · ' + fmtClock(secs);
}
setInterval(tickMeeting, 1000);
function meetingRow(e, d, res){
  const row = document.createElement('div'); row.className = 'row meeting' + (OPEN.has(e.id) ? ' open' : '');
  const names = Object.assign({you: 'You', others: 'Others'}, e.speakers || {});
  const m = document.createElement('div'); m.className = 'm';
  const end = new Date(d.getTime() + (Number(e.seconds) || 0) * 1000);
  const hm = x => x.toLocaleTimeString(undefined, {hour:'2-digit', minute:'2-digit'});
  const mins = Math.max(1, Math.round((Number(e.seconds) || 0) / 60));
  const head = (e.title || 'Meeting') + ' · ' + hm(d) + '–' + hm(end) + ' · ' + mins + ' min';
  if (IS_WINDOW && e.app) { m.appendChild(appIcon(e.app)); }
  const hs = document.createElement('span'); hs.className = IS_WINDOW ? 'an' : ''; hs.textContent = head; m.appendChild(hs);
  if (e.recovered) { const r = document.createElement('span'); r.textContent = ' · cut short'; m.appendChild(r); }
  const body = document.createElement('div'); body.className = 't';
  // who was there: click a name to rename them
  const keys = []; for (const t of e.turns || []) if (!keys.includes(t.s)) keys.push(t.s);
  const spk = document.createElement('div'); spk.className = 'spk';
  for (const k of keys) {
    if (RENAMING && RENAMING.id === e.id && RENAMING.key === k) {
      const inp = document.createElement('input'); inp.value = names[k] || k; inp.maxLength = 40;
      const done = save => { RENAMING = null; if (save && inp.value.trim() && inp.value.trim() !== names[k]) post('renameSpeaker', {id: e.id, key: k, name: inp.value.trim()}); render(); };
      inp.addEventListener('keydown', ev => { ev.stopPropagation(); if (ev.key === 'Enter') done(true); if (ev.key === 'Escape') done(false); });
      inp.addEventListener('click', ev => ev.stopPropagation());
      inp.addEventListener('blur', () => done(true));
      spk.appendChild(inp); setTimeout(() => { inp.focus(); inp.select && inp.select(); }, 0);
    } else {
      const b = document.createElement('button'); b.textContent = (names[k] || k) + ' ✎'; b.title = 'Rename';
      b.className = 'k-' + k;
      b.addEventListener('click', ev => { ev.stopPropagation(); RENAMING = {id: e.id, key: k}; render(); });
      spk.appendChild(b);
    }
  }
  body.appendChild(spk);
  if (e.speakers_state === 'pending') { const st = document.createElement('div'); st.className = 'mstate'; st.textContent = 'Sorting out the speakers…'; body.appendChild(st); }
  if (e.speakers_state === 'failed') { const st = document.createElement('div'); st.className = 'mstate err'; st.textContent = 'Couldn’t tell the other speakers apart, so they’re “Others”.'; st.title = e.speakers_error || ''; body.appendChild(st); }
  const turns = document.createElement('div'); turns.className = 'turns' + ((e.turns || []).length > 5 ? ' long' : '');
  for (const t of e.turns || []) turns.appendChild(turnEl(t, names, res));
  body.appendChild(turns);
  row.onclick = () => { if (RENAMING) return; const sel = window.getSelection && window.getSelection(); if (sel && sel.type === 'Range') return;
    OPEN.has(e.id) ? OPEN.delete(e.id) : OPEN.add(e.id); row.classList.toggle('open'); };
  if (IS_WINDOW) row.append(m, body); else row.append(body, m);
  const copy = () => post('copy', {text: (e.title || 'Meeting') + ', ' + d.toLocaleString() + '\n\n' + e.text});
  if (IS_WINDOW) {
    const cp = document.createElement('button'); cp.className = 'cp'; cp.title = 'Copy the transcript'; cp.innerHTML = SVG.copy;
    cp.addEventListener('click', ev => { ev.stopPropagation(); copy(); cp.innerHTML = SVG.check; cp.classList.add('done'); setTimeout(() => { cp.innerHTML = SVG.copy; cp.classList.remove('done'); }, 1200); });
    row.appendChild(cp);
  }
  const acts = document.createElement('div'); acts.className = 'acts';
  acts.appendChild(button('Copy', copy));
  if (e.audio) acts.appendChild(PLAYING === e.id ? button('■ Stop', () => post('stopPlay')) : button('▶ Play', () => post('play', {id: e.id})));
  const del = button('Delete', () => {}, 'danger');
  armButton(del, 'Delete', 'Click again to delete', () => { OPEN.delete(e.id); post('delete', {id: e.id}); });
  acts.appendChild(del);
  row.appendChild(acts);
  return row;
}
$('meetStop').addEventListener('click', () => post('meetingStop'));
$('meetBtn').addEventListener('click', () => post('meetingStart'));

armButton($('clearBtn'), 'Clear history', 'Click again to clear', () => post('clear'));

buildSettings();
let searchTimer = null;
$('q').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { LIMIT = 200; SCOPED = false; render(); $('list').scrollTop = 0; }, 80); });
$('login').addEventListener('change', ev => post('login', {on: ev.target.checked}));
$('upAuto').addEventListener('change', ev => { CFG.check_updates = ev.target.checked; post('set', {key: 'check_updates', value: ev.target.checked}); });
$('settingsBtn').addEventListener('click', () => showView('settings'));
$('settingsBtn2').addEventListener('click', () => showView(document.body.dataset.view === 'settings' ? 'history' : 'settings'));
$('exportAll').addEventListener('click', () => post('export', {scope: 'all', format: 'md'}));
for (const b of $('seg').querySelectorAll('button')) b.addEventListener('click', () => { MODE = b.dataset.m; render(); });
$('calPrev').addEventListener('click', () => { CAL = MODE === 'year' ? {y: CAL.y - 1, m: CAL.m} : {y: CAL.m ? CAL.y : CAL.y - 1, m: (CAL.m + 11) % 12}; SEL_AUTO = false; render(); });
$('calNext').addEventListener('click', () => { CAL = MODE === 'year' ? {y: CAL.y + 1, m: CAL.m} : {y: CAL.m === 11 ? CAL.y + 1 : CAL.y, m: (CAL.m + 1) % 12}; SEL_AUTO = false; render(); });
$('calTitle').addEventListener('click', () => { if (MODE === 'month') { MODE = 'year'; render(); } });
if (IS_WINDOW) $('q').placeholder = 'Search all dictations';
$('backBtn').addEventListener('click', () => showView('history'));
document.querySelectorAll('[data-a]').forEach(b => b.addEventListener('click', () => post(b.dataset.a)));
document.addEventListener('keydown', ev => {
  if (ev.key === 'Escape') {
    if (HK.recording) { post('cancelRecord'); return; }
    if (EDITING) { EDITING = null; render(); return; }
    if (IS_WINDOW && CONFIRM) { CONFIRM = null; render(); return; }
    if ($('q').value) { $('q').value = ''; SCOPED = false; render(); return; }
    if (IS_WINDOW && (FILTER.app || FILTER.notTyped)) { FILTER = {app: null, notTyped: false}; SCOPED = false; render(); return; }
    if (document.body.dataset.view === 'settings') showView('history'); else post('close');
  }
  if (ev.key === 'f' && ev.metaKey) { ev.preventDefault(); showView('history'); $('q').focus(); }
  // the window: ← → for the day before and after, T for today
  const tag = ev.target && ev.target.tagName, typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (ev.target && ev.target.isContentEditable);
  if (IS_WINDOW && !typing && !EDITING && document.body.dataset.view !== 'settings' && !ev.metaKey && !ev.ctrlKey && !ev.altKey) {
    if (ev.key === 'ArrowLeft' && NAV.prev) { ev.preventDefault(); selectDay(NAV.prev, SCOPED); }
    else if (ev.key === 'ArrowRight' && NAV.next) { ev.preventDefault(); selectDay(NAV.next, SCOPED); }
    else if (ev.key === 't' || ev.key === 'T') { ev.preventDefault(); selectDay(todayKey(), SCOPED); }
  }
});
render();
post('ready');
</script></body></html>"""


# --------------------------------------------------------------------------- the app
def run_app():
    import objc
    import AppKit
    import WebKit
    from Foundation import (NSObject, NSTimer, NSRunLoop, NSRunLoopCommonModes, NSMakeRect,
                            NSMakeSize, NSPointInRect, NSProcessInfo)
    from AppKit import (NSApplication, NSStatusBar, NSVariableStatusItemLength, NSImage, NSColor,
                        NSPopover, NSViewController, NSScreen, NSPanel, NSTextField, NSButton,
                        NSFont, NSView, NSVisualEffectView, NSProgressIndicator, NSImageView,
                        NSEvent, NSWorkspace, NSWindow, NSAnimationContext)
    from PyObjCTools import AppHelper

    try:
        NSProcessInfo.processInfo().setProcessName_(APP_NAME)
    except Exception:
        pass

    try:
        GlassView = objc.lookUpClass("NSGlassEffectView")   # Liquid Glass, macOS 26+
    except objc.error:
        GlassView = None

    BORDERLESS, NONACTIVATING = 0, 1 << 7
    STATUS_LEVEL = 25
    JOIN_ALL_SPACES, STATIONARY, FULLSCREEN_AUX = 1 << 0, 1 << 4, 1 << 8

    def sf_symbol(name, size=None):
        try:
            img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, APP_NAME)
        except Exception:
            img = None
        if img is not None:
            img.setTemplate_(True)
        return img

    def make_glass(w, h, radius):
        """A rounded glass surface. Returns (outer_view, content_view)."""
        content = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
        if GlassView is not None:
            glass = GlassView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
            try:
                glass.setCornerRadius_(radius)
            except Exception:
                pass
            glass.setContentView_(content)
            return glass, content
        fx = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
        fx.setMaterial_(13)        # HUD window
        fx.setBlendingMode_(0)     # behind window
        fx.setState_(1)            # always active
        fx.setWantsLayer_(True)
        fx.layer().setCornerRadius_(radius)
        fx.layer().setMasksToBounds_(True)
        fx.addSubview_(content)
        return fx, content

    def label(text, size=13, weight=0.23, secondary=False, wrap_width=None):
        if wrap_width:
            f = NSTextField.wrappingLabelWithString_(text)
            f.setPreferredMaxLayoutWidth_(wrap_width)
        else:
            f = NSTextField.labelWithString_(text)
        f.setFont_(NSFont.systemFontOfSize_weight_(size, weight))
        f.setTextColor_(NSColor.secondaryLabelColor() if secondary else NSColor.labelColor())
        return f

    # ------------------------------------------------------------------ HUD
    class HUD(NSObject):
        """Glass pill at the top of the screen: status, and transcripts with nowhere to go."""

        def init(self):
            self = objc.super(HUD, self).init()
            if self is None:
                return None
            self.panel = None
            self.hide_at = None
            self.gen = 0
            self.kind = None
            self.toast_text = None
            self.button_cb = None
            return self

        @objc.python_method
        def _panel(self):
            if self.panel is None:
                p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                    NSMakeRect(0, 0, 200, 40), BORDERLESS | NONACTIVATING, 2, False)
                p.setOpaque_(False)
                p.setBackgroundColor_(NSColor.clearColor())
                p.setHasShadow_(True)
                p.setLevel_(STATUS_LEVEL)
                p.setCollectionBehavior_(JOIN_ALL_SPACES | STATIONARY | FULLSCREEN_AUX)
                p.setFloatingPanel_(True)
                p.setBecomesKeyOnlyIfNeeded_(True)
                p.setHidesOnDeactivate_(False)
                p.setReleasedWhenClosed_(False)
                self.panel = p
            return self.panel

        @objc.python_method
        def _present(self, view, w, h, seconds, kind):
            self.gen += 1
            self.kind = kind
            p = self._panel()
            p.setContentView_(view)
            scr = (NSScreen.mainScreen() or NSScreen.screens()[0]).visibleFrame()
            x = scr.origin.x + (scr.size.width - w) / 2
            y = scr.origin.y + scr.size.height - h - 10
            p.setFrame_display_(NSMakeRect(x, y, w, h), True)
            if not p.isVisible():
                p.setAlphaValue_(0.0)
                p.orderFrontRegardless()
            # Always start a fresh fade-in: this replaces any fade-out still running,
            # which used to make a new toast vanish right after it appeared.
            NSAnimationContext.beginGrouping()
            NSAnimationContext.currentContext().setDuration_(0.18)
            p.animator().setAlphaValue_(1.0)
            NSAnimationContext.endGrouping()
            self.hide_at = (time.time() + seconds) if seconds else None

        @objc.python_method
        def status(self, text, accessory=None, seconds=None, button=None, kind="status"):
            """accessory: 'spinner' | 'dot' | an SF Symbol name | None.
            button: (title, callable) for an action button."""
            h, pad = 40, 16
            lab = label(text)
            lab.sizeToFit()
            lw = lab.frame().size.width
            ax = 20 if accessory else 0
            btn = None
            bw = 0
            if button:
                self.button_cb = button[1]
                btn = NSButton.buttonWithTitle_target_action_(button[0], self, "statusButton:")
                btn.setControlSize_(1)
                btn.sizeToFit()
                bw = btn.frame().size.width + 8
            w = pad + ax + (8 if ax else 0) + lw + (8 + bw if btn else 0) + pad
            outer, content = make_glass(w, h, h / 2)
            x = pad
            if accessory == "spinner":
                sp = NSProgressIndicator.alloc().initWithFrame_(NSMakeRect(x, (h - 16) / 2, 16, 16))
                sp.setStyle_(1)
                sp.setControlSize_(1)
                sp.setIndeterminate_(True)
                sp.startAnimation_(None)
                content.addSubview_(sp)
            elif accessory == "dot":
                dot = NSView.alloc().initWithFrame_(NSMakeRect(x + 3, (h - 10) / 2, 10, 10))
                dot.setWantsLayer_(True)
                dot.layer().setBackgroundColor_(NSColor.systemRedColor().CGColor())
                dot.layer().setCornerRadius_(5)
                try:
                    from Quartz import CABasicAnimation
                    a = CABasicAnimation.animationWithKeyPath_("opacity")
                    a.setFromValue_(1.0)
                    a.setToValue_(0.3)
                    a.setDuration_(0.75)
                    a.setAutoreverses_(True)
                    a.setRepeatCount_(1e9)
                    dot.layer().addAnimation_forKey_(a, "pulse")
                except Exception:
                    pass
                content.addSubview_(dot)
            elif accessory:
                img = sf_symbol(accessory)
                if img is not None:
                    iv = NSImageView.imageViewWithImage_(img)
                    iv.setFrame_(NSMakeRect(x, (h - 16) / 2, 16, 16))
                    tint = NSColor.systemOrangeColor() if "exclamation" in accessory else NSColor.systemGreenColor()
                    iv.setContentTintColor_(tint)
                    content.addSubview_(iv)
            if ax:
                x += ax + 8
            lh = lab.frame().size.height
            lab.setFrameOrigin_((x, (h - lh) / 2))
            content.addSubview_(lab)
            if btn:
                bh = btn.frame().size.height
                btn.setFrameOrigin_((x + lw + 8, (h - bh) / 2))
                content.addSubview_(btn)
            self._present(outer, w, h, seconds, kind)

        @objc.python_method
        def transcript(self, text, seconds):
            """Toast for a transcript that had nowhere to go: Copy (and Type here)."""
            self.toast_text = text
            w, pad = 460, 16
            copy_btn = NSButton.buttonWithTitle_target_action_("Copy", self, "copyTranscript:")
            copy_btn.setBezelColor_(NSColor.controlAccentColor())
            copy_btn.sizeToFit()
            type_btn = NSButton.buttonWithTitle_target_action_("Type here", self, "typeTranscript:")
            type_btn.sizeToFit()
            bw = max(copy_btn.frame().size.width, type_btn.frame().size.width, 84)
            text_w = w - pad * 2 - bw - 14

            head = label("No text field - copy it instead", size=11.5, weight=0.3, secondary=True)
            head.sizeToFit()
            body = label(text, size=13.5, weight=0.0, wrap_width=text_w)
            body.setMaximumNumberOfLines_(4)
            try:
                body.cell().setTruncatesLastVisibleLine_(True)
            except Exception:
                pass
            font = NSFont.systemFontOfSize_(13.5)
            line_h = font.ascender() - font.descender() + font.leading() + 1
            need = body.cell().cellSizeForBounds_(NSMakeRect(0, 0, text_w, 10000)).height
            body_h = min(need, line_h * 4 + 2)

            head_h = head.frame().size.height
            h = max(pad + head_h + 4 + body_h + pad, 2 * 30 + 8 + 2 * pad)
            outer, content = make_glass(w, h, 22)

            head.setFrameOrigin_((pad, h - pad - head_h))
            body.setFrame_(NSMakeRect(pad, h - pad - head_h - 4 - body_h, text_w, body_h))
            content.addSubview_(head)
            content.addSubview_(body)

            bx = w - pad - bw
            copy_btn.setFrame_(NSMakeRect(bx, h / 2 + 4, bw, 30))
            type_btn.setFrame_(NSMakeRect(bx, h / 2 - 34, bw, 30))
            content.addSubview_(copy_btn)
            content.addSubview_(type_btn)
            self.copy_btn = copy_btn
            self._present(outer, w, h, seconds, "toast")

        # button actions
        def copyTranscript_(self, sender):
            if self.toast_text:
                set_clipboard(self.toast_text)
            sender.setTitle_("Copied ✓")
            self.hide_at = time.time() + 1.0

        def typeTranscript_(self, sender):
            text = self.toast_text
            self.hide()
            if text:
                # The toast never takes focus, so this types into whatever you clicked last.
                threading.Thread(target=lambda: (time.sleep(0.15), insert_text(text)), daemon=True).start()

        def statusButton_(self, sender):
            if self.button_cb:
                self.button_cb()

        @objc.python_method
        def ask(self, title, sub, yes, no, seconds=30):
            """A question with two buttons: yes=(title, callable), no=(title, callable)."""
            self.ask_cbs = (yes[1], no[1])
            w, pad, h = 470, 16, 66
            yes_btn = NSButton.buttonWithTitle_target_action_(yes[0], self, "askYes:")
            yes_btn.setBezelColor_(NSColor.controlAccentColor())
            yes_btn.sizeToFit()
            no_btn = NSButton.buttonWithTitle_target_action_(no[0], self, "askNo:")
            no_btn.sizeToFit()
            yw, nw = yes_btn.frame().size.width, no_btn.frame().size.width
            text_w = w - 2 * pad - yw - nw - 16
            head = label(title, size=13.5, weight=0.3, wrap_width=text_w)
            body = label(sub, size=11.5, weight=0.0, secondary=True, wrap_width=text_w)
            head.sizeToFit()
            body.sizeToFit()
            outer, content = make_glass(w, h, 22)
            hh, bh = head.frame().size.height, body.frame().size.height
            top = (h + hh + bh + 2) / 2
            head.setFrame_(NSMakeRect(pad, top - hh, text_w, hh))
            body.setFrame_(NSMakeRect(pad, top - hh - 2 - bh, text_w, bh))
            content.addSubview_(head)
            content.addSubview_(body)
            by = (h - yes_btn.frame().size.height) / 2
            no_btn.setFrameOrigin_((w - pad - yw - 8 - nw, by))
            yes_btn.setFrameOrigin_((w - pad - yw, by))
            content.addSubview_(no_btn)
            content.addSubview_(yes_btn)
            self._present(outer, w, h, seconds, "ask")

        def askYes_(self, sender):
            cbs = getattr(self, "ask_cbs", None)
            self.hide()
            if cbs:
                cbs[0]()

        def askNo_(self, sender):
            cbs = getattr(self, "ask_cbs", None)
            self.hide()
            if cbs:
                cbs[1]()

        @objc.python_method
        def meeting_pill(self, text, stop):
            """"● Zoom call · 12:04  [Stop]": built once, then only its text changes."""
            if self.kind == "meeting" and getattr(self, "pill_label", None) is not None and self.panel.isVisible():
                self.pill_label.setStringValue_(text)
                return
            self.status(text, "dot", button=("Stop", stop), kind="meeting")
            # the label status() made is the first text field in the pill
            self.pill_label = None
            try:
                for v in self.panel.contentView().subviews()[-1].subviews():
                    if v.isKindOfClass_(NSTextField) and not v.isKindOfClass_(NSButton):
                        self.pill_label = v
                        break
            except Exception:
                self.pill_label = None

        @objc.python_method
        def hide(self):
            if self.panel is None or not self.panel.isVisible():
                return
            self.hide_at = None
            self.kind = None
            gen = self.gen
            self.panel.animator().setAlphaValue_(0.0)
            self.performSelector_withObject_afterDelay_("finishHide:", gen, 0.25)

        def finishHide_(self, gen):
            if gen == self.gen and self.panel is not None:
                self.panel.orderOut_(None)

        @objc.python_method
        def tick(self, now):
            if self.hide_at and now >= self.hide_at:
                # keep it up while the pointer is over it
                if self.panel is not None and NSPointInRect(NSEvent.mouseLocation(), self.panel.frame()):
                    self.hide_at = now + 1.0
                else:
                    self.hide()

    # ------------------------------------------------------------------ JS bridge
    try:
        _bridge_protocols = [objc.protocolNamed("WKScriptMessageHandler")]
    except Exception:
        _bridge_protocols = []

    class Bridge(NSObject, protocols=_bridge_protocols):
        def initWithOwner_source_(self, owner, source):
            self = objc.super(Bridge, self).init()
            if self is None:
                return None
            self.owner = owner
            self.source = source
            return self

        def userContentController_didReceiveScriptMessage_(self, controller, message):
            try:
                body = message.body()
                self.owner.handle(str(body["action"]), body, self.source)
            except Exception:
                log.exception("Bridge message failed")

    # ------------------------------------------------------------------ app delegate
    ICONS = {"loading": "hourglass", "idle": "waveform", "recording": "waveform.circle.fill",
             "transcribing": "ellipsis.circle", "error": "exclamationmark.triangle",
             "noperm": "exclamationmark.triangle"}
    FALLBACK_TITLES = {"loading": "⏳", "idle": "🎙", "recording": "🔴", "transcribing": "✍️",
                       "error": "⚠️", "noperm": "⚠️"}
    TITLEBAR = 28
    SIDEBAR_W = 268   # the calendar column; .side in POPOVER_HTML has the same width

    def fourcc(s):
        return int.from_bytes(s.encode("ascii"), "big")

    def launched_at_login():
        """True when macOS started us as a login item (then we don't pop a window open)."""
        try:
            from Foundation import NSAppleEventManager
            ev = NSAppleEventManager.sharedAppleEventManager().currentAppleEvent()
            if ev is None:
                return False
            prop = ev.paramDescriptorForKeyword_(fourcc("prdt"))
            return prop is not None and prop.enumCodeValue() == fourcc("lgit")
        except Exception:
            return False

    class AppDelegate(NSObject):
        def applicationDidFinishLaunching_(self, note):
            # Show the window if you opened Babel yourself; stay quiet when it was
            # started at login or restarted after a crash.
            if is_managed():
                show = SHOW_FLAG.exists()
                try:
                    SHOW_FLAG.unlink()
                except Exception:
                    pass
            else:
                show = not launched_at_login()
            self.started_at = time.time()
            self.last_tap_check = time.time()
            self.dictation = Dictation()
            self.listener = HotkeyListener(self.dictation)
            self.hotkey_error = ""
            self.listening = self.listener.start()
            if not self.listening:
                ask_accessibility()
            self.last_tap_try = time.time()
            self.hud = HUD.alloc().init()
            self.prev_app = None
            self.shown_icon = None
            self.last_state = None
            self.ready_announced = False
            self.noperm_shown = False
            self.history_sent = -1
            self.views = {}
            self.updater = Updater()
            self.ready = {}
            self.window = None
            self.pending_view = None
            self.meeting = None
            self.meeting_events = queue.Queue()
            self.detector = CallDetector()
            self.call_processes = {}
            self.capture_install_failed = False
            if recover_meetings():
                self.dictation.history_version += 1
            if meeting_supported():
                threading.Thread(target=self._watch_calls, daemon=True).start()

            self.build_menu()

            # menu bar icon
            self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
            btn = self.item.button()
            btn.setTarget_(self)
            btn.setAction_("togglePopover:")
            btn.sendActionOn_((1 << 2) | (1 << 4))   # left or right click
            btn.setToolTip_(APP_NAME)
            try:
                self.item.setAutosaveName_("BabelStatusItem")
            except Exception:
                pass
            self._set_icon("loading")

            # popover with the history page
            vc = NSViewController.alloc().init()
            vc.setView_(self.make_webview("popover", 380, 540))
            self.popover = NSPopover.alloc().init()
            self.popover.setContentViewController_(vc)
            self.popover.setContentSize_(NSMakeSize(380, 540))
            self.popover.setBehavior_(1)   # transient: closes when you click elsewhere
            self.popover.setAnimates_(True)
            self.popover.setDelegate_(self)

            # wake from sleep, and "show the window" requests from a second launch
            ws = NSWorkspace.sharedWorkspace().notificationCenter()
            ws.addObserver_selector_name_object_(self, "didWake:", "NSWorkspaceDidWakeNotification", None)
            ws.addObserver_selector_name_object_(self, "willSleep:", "NSWorkspaceWillSleepNotification", None)
            from Foundation import NSDistributedNotificationCenter
            NSDistributedNotificationCenter.defaultCenter().addObserver_selector_name_object_(
                self, "showRequested:", f"{AGENT_LABEL}.show", None)

            t = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(0.1, self, "tick:", None, True)
            NSRunLoop.currentRunLoop().addTimer_forMode_(t, NSRunLoopCommonModes)
            self.timer = t
            log.info("App started (bundle=%s, background helper=%s)", running_as_bundle(), is_managed())

            if show:
                if CFG["show_in_dock"]:
                    self.showWindow()
                else:
                    self.showPopover()

        def didWake_(self, note):
            log.info("Mac woke from sleep")
            self.dictation.on_wake()
            self.last_tap_check = 0          # check the shortcut listener right away
            self.listener.held = False
            if self.dictation.state == "recording":
                self.dictation.fn_up()       # slept mid-dictation: finish what was said

        def willSleep_(self, note):
            log.info("Mac is going to sleep")
            if self.dictation.state == "recording":
                self.listener.held = False
                self.dictation.fn_up()       # finish what you said so far

        def showRequested_(self, note):
            if CFG["show_in_dock"]:
                self.showWindow()
            else:
                self.showPopover()

        def applicationShouldHandleReopen_hasVisibleWindows_(self, app, flag):
            # clicking the Dock icon, or opening the app again from Finder/Spotlight
            if CFG["show_in_dock"]:
                self.showWindow()
            else:
                self.showPopover()
            return True

        def applicationShouldTerminateAfterLastWindowClosed_(self, app):
            return False  # closing the window keeps dictation running

        # ---- menus (needed for Copy/Paste/Select All in the window, and Cmd+W/Cmd+Q)
        @objc.python_method
        def build_menu(self):
            from AppKit import NSMenu, NSMenuItem

            def add(menu, title, action, key, target=None):
                it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
                if target is not None:
                    it.setTarget_(target)
                menu.addItem_(it)
                return it

            main = NSMenu.alloc().init()

            app_menu = NSMenu.alloc().initWithTitle_(APP_NAME)
            add(app_menu, f"About {APP_NAME}", "orderFrontStandardAboutPanel:", "")
            app_menu.addItem_(NSMenuItem.separatorItem())
            add(app_menu, "History", "openHistory:", "0", self)
            add(app_menu, "Settings…", "openSettings:", ",", self)
            add(app_menu, "Check for Updates…", "checkForUpdates:", "", self)
            add(app_menu, "Transcribe a File…", "transcribeFile:", "o", self)
            self.meeting_item = add(app_menu, "Transcribe a Meeting", "toggleMeeting:", "M", self)
            app_menu.addItem_(NSMenuItem.separatorItem())
            add(app_menu, f"Hide {APP_NAME}", "hide:", "h")
            add(app_menu, f"Quit {APP_NAME}", "terminate:", "q")

            edit_menu = NSMenu.alloc().initWithTitle_("Edit")
            add(edit_menu, "Undo", "undo:", "z")
            add(edit_menu, "Redo", "redo:", "Z")
            edit_menu.addItem_(NSMenuItem.separatorItem())
            add(edit_menu, "Cut", "cut:", "x")
            add(edit_menu, "Copy", "copy:", "c")
            add(edit_menu, "Paste", "paste:", "v")
            add(edit_menu, "Select All", "selectAll:", "a")

            win_menu = NSMenu.alloc().initWithTitle_("Window")
            add(win_menu, "Minimize", "performMiniaturize:", "m")
            add(win_menu, "Close", "performClose:", "w")

            for menu in (app_menu, edit_menu, win_menu):
                holder = NSMenuItem.alloc().init()
                holder.setSubmenu_(menu)
                main.addItem_(holder)
            app = NSApplication.sharedApplication()
            app.setMainMenu_(main)
            app.setWindowsMenu_(win_menu)

        def openHistory_(self, sender):
            self.showWindow("history")

        def openSettings_(self, sender):
            self.showWindow("settings")

        def checkForUpdates_(self, sender):
            self.showWindow("settings")
            self.updater.check()
            self.push()

        def transcribeFile_(self, sender):
            self.choose_file_to_transcribe()

        def toggleMeeting_(self, sender):
            if self.meeting is not None and not self.meeting.stopping:
                self.stop_meeting()
            else:
                self.start_meeting(None)

        # ---- meetings
        @objc.python_method
        def _watch_calls(self):
            """Every 2 s: which call apps use the microphone (background thread)."""
            failures = 0
            while True:
                time.sleep(2)
                try:
                    running = self.meeting is not None and not self.meeting.stopping
                    if not CFG.get("meeting_ask", True) and not running:
                        continue
                    if not extra_ready("catap"):
                        if self.capture_install_failed:
                            continue
                        try:
                            install_extras(EXTRA_CAPTURE)
                        except Exception:
                            log.exception("Couldn't install meeting capture")
                            self.capture_install_failed = True
                            continue
                    import catap
                    me = os.getpid()
                    apps = {}
                    for p in catap.list_audio_processes():
                        if p.pid == me:
                            continue
                        a = meeting_app(p.bundle_id, p.name)
                        if a:
                            apps.setdefault(a, []).append(p)
                    self.call_processes = apps
                    holding = {a for a, ps in apps.items() if any(p.is_inputting for p in ps)}
                    current = self.meeting.app if running else None
                    for ev in self.detector.update(time.time(), holding, meeting_app=current or None):
                        self.meeting_events.put(ev)
                    failures = 0
                except Exception:
                    failures += 1
                    if failures in (1, 30):
                        log.exception("Watching for calls failed")
                    time.sleep(min(60, 2 * failures))

        @objc.python_method
        def start_meeting(self, app):
            if self.meeting is not None and not self.meeting.finished:
                self.hud.status("A meeting is already being transcribed", "info.circle", seconds=3)
                return
            if not meeting_supported():
                self.hud.status("Meeting transcripts need macOS 14.2 or later", "info.circle", seconds=5)
                return
            if app is None:   # started by hand: the call app that holds the mic, if any
                holding = [a for a, ps in self.call_processes.items() if any(p.is_inputting for p in ps)]
                app = holding[0] if holding else None
            self.hud.status("Starting the meeting transcript…", "spinner", kind="meeting-start")
            threading.Thread(target=self._start_meeting_bg, args=(app,), daemon=True).start()

        @objc.python_method
        def _start_meeting_bg(self, app):
            d = self.dictation
            try:
                if not extra_ready("catap"):
                    d.notes.put("Getting meeting transcripts ready (once)…")
                    install_extras(EXTRA_CAPTURE)
                procs = list(self.call_processes.get(app, [])) if app else None
                m = Meeting(app, d, processes=procs or None)
                m.start()
                self.meeting = m
                self.detector.asked.add(app)
                log.info("Meeting started: %s (%s)", m.title, "app" if procs else "all sound but Babel")
                d.notes.put(f"Transcribing the {m.title}. Let everyone know.")
            except Exception as e:
                log.exception("Couldn't start the meeting transcript")
                d.notes.put(f"Couldn't start the meeting transcript ({e}).")
                self.meeting = None
            self.need_push = True

        @objc.python_method
        def stop_meeting(self):
            m = self.meeting
            if m is None or m.stopping:
                return
            m.stop_at = time.time()
            threading.Thread(target=m.stop, daemon=True).start()
            if self.hud.kind == "meeting":
                self.hud.hide()
            self.hud.status(f"Finishing the {m.title} transcript…", "spinner", seconds=4)
            self.need_push = True

        @objc.python_method
        def _meeting_tick(self, now):
            d = self.dictation
            while not self.meeting_events.empty():
                kind, app = self.meeting_events.get_nowait()
                if kind == "ask" and CFG.get("meeting_ask", True) and self.meeting is None \
                        and d.state == "idle" and self.hud.kind not in ("toast", "recording"):
                    self.hud.ask(f"Looks like you're in a {app} call", "Transcribe it? Let everyone know first.",
                                 ("Transcribe", lambda a=app: self.start_meeting(a)), ("Not now", lambda: None))
                elif kind == "ended" and self.meeting is not None and self.meeting.app == app:
                    log.info("The %s call ended - finishing the transcript", app)
                    self.stop_meeting()
            m = self.meeting
            if m is None:
                if self.meeting_item is not None and self.meeting_item.title() != "Transcribe a Meeting":
                    self.meeting_item.setTitle_("Transcribe a Meeting")
                return
            if self.meeting_item is not None:
                want = "Stop the Meeting Transcript" if not m.stopping else "Transcribe a Meeting"
                if self.meeting_item.title() != want:
                    self.meeting_item.setTitle_(want)
            if m.finished:
                self.meeting = None
                self.need_push = True
                return
            if m.stopping:
                if now - getattr(m, "stop_at", now) > 240 and not m.finished:
                    log.warning("Meeting: the last pieces never came back - saving it as it is")
                    with m.pending_lock:
                        m.pending = 0
                    m.files = {}
                    m.chunk_done(count=False)
                return
            secs = int(m.elapsed())
            if CFG["show_hud"] and self.hud.kind in (None, "meeting", "meeting-start") and d.state == "idle":
                self.hud.meeting_pill(f"{m.title} · {secs // 3600 and f'{secs // 3600}:' or ''}{secs // 60 % 60:02d}:{secs % 60:02d}",
                                      self.stop_meeting)
            if secs >= 40 and not m.silence_note and m.tap_silent():
                m.silence_note = True
                self.hud.status("Babel can't hear the call. Allow Babel under System Settings › Privacy & Security › "
                                "Screen & System Audio Recording.", "exclamationmark.triangle", seconds=10)
            n = len(m.turns.turns)
            if n != getattr(self, "meeting_turns_sent", -1) or now - getattr(self, "meeting_sent_at", 0) > 10:
                self.meeting_turns_sent, self.meeting_sent_at = n, now
                self.push()

        @objc.python_method
        def choose_file_to_transcribe(self):
            from AppKit import NSOpenPanel
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            panel = NSOpenPanel.openPanel()
            panel.setTitle_("Transcribe a File")
            panel.setMessage_("Choose a recording. Babel transcribes it on this Mac and puts the text in your history.")
            panel.setAllowsMultipleSelection_(True)
            panel.setCanChooseDirectories_(False)
            if panel.runModal() == 1:
                for url in panel.URLs():
                    self.dictation.transcribe_file(str(url.path()))

        def applicationWillTerminate_(self, note):
            try:
                self.dictation.ducker.restore_now()
            except Exception:
                pass
            m = getattr(self, "meeting", None)
            if m is not None and not m.stopping:
                try:   # what was said so far is saved on the next start (recover_meetings)
                    m._save_live()
                    m.stop()
                except Exception:
                    pass

        # ---- web views (same page in the popover and the window)
        @objc.python_method
        def make_webview(self, source, w, h):
            cfg = WebKit.WKWebViewConfiguration.alloc().init()
            ucc = WebKit.WKUserContentController.alloc().init()
            bridge = Bridge.alloc().initWithOwner_source_(self, source)
            ucc.addScriptMessageHandler_name_(bridge, "bark")
            cfg.setUserContentController_(ucc)
            web = WebKit.WKWebView.alloc().initWithFrame_configuration_(NSMakeRect(0, 0, w, h), cfg)
            try:
                web.setValue_forKey_(False, "drawsBackground")   # let the glass show through
            except Exception:
                pass
            page = POPOVER_HTML.replace("<!--history-lib-->", HISTORY_LIB)
            web.loadHTMLString_baseURL_(page.replace("<body>", f'<body class="{source}">'), None)
            self.views[source] = web
            self.ready[source] = False
            setattr(self, f"_bridge_{source}", bridge)   # keep it alive
            return web

        # ---- state
        @objc.python_method
        def ui_state(self):
            s = self.dictation.state
            if s == "idle" and not self.listening:
                return "noperm"
            return s

        @objc.python_method
        def _set_icon(self, state):
            if state == self.shown_icon:
                return
            self.shown_icon = state
            btn = self.item.button()
            img = sf_symbol(ICONS.get(state, "waveform"))
            if img is not None:
                btn.setImage_(img)
                btn.setTitle_("")
            else:
                btn.setTitle_(FALLBACK_TITLES.get(state, "🎙"))
            try:
                btn.setContentTintColor_(NSColor.systemRedColor() if state == "recording" else None)
            except Exception:
                pass

        @objc.python_method
        def status_payload(self):
            s = self.ui_state()
            text = self.dictation.status
            if s == "noperm":
                text = "Needs Accessibility access"
            return {"state": s, "text": text, "login": login_item_enabled(),
                    "access": bool(self.listening),
                    "hotkey": {
                        "value": (f"mod:{CFG['hotkey']['code']}"
                                  if CFG["hotkey"]["kind"] == "mod" and CFG["hotkey"]["code"] in PRESET_MODS
                                  else "custom"),
                        "name": hotkey_name(), "short": hotkey_name(short=True),
                        "recording": self.listener.recording, "error": self.hotkey_error,
                    },
                    "settings": {k: CFG[k] for k in DEFAULTS},
                    "audio": AUDIO.usage(),
                    "devices": getattr(self, "devices", None),
                    "playing": getattr(self, "playing_id", None),
                    "meeting": self.meeting.live() if getattr(self, "meeting", None) is not None else None,
                    "meetings": meeting_supported(),
                    "update": self.updater.payload(),
                    "about": f"{APP_NAME} {version_label()} · Speech model: {model_name()} "
                             f"· Runs entirely on this Mac"}

        @objc.python_method
        def push(self, history=False):
            payload = {"status": self.status_payload()}
            if history:
                payload["history"] = history_payload()
                self.history_sent = self.dictation.history_version
            js = "window.barkUpdate(%s)" % json.dumps(payload, ensure_ascii=False)
            for source, web in self.views.items():
                if self.ready.get(source):
                    web.evaluateJavaScript_completionHandler_(js, None)

        # ---- timer
        def tick_(self, timer):
            try:
                self._tick()
            except Exception:
                log.exception("tick failed")

        @objc.python_method
        def _tick(self):
            d = self.dictation
            now = time.time()
            if not self.listening and now - self.last_tap_try > 2:
                self.last_tap_try = now
                self.listening = self.listener.start()
                if self.listening:
                    self.hud.hide()
            elif self.listening and now - self.last_tap_check > 2:
                self.last_tap_check = now
                if not self.listener.healthy():
                    self.listening = self.listener.restart()
            if d.state == "recording":
                self.listener.check_still_held()
                if not self.listener.held and d.stop_requested_at is None and not d.hands_free:
                    # Recording, but nobody holds the key (e.g. the Mac slept mid-dictation).
                    log.info("Recording without the shortcut held - stopping it")
                    d.fn_up()
            d.watchdog()
            if d.hands_free != getattr(self, "shown_hands_free", False):
                self.shown_hands_free = d.hands_free
                if d.hands_free and d.state == "recording" and CFG["show_hud"]:
                    self.hud.status(f"Listening · hands-free - tap {hotkey_name(short=True)} to finish, Esc cancels",
                                    "dot", kind="recording")
            if getattr(self, "need_push", False):
                self.need_push = False
                self.push()
            if d.paste_last_requested:
                d.paste_last_requested = False
                d.paste_last()
            if now >= getattr(self, "next_prune", 0):
                self.next_prune = now + 6 * 3600
                threading.Thread(target=AUDIO.prune, daemon=True).start()
            sound = getattr(self, "sound", None)
            if sound is not None and not sound.isPlaying():
                self.stop_playing()
            self._meeting_tick(now)
            while not d.notes.empty():
                note = d.notes.get_nowait()
                if self.hud.kind != "toast":
                    warn = "wasn't ready" in note or "wrong" in note or "stuck" in note
                    self.hud.status(note, "exclamationmark.triangle" if warn else "info.circle", seconds=4)
            if self.started_at and now - self.started_at > 120:
                self.started_at = None       # ran fine for 2 minutes: reset the crash counter
                try:
                    STARTS_FILE.unlink()
                except Exception:
                    pass

            # new shortcut recorded in Settings
            lst = self.listener
            if lst.recording and now - lst.record_started > 15:
                lst.cancel_record("No key was pressed. Try again.")
            if lst.result is not None:
                hk, err = lst.result
                lst.result = None
                if hk is not None:
                    CFG["hotkey"] = hk
                    save_config()
                    log.info("Shortcut changed to %s", hotkey_name())
                    if d.state == "idle":
                        d.refresh_idle_status()
                self.hotkey_error = err or ""
                self.push()

            # Toasts first, so the "Transcribing…" pill being hidden can't take them down.
            while not d.toasts.empty():
                self.hud.transcript(d.toasts.get_nowait(), CFG["toast_seconds"])

            state = self.ui_state()
            self._set_icon(state)
            if state != self.last_state:
                self.on_state_change(self.last_state, state)
                self.last_state = state
                self.push()
            elif self.hud.kind == "recording" and d.state != "recording":
                self.hud.hide()   # never leave "Listening…" up when the mic is off
            if d.nudge:
                d.nudge = False
                self.hud.status("Still loading the speech model - one moment", "spinner", kind="loading")
            if self.history_sent != d.history_version:
                self.push(history=True)

            up = self.updater
            up.tick(now)
            if up.changed:
                up.changed = False
                self.push()
                latest = up.info.get("latest")
                if (up.state == "available" and latest and latest != up.announced
                        and d.state == "idle" and self.hud.kind is None):
                    up.announced = latest
                    n = int(up.info.get("new") or 0)
                    self.hud.status(f"Babel update ready ({n} change{'s' if n != 1 else ''})", "arrow.down.circle",
                                    seconds=8, button=("Install", self.install_update))
            if up.restart_now:
                up.restart_now = False
                self.relaunch()
            if (d.relaunch_wanted and d.state == "idle" and self.hud.kind != "toast"
                    and (self.meeting is None or self.meeting.finished)):
                # The audio system stopped answering: a fresh start of Babel is what fixes it.
                d.relaunch_wanted = False
                log.warning("The microphone stopped responding - restarting Babel")
                self.relaunch(show=False)
            self.hud.tick(now)

        @objc.python_method
        def on_state_change(self, old, new):
            hud = self.hud
            if new == "loading":
                hud.status("Starting Babel…" if old is None else self.dictation.status,
                           "spinner", kind="loading")
            elif new == "recording":
                if CFG["show_hud"]:
                    hud.status("Listening…", "dot", kind="recording")
            elif new == "transcribing":
                if CFG["show_hud"]:
                    hud.status("Transcribing…", "spinner", kind="transcribing")
            elif new == "error":
                hud.status(f"The speech model couldn't start. Press {hotkey_name(short=True)} to try again.",
                           "exclamationmark.triangle", seconds=10,
                           button=("Open Log", lambda: open_path(LOG_FILE, True)))
            elif new == "noperm":
                if not self.noperm_shown:
                    self.noperm_shown = True
                    hud.status("Babel needs Accessibility access", "exclamationmark.triangle", seconds=12,
                               button=("Open Settings", self.open_accessibility))
            elif new == "idle":
                note, self.dictation.cancel_note = self.dictation.cancel_note, None
                if not self.ready_announced or old == "loading":
                    self.ready_announced = True
                    if hud.kind != "toast":
                        hud.status(f"Ready - hold {hotkey_name(short=True)} to dictate",
                                   "checkmark.circle.fill", seconds=2.5)
                elif note and hud.kind != "toast":
                    hud.status(note, "xmark.circle", seconds=3)
                elif hud.kind in ("recording", "transcribing", "loading"):
                    hud.hide()

        # ---- popover
        def togglePopover_(self, sender):
            if self.popover.isShown():
                self.popover.performClose_(None)
            else:
                self.showPopover()

        @objc.python_method
        def showPopover(self):
            if self.popover.isShown():
                return
            front = NSWorkspace.sharedWorkspace().frontmostApplication()
            if front is not None and str(front.bundleIdentifier() or "") != BUNDLE_ID:
                self.prev_app = front
            btn = self.item.button()
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            self.popover.showRelativeToRect_ofView_preferredEdge_(btn.bounds(), btn, 1)
            self.push(history=True)

        def popoverDidClose_(self, note):
            # give focus back to the app you were using
            if self.prev_app is not None:
                try:
                    self.prev_app.activateWithOptions_(0)
                except Exception:
                    pass
                self.prev_app = None

        # ---- history window
        @objc.python_method
        def showWindow(self, view=None):
            if view:
                self.pending_view = view
            if self.window is None:
                w, h = 1040, 700
                style = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 15)  # titled, closable, minimize, resize, full-size content
                win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                    NSMakeRect(0, 0, w, h), style, 2, False)
                win.setTitle_(APP_NAME)
                win.setTitlebarAppearsTransparent_(True)
                win.setMinSize_(NSMakeSize(780, 500))
                win.setReleasedWhenClosed_(False)
                bg = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
                bg.setMaterial_(7)          # sidebar: translucent, follows light/dark
                bg.setBlendingMode_(0)      # behind window
                bg.setAutoresizingMask_(2 | 16)
                # the calendar column keeps the sidebar glass (also under the traffic lights);
                # the dictations sit on the plain content background
                main = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(SIDEBAR_W, 0, w - SIDEBAR_W, h))
                main.setMaterial_(18)       # content background
                main.setBlendingMode_(1)    # within window
                main.setAutoresizingMask_(2 | 16)
                bg.addSubview_(main)
                web = self.make_webview("window", w, h - TITLEBAR)
                web.setFrame_(NSMakeRect(0, 0, w, h - TITLEBAR))
                web.setAutoresizingMask_(2 | 16)
                bg.addSubview_(web)
                win.setContentView_(bg)
                win.center()
                win.setFrameAutosaveName_("BabelHistoryCalendar")   # new name: the old size was too narrow
                self.window = win
            app = NSApplication.sharedApplication()
            app.activateIgnoringOtherApps_(True)
            self.window.makeKeyAndOrderFront_(None)
            self.push(history=True)
            self.push_view()

        @objc.python_method
        def push_view(self):
            view = getattr(self, "pending_view", None)
            if view and self.ready.get("window"):
                self.pending_view = None
                self.views["window"].evaluateJavaScript_completionHandler_(
                    "window.barkUpdate(%s)" % json.dumps({"view": view}), None)

        # ---- messages from the pages
        @objc.python_method
        def handle(self, action, body, source):
            in_popover = source == "popover"
            if action == "ready":
                self.ready[source] = True
                self.push(history=True)
                if source == "window":
                    self.push_view()
            elif action == "copy":
                set_clipboard(str(body.get("text", "")))
            elif action == "close":
                if in_popover:
                    self.popover.performClose_(None)
                elif self.window is not None:
                    self.window.performClose_(None)
            elif action == "window":
                self.prev_app = None   # don't hand focus away; the window is coming up
                self.popover.performClose_(None)
                self.showWindow()
            elif action == "timeline":
                if in_popover:
                    self.popover.performClose_(None)
                open_path(write_timeline_html())
            elif action == "settings":
                self.prev_app = None
                self.popover.performClose_(None)
                self.showWindow("settings")
            elif action == "set" and body.get("key") == "hotkey":
                value = str(body.get("value", ""))
                if value.startswith("mod:") and value[4:].isdigit() and int(value[4:]) in MOD_KEYS:
                    CFG["hotkey"] = {"kind": "mod", "code": int(value[4:])}
                    save_config()
                    self.hotkey_error = ""
                    if self.dictation.state == "idle":
                        self.dictation.refresh_idle_status()
                    self.push()
            elif action == "recordHotkey":
                self.hotkey_error = ""
                self.listener.begin_record()
                self.push()
            elif action == "cancelRecord":
                self.listener.cancel_record()
            elif action == "set":
                key = str(body.get("key", ""))
                if apply_setting(key, body.get("value")):
                    if key == "show_in_dock":
                        app = NSApplication.sharedApplication()
                        app.setActivationPolicy_(0 if CFG["show_in_dock"] else 1)
                        app.activateIgnoringOtherApps_(True)
                    self.push()
            elif action == "restart":
                self.relaunch()
            elif action == "repair":
                try:
                    (APP_HOME / "runtime" / "READY").unlink()   # next start shows the setup window
                except Exception:
                    pass
                self.relaunch()
            elif action == "reveal":
                open_path(APP_HOME)
            elif action == "log":
                open_path(LOG_FILE, True)
            elif action == "clear":
                clear_history()
                self.dictation.history_version += 1
                self.push(history=True)
            elif action in ("edit", "delete", "deleteDay", "keepAlt", "dropAlt", "redo", "play", "stopPlay",
                            "export", "addWord", "deleteAudio", "transcribeFile", "devices", "renameSpeaker"):
                self.handle_history(action, body)
            elif action == "access":
                if in_popover:
                    self.popover.performClose_(None)
                self.open_accessibility()
            elif action == "login":
                set_login_item(bool(body.get("on")))
                self.push()
            elif action == "checkUpdates":
                self.updater.check()
                self.push()
            elif action == "installUpdate":
                if in_popover:
                    self.popover.performClose_(None)
                self.install_update()
            elif action == "updateInTerminal":
                if in_popover:
                    self.popover.performClose_(None)
                self.updater.open_installer()
            elif action == "quit":
                NSApplication.sharedApplication().terminate_(None)
            elif action == "meetingStart":
                self.start_meeting(None)
            elif action == "meetingStop":
                self.stop_meeting()
            elif action == "appIcons":
                icons = {}
                for a in list(body.get("apps") or [])[:60]:
                    name, bundle = str(a.get("app", "")), str(a.get("bundle", ""))
                    if name:
                        icons[name] = app_icon(name, bundle)
                web = self.views.get(source)
                if web is not None:
                    web.evaluateJavaScript_completionHandler_(
                        "window.barkUpdate(%s)" % json.dumps({"icons": icons}), None)

        @objc.python_method
        def handle_history(self, action, body):
            """History window actions: edit, delete, replay, transcribe again, export…"""
            d = self.dictation
            eid = str(body.get("id", ""))
            changed = False
            if action == "edit":
                changed = edit_entry(eid, body.get("text", ""))
            elif action == "delete":
                changed = delete_entries(ids=[eid]) > 0
            elif action == "deleteDay":
                changed = delete_entries(day=str(body.get("day", ""))[:10]) > 0
            elif action == "keepAlt":
                e = find_entry(eid)
                if e and e.get("alt"):
                    edit_entry(eid, e["alt"])
                    changed = update_entry(eid, alt=None, alt_lang=None) or True
            elif action == "dropAlt":
                changed = update_entry(eid, alt=None, alt_lang=None)
            elif action == "redo":
                lang = str(body.get("language") or "") or None
                d.transcribe_again(eid, lang if lang in T2_LANGUAGES or lang == "auto" else None)
            elif action == "play":
                self.play_recording(eid)
            elif action == "stopPlay":
                self.stop_playing()
            elif action == "export":
                try:
                    path = export_history(str(body.get("scope", "all")), str(body.get("format", "md")))
                    subprocess.Popen(["/usr/bin/open", "-R", str(path)])
                except Exception:
                    log.exception("Export failed")
                    self.hud.status("Export failed - see the log", "exclamationmark.triangle", seconds=4)
            elif action == "addWord":
                heard, write = str(body.get("heard", "")).strip(), str(body.get("write", "")).strip()
                if heard and write:
                    CFG["dictionary"] = clean_word_list("dictionary", [
                        {"heard": heard, "write": write, "learned": bool(body.get("learned"))}] + CFG["dictionary"])
                    save_config()
                    self.push()
            elif action == "renameSpeaker":
                e = find_entry(eid)
                key, name = str(body.get("key", "")), " ".join(str(body.get("name", "")).split())[:40]
                if e and e.get("kind") == "meeting" and key in (e.get("speakers") or {}) and name:
                    speakers = dict(e["speakers"], **{key: name})
                    changed = update_entry(eid, speakers=speakers, text=MeetingTurns(e.get("turns"), speakers).text())
            elif action == "deleteAudio":
                self.stop_playing()
                AUDIO.delete_all()
                changed = True
            elif action == "transcribeFile":
                self.choose_file_to_transcribe()
            elif action == "devices":
                def work():
                    self.devices = input_device_names()
                    self.need_push = True
                threading.Thread(target=work, daemon=True).start()
            if changed:
                d.history_version += 1
                self.push(history=True)

        @objc.python_method
        def play_recording(self, eid):
            from AppKit import NSSound
            self.stop_playing()
            e = find_entry(eid)
            p = AUDIO.path(e.get("audio")) if e and e.get("audio") else None
            if p is None or not p.exists():
                self.hud.status("That recording isn't kept any more", "info.circle", seconds=3)
                return
            sound = NSSound.alloc().initWithContentsOfFile_byReference_(str(p), True)
            if sound is None or not sound.play():
                self.hud.status("Couldn't play that recording", "exclamationmark.triangle", seconds=3)
                return
            # a meeting: your side plays along with the call
            mine = AUDIO.path(e.get("audio_mic")) if e.get("audio_mic") else None
            self.sound2 = None
            if mine is not None and mine.exists():
                s2 = NSSound.alloc().initWithContentsOfFile_byReference_(str(mine), True)
                if s2 is not None and s2.play():
                    self.sound2 = s2
            self.sound, self.playing_id = sound, eid
            self.push()

        @objc.python_method
        def stop_playing(self):
            for name in ("sound", "sound2"):
                sound = getattr(self, name, None)
                if sound is not None:
                    sound.stop()
            self.sound, self.sound2, self.playing_id = None, None, None
            self.push()

        @objc.python_method
        def install_update(self):
            """Restarting mid-dictation would lose it, so that waits."""
            if self.dictation.state in ("recording", "transcribing"):
                self.hud.status("Finish the dictation first, then click Install again", "info.circle", seconds=4)
                return
            self.updater.install()
            self.push()

        @objc.python_method
        def relaunch(self, show=True):
            """Quit and start again (with the window open, unless show is False)."""
            if show:
                try:
                    SHOW_FLAG.touch()
                except Exception:
                    pass
            if is_managed():
                cmd = ["/bin/sh", "-c", 'sleep 1; exec /bin/launchctl kickstart "$0"', _job()]
            else:
                cmd = ["/bin/sh", "-c", 'sleep 1; exec /usr/bin/open -n "$0"', bundle_path()]
            subprocess.Popen(cmd, start_new_session=True)
            NSApplication.sharedApplication().terminate_(None)

        @objc.python_method
        def open_accessibility(self):
            open_path("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")

    app = NSApplication.sharedApplication()
    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    # Dock icon (regular app) or menu bar only (accessory)
    app.setActivationPolicy_(0 if CFG["show_in_dock"] else 1)
    AppHelper.runEventLoop()

def check():
    """Used by the installer: confirms the app's packages import inside the launcher."""
    import AppKit  # noqa: F401
    import WebKit  # noqa: F401
    import Quartz  # noqa: F401
    print(f"OK - running in {sys.prefix}")


def selftest():
    """Used by the installer: load the model and transcribe some silence."""
    print("Loading model (first time can take a minute)…", flush=True)
    t0 = time.time()
    e = Engine(allow_metal=False)   # checks the PyTorch engine, which Babel always falls back on
    e.load()
    print(f"OK - model runs on {e.device.upper()}, loaded in {time.time() - t0:.1f}s", flush=True)
    t0 = time.time()
    e.transcribe(np.zeros(SAMPLE_RATE * 5, dtype=np.float32), SAMPLE_RATE)
    print(f"5 s of audio transcribed in {time.time() - t0:.2f}s", flush=True)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--check" in sys.argv:
        check()
    else:
        log.info("Starting Babel (pid %d%s)", os.getpid(), ", background helper" if is_managed() else "")
        if hand_off():
            sys.exit(0)
        if is_managed():
            if other_instances():
                log.info("Babel is already running")
                post_show()
                sys.exit(0)
            if crash_loop():
                log.error("Babel was restarted 5 times in 5 minutes - stopping")
                show_crash_alert()
                sys.exit(0)
        try:
            run_app()
        except Exception:
            log.exception("Babel crashed")
            raise
