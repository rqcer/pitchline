"""RMVPE vocal pitch tracker, inference only.

RMVPE (Wei, Cao, Dan and Chen 2023, "RMVPE: A Robust Model for Vocal Pitch Estimation in Polyphonic
Music", Interspeech) reads the pitch of the singing from a log-mel spectrogram with a deep U-Net and
a bidirectional GRU, and was trained on singing with accompaniment. On separated vocal stems it
holds quiet and breathy singing that CREPE's periodicity drops, and it rarely follows instrument
bleed.

The network and decoding are adapted from the Retrieval-based-Voice-Conversion-WebUI project (MIT
License, Copyright (c) 2023 liujing04, 源文雨 and Ftps); the weights are its rmvpe.pt
(huggingface.co/lj1995/VoiceConversionWebUI, MIT License). Changes: inference only, the mel
filterbank is written out here (no librosa call, so a librosa upgrade can't shift it), and long songs
run in overlapping chunks so memory stays bounded.

The output grid is CREPE's: 360 bins, 20 cents apart, bin 0 at 1997.38 cents above 10 Hz (31.7 Hz),
one frame per 10 ms centred on k * 10 ms, so salience maps from the two trackers line up exactly.

Self-contained (torch + numpy + soxr only): pitch(audio, sr) -> (hz, confidence) is all a caller needs.
Weights are loaded with torch.load(weights_only=True), which reads tensors and never runs code, and
are checked against their published SHA-256 fingerprint first.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

SR = 16000
HOP = 160                       # 10 ms
BINS = 360
CENTS0 = 1997.3794084376191     # bin 0, in cents above 10 Hz (same grid as CREPE)
THRESHOLD = 0.03                # RVC's voicing threshold on the peak salience
SPEC = {
    "file": "rmvpe.pt",
    "url": "https://huggingface.co/lj1995/VoiceConversionWebUI/resolve/main/rmvpe.pt",
    "sha256": "6d62215f4306e3ca278246188607209f09af3dc77ed4232efdd069798c4ec193",
    "size": 181184272,
}

_models_dir: Path | None = None
_verified: set[tuple[str, int, int]] = set()
_nets: dict[str, object] = {}
_lock = threading.Lock()


def configure(models_dir) -> None:
    """Where the checkpoint lives (the app's models folder, models/rmvpe)."""
    global _models_dir
    _models_dir = Path(models_dir)


def model_path() -> Path:
    if _models_dir is not None:
        return _models_dir / SPEC["file"]
    # Not configured (scripts, tests): the app's default models folder.
    models = os.environ.get("PITCHLINE_MODELS")
    if not models:
        home = (Path.home() / "Library" / "Application Support" / "Pitchline" if sys.platform == "darwin"
                else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "pitchline")
        models = str(home / "data" / "models")
    return Path(models).expanduser() / "rmvpe" / SPEC["file"]


def is_downloaded() -> bool:
    try:
        p = model_path()
        return p.exists() and p.stat().st_size == SPEC["size"]
    except OSError:
        return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify() -> None:
    """Raise unless the checkpoint is present and matches its published fingerprint (checked once)."""
    path = model_path()
    if not path.exists():
        raise FileNotFoundError(f"the RMVPE pitch model isn't downloaded ({path})")
    st = path.stat()
    key = (str(path), st.st_size, int(st.st_mtime))
    if key in _verified:
        return
    if st.st_size != SPEC["size"] or _sha256(path) != SPEC["sha256"]:
        raise RuntimeError(f"{path.name} doesn't match its published fingerprint; delete it to download it again")
    _verified.add(key)


def download(progress: Callable[[float], None] | None = None,
             cancelled: Callable[[], bool] | None = None, timeout: float = 60.0) -> Path:
    """Fetch the checkpoint (181 MB) into the models folder, verified before it's used."""
    import urllib.request

    dest = model_path()
    if is_downloaded():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    req = urllib.request.Request(SPEC["url"], headers={"User-Agent": "Pitchline"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as fh:
            total = int(resp.headers.get("Content-Length") or SPEC["size"])
            got = 0
            while True:
                if cancelled and cancelled():
                    from .errors import Cancelled
                    raise Cancelled()
                block = resp.read(1 << 20)
                if not block:
                    break
                fh.write(block)
                h.update(block)
                got += len(block)
                if progress:
                    progress(min(1.0, got / max(1, total)))
        if h.hexdigest() != SPEC["sha256"]:
            raise RuntimeError("the RMVPE pitch model download was damaged; try again")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    st = dest.stat()
    _verified.add((str(dest), st.st_size, int(st.st_mtime)))
    return dest


# ---------------------------------------------------------------------------------------------
# The network (same module names as RVC's, so the checkpoint's keys load as they are)

def _build():
    import torch
    from torch import nn

    class ConvBlockRes(nn.Module):
        def __init__(self, cin, cout, momentum=0.01):
            super().__init__()
            self.conv = nn.Sequential(
                nn.Conv2d(cin, cout, (3, 3), (1, 1), (1, 1), bias=False),
                nn.BatchNorm2d(cout, momentum=momentum), nn.ReLU(),
                nn.Conv2d(cout, cout, (3, 3), (1, 1), (1, 1), bias=False),
                nn.BatchNorm2d(cout, momentum=momentum), nn.ReLU())
            self.is_shortcut = cin != cout
            if self.is_shortcut:
                self.shortcut = nn.Conv2d(cin, cout, (1, 1))

        def forward(self, x):
            return self.conv(x) + (self.shortcut(x) if self.is_shortcut else x)

    class ResEncoderBlock(nn.Module):
        def __init__(self, cin, cout, kernel_size, n_blocks=1, momentum=0.01):
            super().__init__()
            self.n_blocks = n_blocks
            self.conv = nn.ModuleList([ConvBlockRes(cin, cout, momentum)]
                                      + [ConvBlockRes(cout, cout, momentum) for _ in range(n_blocks - 1)])
            self.kernel_size = kernel_size
            if kernel_size is not None:
                self.pool = nn.AvgPool2d(kernel_size=kernel_size)

        def forward(self, x):
            for c in self.conv:
                x = c(x)
            return (x, self.pool(x)) if self.kernel_size is not None else x

    class Encoder(nn.Module):
        def __init__(self, cin, in_size, n_encoders, kernel_size, n_blocks, cout=16, momentum=0.01):
            super().__init__()
            self.n_encoders = n_encoders
            self.bn = nn.BatchNorm2d(cin, momentum=momentum)
            self.layers = nn.ModuleList()
            for _ in range(n_encoders):
                self.layers.append(ResEncoderBlock(cin, cout, kernel_size, n_blocks, momentum=momentum))
                cin, cout, in_size = cout, cout * 2, in_size // 2
            self.out_size, self.out_channel = in_size, cout

        def forward(self, x):
            skips = []
            x = self.bn(x)
            for layer in self.layers:
                s, x = layer(x)
                skips.append(s)
            return x, skips

    class Intermediate(nn.Module):
        def __init__(self, cin, cout, n_inters, n_blocks, momentum=0.01):
            super().__init__()
            self.layers = nn.ModuleList([ResEncoderBlock(cin, cout, None, n_blocks, momentum)]
                                        + [ResEncoderBlock(cout, cout, None, n_blocks, momentum)
                                           for _ in range(n_inters - 1)])

        def forward(self, x):
            for layer in self.layers:
                x = layer(x)
            return x

    class ResDecoderBlock(nn.Module):
        def __init__(self, cin, cout, stride, n_blocks=1, momentum=0.01):
            super().__init__()
            out_padding = (0, 1) if stride == (1, 2) else (1, 1)
            self.conv1 = nn.Sequential(
                nn.ConvTranspose2d(cin, cout, (3, 3), stride, (1, 1), output_padding=out_padding, bias=False),
                nn.BatchNorm2d(cout, momentum=momentum), nn.ReLU())
            self.conv2 = nn.ModuleList([ConvBlockRes(cout * 2, cout, momentum)]
                                       + [ConvBlockRes(cout, cout, momentum) for _ in range(n_blocks - 1)])

        def forward(self, x, skip):
            x = torch.cat((self.conv1(x), skip), dim=1)
            for c in self.conv2:
                x = c(x)
            return x

    class Decoder(nn.Module):
        def __init__(self, cin, n_decoders, stride, n_blocks, momentum=0.01):
            super().__init__()
            self.layers = nn.ModuleList()
            for _ in range(n_decoders):
                self.layers.append(ResDecoderBlock(cin, cin // 2, stride, n_blocks, momentum))
                cin //= 2

        def forward(self, x, skips):
            for i, layer in enumerate(self.layers):
                x = layer(x, skips[-1 - i])
            return x

    class DeepUnet(nn.Module):
        def __init__(self, kernel_size, n_blocks, en_de_layers=5, inter_layers=4, cin=1, en_out=16):
            super().__init__()
            self.encoder = Encoder(cin, 128, en_de_layers, kernel_size, n_blocks, en_out)
            self.intermediate = Intermediate(self.encoder.out_channel // 2, self.encoder.out_channel,
                                             inter_layers, n_blocks)
            self.decoder = Decoder(self.encoder.out_channel, en_de_layers, kernel_size, n_blocks)

        def forward(self, x):
            x, skips = self.encoder(x)
            return self.decoder(self.intermediate(x), skips)

    class BiGRU(nn.Module):
        def __init__(self, n_in, n_hidden, n_layers):
            super().__init__()
            self.gru = nn.GRU(n_in, n_hidden, num_layers=n_layers, batch_first=True, bidirectional=True)

        def forward(self, x):
            return self.gru(x)[0]

    class E2E(nn.Module):
        def __init__(self, n_blocks=4, n_gru=1, kernel_size=(2, 2), en_de_layers=5, inter_layers=4,
                     cin=1, en_out=16):
            super().__init__()
            self.unet = DeepUnet(kernel_size, n_blocks, en_de_layers, inter_layers, cin, en_out)
            self.cnn = nn.Conv2d(en_out, 3, (3, 3), padding=(1, 1))
            self.fc = nn.Sequential(BiGRU(3 * 128, 256, n_gru), nn.Linear(512, BINS), nn.Dropout(0.25),
                                    nn.Sigmoid())

        def forward(self, mel):  # (B, 128, T) log-mel -> (B, T, 360) salience
            x = mel.transpose(-1, -2).unsqueeze(1)
            x = self.cnn(self.unet(x)).transpose(1, 2).flatten(-2)
            return self.fc(x)

    return E2E()


def load(device: str = "cpu"):
    """The network on `device` (cached)."""
    import torch

    with _lock:
        net = _nets.get(device)
        if net is None:
            verify()
            state = torch.load(model_path(), map_location="cpu", weights_only=True)
            net = _build()
            net.load_state_dict(state)
            net.eval().to(device)
            _nets[device] = net
        return net


# ---------------------------------------------------------------------------------------------
# Features and inference

def _mel_filters(sr: int = SR, n_fft: int = 1024, n_mels: int = 128, fmin: float = 30.0,
                 fmax: float = 8000.0) -> np.ndarray:
    """Triangular mel filters on the HTK mel scale with Slaney area normalisation: what RVC gets from
    librosa.filters.mel(htk=True), written out so the features don't depend on the librosa version."""
    freqs = np.linspace(0.0, sr / 2.0, n_fft // 2 + 1)
    mel = np.linspace(2595.0 * np.log10(1.0 + fmin / 700.0), 2595.0 * np.log10(1.0 + fmax / 700.0), n_mels + 2)
    hz = 700.0 * (10.0 ** (mel / 2595.0) - 1.0)
    fdiff = np.diff(hz)
    ramps = hz[:, None] - freqs[None, :]
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    w = np.maximum(0.0, np.minimum(lower, upper))
    w *= (2.0 / (hz[2:n_mels + 2] - hz[:n_mels]))[:, None]
    return w.astype(np.float32)


def log_mel(x16: np.ndarray) -> np.ndarray:
    """(128, T) log-mel spectrogram of 16 kHz mono audio; frame k centred on sample k * 160."""
    import torch

    audio = torch.from_numpy(np.ascontiguousarray(x16, dtype=np.float32))
    spec = torch.stft(audio, n_fft=1024, hop_length=HOP, win_length=1024, window=torch.hann_window(1024),
                      center=True, pad_mode="reflect", return_complex=True).abs()
    mel = torch.from_numpy(_mel_filters()) @ spec
    return torch.log(torch.clamp(mel, min=1e-5)).numpy()


def salience(audio: np.ndarray, sr: int, device: str = "cpu", progress: Callable[[float], None] | None = None,
             chunk: int = 4096, context: int = 192) -> np.ndarray:
    """(T, 360) pitch salience (0..1) of mono or (channels, n) audio, one row per 10 ms.

    Long audio runs in chunks of `chunk` frames with `context` frames of overlap on each side (the
    overlap is dropped), so memory stays bounded and the result matches a single pass closely.
    """
    import torch

    mono = audio.mean(axis=0) if audio.ndim == 2 else audio
    if sr != SR:
        import soxr
        mono = soxr.resample(np.asarray(mono, dtype=np.float32), sr, SR)
    mel = log_mel(np.asarray(mono, dtype=np.float32))
    n = mel.shape[1]
    net = load(device)
    out = np.zeros((n, BINS), dtype=np.float32)
    with torch.no_grad():
        for a in range(0, n, chunk):
            b = min(n, a + chunk)
            lo, hi = max(0, a - context), min(n, b + context)
            seg = torch.from_numpy(mel[:, lo:hi]).to(device)[None]
            pad = (-seg.shape[-1]) % 32  # five 2x poolings: the length must divide by 32
            if pad:
                seg = torch.nn.functional.pad(seg, (0, pad), mode="reflect" if seg.shape[-1] > pad else "replicate")
            sal = net(seg)[0, : hi - lo].float().cpu().numpy()
            out[a:b] = sal[a - lo: b - lo]
            if progress:
                progress(b / n)
    return out


def bins_to_hz(cents_bins) -> np.ndarray:
    """Fractional bin index -> Hz on the CREPE/RMVPE grid."""
    return 10.0 * 2.0 ** ((CENTS0 + 20.0 * np.asarray(cents_bins, dtype=np.float64)) / 1200.0)


def local_average(sal: np.ndarray, center: np.ndarray | None = None, width: int = 4) -> np.ndarray:
    """Sub-bin pitch (fractional bin index) as the salience-weighted mean of the 2*width+1 bins
    around `center` (default: the peak). Works for CREPE salience too."""
    T = sal.shape[0]
    if center is None:
        center = np.argmax(sal, axis=1)
    idx = np.clip(center[:, None] + np.arange(-width, width + 1)[None, :], 0, BINS - 1)
    w = sal[np.arange(T)[:, None], idx]
    return (w * idx).sum(axis=1) / np.maximum(w.sum(axis=1), 1e-9)


def pitch(audio: np.ndarray, sr: int, device: str = "cpu", progress: Callable[[float], None] | None = None,
          threshold: float = THRESHOLD) -> tuple[np.ndarray, np.ndarray]:
    """Pitch of the singing in `audio` (mono or (channels, n), any sample rate).

    Returns (hz, confidence) per 10 ms frame, frame k centred on k * 10 ms: hz is 0 where the peak
    salience is below `threshold` (no singing), confidence is the peak salience (0..1). Runs on CPU if
    `device` fails.
    """
    try:
        sal = salience(audio, sr, device, progress)
    except Exception:  # noqa: BLE001 - a GPU path can fail; CPU always works
        if device == "cpu":
            raise
        log.warning("RMVPE on %s failed; retrying on CPU", device, exc_info=True)
        sal = salience(audio, sr, "cpu", progress)
    conf = sal.max(axis=1)
    hz = bins_to_hz(local_average(sal))
    hz[conf < threshold] = 0.0
    return hz, conf.astype(np.float64)
