"""canterville.ogg (LibriVox, public domain) -> 3 minutes of 16 kHz mono WAV, after its intro."""
import sys

import numpy as np
import soundfile as sf
import soxr

audio, sr = sf.read(sys.argv[1], dtype="float32", always_2d=True)
audio = audio.mean(axis=1)
audio = soxr.resample(audio, sr, 16000).astype(np.float32)
piece = audio[16000 * 30:16000 * 210]
sf.write(sys.argv[2], piece, 16000, subtype="PCM_16")
print(f"speech: {len(piece) / 16000:.0f}s from {len(audio) / 16000:.0f}s, peak {float(np.abs(piece).max()):.2f}")
