"""AI cleanup (1.8.0): Sidon speech restoration, the free, open-source cousin of Riverside's Magic Audio.

Removes background noise and room echo and rebuilds a full-range voice. Runs on the Mac's CPU; nothing is uploaded.
Model: sarulab-speech/sidon-v0.1 (MIT), w2v-BERT 2.0 features + vocoder, 48 kHz out. Same steps as the
authors' demo (huggingface.co/spaces/sarulab-speech/sidon_demo_beta), with audio in and out through ffmpeg.

The packages (torch, transformers, about 1 GB) and the model (about 1 GB) are downloaded the first time it's used.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

MODEL_REPO = "sarulab-speech/sidon-v0.1"
MODEL_ID = "sidon-v0.1-cpu-c30"      # part of every cache key: a new model or chunking means new audio
PACKAGES = ["torch", "transformers"]
CHUNK_S = 30   # most seconds per step. The demo uses 96, but the output level depends on chunk length (a 24 s
               # last chunk came out 6-7 dB louder than the 96 s ones) and 96 s peaked near 10 GB of memory.
               # Equal chunks of at most 30 s: level steady within about 0.5 dB, about 3.5 GB.


def ready() -> bool:
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
        return True
    except Exception:
        return False


def install(uv: Path | None, say=print) -> None:
    """Install the AI packages into this Python, once. Uses the app's own uv (Mac) or pip (elsewhere)."""
    if ready():
        return
    say("Downloading the AI sound tools (one time, about 300 MB)")
    if uv and uv.exists():
        cmd = [str(uv), "pip", "install", "--quiet", "--python", sys.executable, *PACKAGES]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--quiet", *PACKAGES]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode or not ready():
        raise RuntimeError("couldn't install the AI sound tools: " + (r.stderr or r.stdout or "")[-300:])


def _models(say=print):
    import torch
    import transformers
    from huggingface_hub import hf_hub_download
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    say("Getting the AI sound model (one time, about 1 GB)")
    fe = torch.jit.load(hf_hub_download(MODEL_REPO, filename="feature_extractor_cpu.pt"), map_location="cpu")
    dec = torch.jit.load(hf_hub_download(MODEL_REPO, filename="decoder_cpu.pt"), map_location="cpu")
    pre = transformers.SeamlessM4TFeatureExtractor.from_pretrained("facebook/w2v-bert-2.0")
    return fe, dec, pre


def restore(ffmpeg: str, src: Path, out: Path, start: float | None = None, length: float | None = None,
            progress=None, say=print) -> Path:
    """Restore the voice in src (any audio/video file) to out (48 kHz mono 16-bit WAV, same length).

    progress(frac, seconds_done, seconds_total) is called after each chunk."""
    import numpy as np
    import torch

    torch.set_num_threads(max(1, os.cpu_count() or 1))
    cut = (["-ss", f"{start:.3f}"] if start is not None else []) + (["-t", f"{length:.3f}"] if length else [])

    def pcm(rate: int, af: str) -> "np.ndarray":
        r = subprocess.run([ffmpeg, "-v", "error", *cut, "-i", str(src), "-vn", "-ac", "1", "-ar", str(rate),
                            "-af", af, "-f", "f32le", "-"], capture_output=True)
        if r.returncode:
            raise RuntimeError("ffmpeg: " + r.stderr.decode(errors="replace")[-300:])
        return np.frombuffer(r.stdout, np.float32)

    # The demo scales to 0.9 peak and high-passes at 50 Hz before resampling to 16 kHz.
    x48 = pcm(48000, "highpass=f=50")
    n_out = len(x48)
    if n_out == 0:
        raise RuntimeError("no audio")
    peak = float(np.abs(x48).max()) or 1.0
    del x48
    x16 = pcm(16000, f"highpass=f=50,volume={0.9 / peak:.6f}")
    fe, dec, pre = _models(say)
    say("AI cleanup: removing noise and room echo")
    w = torch.nn.functional.pad(torch.from_numpy(x16.copy()), (0, 24000))
    n = -(-len(w) // (16000 * CHUNK_S))
    size = -(-len(w) // n // 320) * 320          # equal chunks, whole 20 ms frames
    chunks = list(w.split(size))
    total = len(x16) / 16000
    parts, cache = [], None
    t0 = time.time()
    with torch.inference_mode():
        for i, chunk in enumerate(chunks):
            inp = pre(torch.nn.functional.pad(chunk, (160, 160)), return_tensors="pt", sampling_rate=16000)
            f = fe(inp["input_features"])["last_hidden_state"]
            if cache is not None:
                f = torch.cat([cache, f], dim=1)
            parts.append(dec(f.transpose(1, 2)).view(-1)[:-960].numpy().copy())
            cache = f[:, -1:]
            if progress:
                progress((i + 1) / len(chunks), min(total, (i + 1) * CHUNK_S), total)
    y = np.concatenate(parts)[:n_out]
    if len(y) < n_out:
        y = np.pad(y, (0, n_out - len(y)))
    y = np.clip(y, -1.0, 1.0)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.wav")
    p = subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "f32le", "-ar", "48000", "-ac", "1", "-i", "-",
                        "-c:a", "pcm_s16le", str(tmp)], input=y.astype(np.float32).tobytes(), capture_output=True)
    if p.returncode:
        raise RuntimeError("ffmpeg: " + p.stderr.decode(errors="replace")[-300:])
    tmp.replace(out)
    say(f"AI cleanup: {total:.0f} s of audio in {time.time() - t0:.0f} s")
    return out
