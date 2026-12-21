"""RoFormer vocal separation: Band-Split RoFormer and Mel-Band RoFormer, inference only.

These are the current open state of the art for vocals (about 2 dB SDR above Hybrid Transformer
Demucs on the Multisong benchmark), so the vocal stem has less instrument bleed and the backing
track less leftover singing.

The networks are the published ones (Lu et al. 2023, "Music Source Separation with Band-Split
RoPE Transformer"; Wang et al. 2023, "Mel-Band RoFormer for Music Source Separation"). The code is
adapted from ZFTurbo's Music-Source-Separation-Training (MIT License, Copyright (c) 2024 Roman
Solovyev), itself built on Phil Wang's BS-RoFormer (MIT License). Changes: inference only (no
training losses or checkpointing), the rotary position embedding is written out here so Pitchline
needs no extra packages, and complex-valued steps use real arithmetic so they run on Apple GPUs.

Weights are loaded with torch.load(weights_only=True), which reads tensors and never runs code,
and are checked against a SHA-256 fingerprint first.
"""

from __future__ import annotations

import hashlib
import logging
from functools import partial
from pathlib import Path
from typing import Callable

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

log = logging.getLogger(__name__)

SR = 44100

_BS_BANDS = (2,) * 24 + (4,) * 12 + (12,) * 8 + (24,) * 8 + (48,) * 8 + (128, 129)

# Supported checkpoints. `target` is what the network outputs: "vocals" (everything sung) or
# "lead" (the lead singer only; the rest of the vocals stay with the backing).
SPECS: dict[str, dict] = {
    "mel_roformer_kim": {
        "label": "Mel-Band RoFormer (Kim)",
        "arch": "mel",
        "file": "MelBandRoformer_kim.ckpt",
        "url": "https://huggingface.co/KimberleyJSN/melbandroformer/resolve/main/MelBandRoformer.ckpt",
        "sha256": "87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e",
        "size": 913106900,
        "target": "vocals",
        "params": dict(dim=384, depth=6, stereo=True, num_stems=1, time_transformer_depth=1,
                       freq_transformer_depth=1, num_bands=60, dim_head=64, heads=8,
                       stft_n_fft=2048, stft_hop_length=441, stft_win_length=2048,
                       mask_estimator_depth=2),
        "chunk": 352800,
        "overlap": 2,
    },
    "mel_roformer_karaoke": {
        "label": "Mel-Band RoFormer Karaoke (aufr33 & viperx)",
        "arch": "mel",
        "file": "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt",
        "sha256": "1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813",
        "size": 913096801,
        "target": "lead",
        "params": dict(dim=384, depth=6, stereo=True, num_stems=1, time_transformer_depth=1,
                       freq_transformer_depth=1, num_bands=60, dim_head=64, heads=8,
                       stft_n_fft=2048, stft_hop_length=441, stft_win_length=2048,
                       mask_estimator_depth=2),
        "chunk": 352800,
        "overlap": 2,
    },
    "bs_roformer_viperx": {
        "label": "BS-RoFormer (viperx)",
        "arch": "bs",
        "file": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "sha256": "5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa",
        "size": 639331213,
        "target": "vocals",
        "params": dict(dim=512, depth=12, stereo=True, num_stems=1, time_transformer_depth=1,
                       freq_transformer_depth=1, freqs_per_bands=_BS_BANDS, dim_head=64, heads=8,
                       stft_n_fft=2048, stft_hop_length=441, stft_win_length=2048,
                       mask_estimator_depth=2),
        "chunk": 352800,
        "overlap": 2,
    },
}

_models_dir: Path | None = None
_verified: set[tuple[str, int, int]] = set()  # (path, size, mtime) already fingerprint-checked


def configure(models_dir) -> None:
    """Where checkpoints live (the app's data folder, models/roformer)."""
    global _models_dir
    _models_dir = Path(models_dir)


def model_path(name: str) -> Path:
    if _models_dir is None:
        raise RuntimeError("roformer.configure() was not called")
    return _models_dir / SPECS[name]["file"]


def is_downloaded(name: str) -> bool:
    try:
        p = model_path(name)
        return p.exists() and p.stat().st_size == SPECS[name]["size"]
    except (KeyError, RuntimeError, OSError):
        return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify(name: str) -> None:
    """Raise unless the checkpoint is present and matches its published fingerprint (checked once)."""
    spec = SPECS[name]
    path = model_path(name)
    if not path.exists():
        raise FileNotFoundError(f"{spec['label']} isn't downloaded ({path.name})")
    st = path.stat()
    key = (str(path), st.st_size, int(st.st_mtime))
    if key in _verified:
        return
    if st.st_size != spec["size"] or _sha256(path) != spec["sha256"]:
        raise RuntimeError(f"{path.name} doesn't match its published fingerprint; delete it to download it again")
    _verified.add(key)


def download(name: str, progress: Callable[[float], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> Path:
    """Fetch a checkpoint into the models folder, verified against its fingerprint before use."""
    import urllib.request

    from .errors import Cancelled

    spec = SPECS[name]
    dest = model_path(name)
    if is_downloaded(name):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    req = urllib.request.Request(spec["url"], headers={"User-Agent": "Pitchline"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as fh:
            total = int(resp.headers.get("Content-Length") or spec["size"])
            got = 0
            while True:
                if cancelled and cancelled():
                    raise Cancelled()
                block = resp.read(1 << 20)
                if not block:
                    break
                fh.write(block)
                h.update(block)
                got += len(block)
                if progress:
                    progress(min(1.0, got / max(1, total)))
        if h.hexdigest() != spec["sha256"]:
            raise RuntimeError(f"The {spec['label']} download was damaged; try again")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    st = dest.stat()
    _verified.add((str(dest), st.st_size, int(st.st_mtime)))
    return dest


# ---------------------------------------------------------------------------------------------
# Building blocks


class RMSNorm(nn.Module):
    def __init__(self, dim):
        super().__init__()
        self.scale = dim ** 0.5
        self.gamma = nn.Parameter(torch.ones(dim))

    def forward(self, x):
        return F.normalize(x, dim=-1) * self.scale * self.gamma


class RotaryEmbedding(nn.Module):
    """Rotary position embedding, interleaved pairs (same weights and maths as rotary-embedding-torch)."""

    def __init__(self, dim, theta=10000):
        super().__init__()
        freqs = 1.0 / (theta ** (torch.arange(0, dim, 2)[: dim // 2].float() / dim))
        self.freqs = nn.Parameter(freqs, requires_grad=False)
        self._cache: dict = {}

    def rotate_queries_or_keys(self, t):
        n = t.shape[-2]
        key = (n, t.device, t.dtype)
        cs = self._cache.get(key)
        if cs is None:
            pos = torch.arange(n, device=t.device, dtype=torch.float32)
            f = torch.outer(pos, self.freqs.to(device=t.device, dtype=torch.float32)).repeat_interleave(2, dim=-1)
            cs = (f.cos().to(t.dtype), f.sin().to(t.dtype))
            self._cache[key] = cs
        cos, sin = cs
        return t * cos + _rotate_half(t) * sin


def _rotate_half(x):
    x = x.unflatten(-1, (-1, 2))
    x1, x2 = x.unbind(dim=-1)
    return torch.stack((-x2, x1), dim=-1).flatten(-2)


class FeedForward(nn.Module):
    def __init__(self, dim, mult=4):
        super().__init__()
        inner = int(dim * mult)
        self.net = nn.Sequential(RMSNorm(dim), nn.Linear(dim, inner), nn.GELU(), nn.Dropout(0.0),
                                 nn.Linear(inner, dim), nn.Dropout(0.0))

    def forward(self, x):
        return self.net(x)


class Attention(nn.Module):
    def __init__(self, dim, heads=8, dim_head=64, rotary_embed=None):
        super().__init__()
        self.heads = heads
        inner = heads * dim_head
        self.rotary_embed = rotary_embed
        self.norm = RMSNorm(dim)
        self.to_qkv = nn.Linear(dim, inner * 3, bias=False)
        self.to_gates = nn.Linear(dim, heads)
        self.to_out = nn.Sequential(nn.Linear(inner, dim, bias=False), nn.Dropout(0.0))

    def forward(self, x):
        x = self.norm(x)
        b, n, _ = x.shape
        q, k, v = self.to_qkv(x).view(b, n, 3, self.heads, -1).permute(2, 0, 3, 1, 4)
        if self.rotary_embed is not None:
            q = self.rotary_embed.rotate_queries_or_keys(q)
            k = self.rotary_embed.rotate_queries_or_keys(k)
        out = F.scaled_dot_product_attention(q, k, v)
        out = out * self.to_gates(x).permute(0, 2, 1).unsqueeze(-1).sigmoid()
        return self.to_out(out.permute(0, 2, 1, 3).reshape(b, n, -1))


class LinearAttention(nn.Module):
    """Linear attention (El-Nouby et al. 2021), used by some checkpoints between the axial layers."""

    def __init__(self, dim, dim_head=32, heads=8, scale=8):
        super().__init__()
        inner = dim_head * heads
        self.heads = heads
        self.scale = scale
        self.norm = RMSNorm(dim)
        self.to_qkv = nn.Sequential(nn.Linear(dim, inner * 3, bias=False))
        self.temperature = nn.Parameter(torch.ones(heads, 1, 1))
        self.to_out = nn.Sequential(nn.Identity(), nn.Linear(inner, dim, bias=False))

    def forward(self, x):
        x = self.norm(x)
        b, n, _ = x.shape
        q, k, v = self.to_qkv(x).view(b, n, 3, self.heads, -1).permute(2, 0, 3, 4, 1)  # b h d n
        q, k = F.normalize(q, dim=-1), F.normalize(k, dim=-1)
        q = q * self.temperature.exp()
        q = q * (self.scale / q.shape[-1] ** -0.5)
        out = F.scaled_dot_product_attention(q, k, v)  # b h d n
        return self.to_out(out.permute(0, 3, 1, 2).reshape(b, n, -1))


class Transformer(nn.Module):
    def __init__(self, *, dim, depth, dim_head=64, heads=8, ff_mult=4, norm_output=True,
                 rotary_embed=None, linear_attn=False):
        super().__init__()
        self.layers = nn.ModuleList([])
        for _ in range(depth):
            attn = (LinearAttention(dim=dim, dim_head=dim_head, heads=heads) if linear_attn
                    else Attention(dim=dim, dim_head=dim_head, heads=heads, rotary_embed=rotary_embed))
            self.layers.append(nn.ModuleList([attn, FeedForward(dim=dim, mult=ff_mult)]))
        self.norm = RMSNorm(dim) if norm_output else nn.Identity()

    def forward(self, x):
        for attn, ff in self.layers:
            x = attn(x) + x
            x = ff(x) + x
        return self.norm(x)


class BandSplit(nn.Module):
    def __init__(self, dim, dim_inputs):
        super().__init__()
        self.dim_inputs = tuple(dim_inputs)
        self.to_features = nn.ModuleList([nn.Sequential(RMSNorm(d), nn.Linear(d, dim)) for d in self.dim_inputs])

    def forward(self, x):
        return torch.stack([f(part) for part, f in zip(x.split(self.dim_inputs, dim=-1), self.to_features)], dim=-2)


def _mlp(dim_in, dim_out, dim_hidden, hidden_layers):
    dims = (dim_in, *((dim_hidden,) * hidden_layers), dim_out)
    net = []
    for i, (a, b) in enumerate(zip(dims[:-1], dims[1:])):
        net.append(nn.Linear(a, b))
        if i < len(dims) - 2:
            net.append(nn.Tanh())
    return nn.Sequential(*net)


class MaskEstimator(nn.Module):
    def __init__(self, dim, dim_inputs, hidden_layers, mlp_expansion_factor=4):
        super().__init__()
        self.to_freqs = nn.ModuleList([
            nn.Sequential(_mlp(dim, d * 2, dim * mlp_expansion_factor, hidden_layers), nn.GLU(dim=-1))
            for d in dim_inputs])

    def forward(self, x):
        return torch.cat([mlp(band) for band, mlp in zip(x.unbind(dim=-2), self.to_freqs)], dim=-1)


def _stft(x, window, **kw):
    try:
        return torch.view_as_real(torch.stft(x, window=window, return_complex=True, **kw))
    except (RuntimeError, NotImplementedError):  # some GPU backends lack FFTs: do it on the CPU
        return torch.view_as_real(torch.stft(x.cpu(), window=window.cpu(), return_complex=True, **kw)).to(x.device)


def _istft(spec_ri, window, length, **kw):
    try:
        return torch.istft(torch.view_as_complex(spec_ri.contiguous()), window=window, length=length, **kw)
    except (RuntimeError, NotImplementedError):
        return torch.istft(torch.view_as_complex(spec_ri.cpu().contiguous()), window=window.cpu(),
                           length=length, **kw).to(spec_ri.device)


def _cmul(a, b):
    """Complex multiply of (..., 2) real/imaginary tensors."""
    ar, ai = a.unbind(-1)
    br, bi = b.unbind(-1)
    return torch.stack((ar * br - ai * bi, ar * bi + ai * br), dim=-1)


class _RoformerBase(nn.Module):
    def _build_layers(self, dim, depth, dim_head, heads, time_depth, freq_depth, linear_depth, norm_output):
        kw = dict(dim=dim, heads=heads, dim_head=dim_head, norm_output=norm_output)
        time_rot, freq_rot = RotaryEmbedding(dim_head), RotaryEmbedding(dim_head)
        self.layers = nn.ModuleList([])
        for _ in range(depth):
            mods = []
            if linear_depth > 0:
                mods.append(Transformer(depth=linear_depth, linear_attn=True, **kw))
            mods.append(Transformer(depth=time_depth, rotary_embed=time_rot, **kw))
            mods.append(Transformer(depth=freq_depth, rotary_embed=freq_rot, **kw))
            self.layers.append(nn.ModuleList(mods))

    def _axial(self, x):
        for block in self.layers:
            if len(block) == 3:
                lin, time_t, freq_t = block
                b, t, f, d = x.shape
                x = lin(x.reshape(b, t * f, d)).reshape(b, t, f, d)
            else:
                time_t, freq_t = block
            b, t, f, d = x.shape
            x = time_t(x.permute(0, 2, 1, 3).reshape(b * f, t, d)).reshape(b, f, t, d).permute(0, 2, 1, 3)
            x = freq_t(x.reshape(b * t, f, d)).reshape(b, t, f, d)
        return x

    def _spec(self, audio):
        """(b, s, n) audio -> (b, f*s, t, 2) spectrogram, stereo interleaved into frequency."""
        b, s, n = audio.shape
        window = self.stft_window_fn(device=audio.device)
        spec = _stft(audio.reshape(b * s, n), window, **self.stft_kwargs)  # (b*s, f, t, 2)
        _, f, t, _ = spec.shape
        spec = spec.reshape(b, s, f, t, 2).permute(0, 2, 1, 3, 4).reshape(b, f * s, t, 2)
        return spec, window

    def _wave(self, spec, window, length):
        """(b, n, f*s, t, 2) masked spectrogram -> (b, n, s, length) audio."""
        b, n, fs, t, _ = spec.shape
        s = self.audio_channels
        spec = spec.reshape(b, n, fs // s, s, t, 2).permute(0, 1, 3, 2, 4, 5).reshape(b * n * s, fs // s, t, 2)
        if self.zero_dc:
            spec = spec.clone()
            spec[:, 0] = 0.0
        audio = _istft(spec, window, length, **self.stft_kwargs)
        return audio.reshape(b, n, s, -1)


class BSRoformer(_RoformerBase):
    def __init__(self, dim, *, depth, stereo=False, num_stems=1, time_transformer_depth=2,
                 freq_transformer_depth=2, linear_transformer_depth=0, freqs_per_bands=_BS_BANDS,
                 dim_head=64, heads=8, stft_n_fft=2048, stft_hop_length=512, stft_win_length=2048,
                 stft_normalized=False, zero_dc=True, mask_estimator_depth=2, mlp_expansion_factor=4):
        super().__init__()
        self.audio_channels = 2 if stereo else 1
        self._build_layers(dim, depth, dim_head, heads, time_transformer_depth, freq_transformer_depth,
                           linear_transformer_depth, norm_output=False)
        self.final_norm = RMSNorm(dim)
        self.stft_kwargs = dict(n_fft=stft_n_fft, hop_length=stft_hop_length, win_length=stft_win_length,
                                normalized=stft_normalized)
        self.stft_window_fn = partial(torch.hann_window, stft_win_length)
        assert sum(freqs_per_bands) == stft_n_fft // 2 + 1
        dims = tuple(2 * f * self.audio_channels for f in freqs_per_bands)
        self.band_split = BandSplit(dim, dims)
        # bs: an MLP of `depth` layers has depth - 1 hidden layers
        self.mask_estimators = nn.ModuleList([
            MaskEstimator(dim, dims, mask_estimator_depth - 1, mlp_expansion_factor) for _ in range(num_stems)])
        self.zero_dc = zero_dc

    def forward(self, audio):
        """(b, s, n) audio -> (b, stems, s, n) separated audio."""
        spec, window = self._spec(audio)
        b, fs, t, _ = spec.shape
        x = self.band_split(spec.permute(0, 2, 1, 3).reshape(b, t, fs * 2))
        x = self.final_norm(self._axial(x))
        mask = torch.stack([fn(x) for fn in self.mask_estimators], dim=1)  # (b, n, t, fs*2)
        mask = mask.reshape(b, mask.shape[1], t, fs, 2).permute(0, 1, 3, 2, 4)
        return self._wave(_cmul(spec.unsqueeze(1), mask), window, audio.shape[-1])


class MelBandRoformer(_RoformerBase):
    def __init__(self, dim, *, depth, stereo=False, num_stems=1, time_transformer_depth=2,
                 freq_transformer_depth=2, linear_transformer_depth=0, num_bands=60, dim_head=64,
                 heads=8, sample_rate=SR, stft_n_fft=2048, stft_hop_length=512, stft_win_length=2048,
                 stft_normalized=False, zero_dc=True, mask_estimator_depth=1, mlp_expansion_factor=4):
        super().__init__()
        from librosa import filters

        self.audio_channels = 2 if stereo else 1
        self._build_layers(dim, depth, dim_head, heads, time_transformer_depth, freq_transformer_depth,
                           linear_transformer_depth, norm_output=True)
        self.stft_kwargs = dict(n_fft=stft_n_fft, hop_length=stft_hop_length, win_length=stft_win_length,
                                normalized=stft_normalized)
        self.stft_window_fn = partial(torch.hann_window, stft_win_length)
        freqs = stft_n_fft // 2 + 1
        mel = torch.from_numpy(filters.mel(sr=sample_rate, n_fft=stft_n_fft, n_mels=num_bands))
        mel[0][0] = 1.0  # the first and last bins aren't covered by librosa's bank; force them in
        mel[-1, -1] = 1.0
        freqs_per_band = mel > 0
        assert freqs_per_band.any(dim=0).all(), "all frequencies need to be covered by the bands"
        freq_indices = torch.arange(freqs).expand(num_bands, freqs)[freqs_per_band]
        if stereo:
            freq_indices = (freq_indices.unsqueeze(-1) * 2 + torch.arange(2)).reshape(-1)
        self.register_buffer("freq_indices", freq_indices, persistent=False)
        self.register_buffer("num_bands_per_freq", freqs_per_band.sum(dim=0), persistent=False)
        num_freqs_per_band = freqs_per_band.sum(dim=1)
        dims = tuple(2 * int(f) * self.audio_channels for f in num_freqs_per_band.tolist())
        self.band_split = BandSplit(dim, dims)
        # mel: an MLP of `depth` has `depth` hidden layers
        self.mask_estimators = nn.ModuleList([
            MaskEstimator(dim, dims, mask_estimator_depth, mlp_expansion_factor) for _ in range(num_stems)])
        self.zero_dc = zero_dc

    def forward(self, audio):
        """(b, s, n) audio -> (b, stems, s, n) separated audio."""
        spec, window = self._spec(audio)  # (b, F, t, 2), F = freqs * channels
        b, fs, t, _ = spec.shape
        x = spec[:, self.freq_indices]  # (b, sel, t, 2): every band's bins, overlapping
        x = self.band_split(x.permute(0, 2, 1, 3).reshape(b, t, -1))
        x = self._axial(x)
        masks = torch.stack([fn(x) for fn in self.mask_estimators], dim=1)  # (b, n, t, sel*2)
        n = masks.shape[1]
        masks = masks.reshape(b, n, t, -1, 2).permute(0, 1, 3, 2, 4)  # (b, n, sel, t, 2)
        # Average the masks where bands overlap (real and imaginary parts separately).
        idx = self.freq_indices.view(1, 1, -1, 1, 1).expand(b, n, -1, t, 2)
        summed = torch.zeros(b, n, fs, t, 2, device=masks.device, dtype=masks.dtype).scatter_add_(2, idx, masks)
        denom = self.num_bands_per_freq.repeat_interleave(self.audio_channels).to(masks.dtype)
        masks = summed / denom.clamp(min=1e-8).view(1, 1, -1, 1, 1)
        return self._wave(_cmul(spec.unsqueeze(1), masks), window, audio.shape[-1])


# ---------------------------------------------------------------------------------------------
# Loading and running


def load(name: str, device: str = "cpu") -> nn.Module:
    """Build the network for a supported checkpoint and load its weights (tensors only)."""
    spec = SPECS[name]
    path = model_path(name)
    verify(name)
    net = (BSRoformer if spec["arch"] == "bs" else MelBandRoformer)(**spec["params"])
    state = torch.load(path, map_location="cpu", weights_only=True)
    if isinstance(state, dict) and isinstance(state.get("state_dict"), dict):
        state = state["state_dict"]
    state = {k.removeprefix("module."): v for k, v in state.items()}
    net.load_state_dict(state, strict=True)
    return net.eval().to(device)


def _window(size: int, fade: int, fade_in: bool, fade_out: bool) -> torch.Tensor:
    w = torch.ones(size)
    if fade_in:
        w[:fade] = torch.linspace(0, 1, fade)
    if fade_out:
        w[-fade:] = torch.linspace(1, 0, fade)
    return w


def separate(net: nn.Module, mix: np.ndarray, name: str, device: str, batch_size: int = 2,
             progress: Callable[[float], None] | None = None) -> np.ndarray:
    """Run a loaded network over a (2, n) float32 mix at 44.1 kHz in overlapping chunks.

    Returns the network's first stem, (2, n) float32.
    """
    spec = SPECS[name]
    chunk, step = spec["chunk"], spec["chunk"] // spec["overlap"]
    fade = chunk // 10
    border = chunk - step
    x = torch.from_numpy(np.ascontiguousarray(mix, dtype=np.float32))
    n0 = x.shape[-1]
    padded = n0 > 2 * border
    if padded:  # reflect-pad so the first and last chunks get full context
        x = F.pad(x.unsqueeze(0), (border, border), mode="reflect").squeeze(0)
    n = x.shape[-1]
    starts = list(range(0, n, step))
    while len(starts) > 1 and starts[-1] + chunk - step >= n:  # last chunk is fully covered by the one before
        starts.pop()
    out = torch.zeros(2, n)
    weight = torch.zeros(n)
    done = 0
    with torch.inference_mode():
        for b0 in range(0, len(starts), batch_size):
            group = starts[b0:b0 + batch_size]
            parts = []
            for s in group:
                part = x[:, s:s + chunk]
                if part.shape[-1] < chunk:
                    mode = "reflect" if part.shape[-1] > chunk // 2 else "constant"
                    part = F.pad(part.unsqueeze(0), (0, chunk - part.shape[-1]), mode=mode).squeeze(0)
                parts.append(part)
            y = net(torch.stack(parts).to(device))[:, 0].float().cpu()  # (batch, 2, chunk)
            for j, s in enumerate(group):
                seg = min(chunk, n - s)
                w = _window(chunk, fade, fade_in=s > 0, fade_out=s + chunk < n)[:seg]
                out[:, s:s + seg] += y[j, :, :seg] * w
                weight[s:s + seg] += w
            done += len(group)
            if progress:
                progress(done / len(starts))
    est = (out / weight.clamp(min=1e-8)).numpy()
    if padded:
        est = est[:, border:border + n0]
    return np.nan_to_num(est, copy=False).astype(np.float32)
