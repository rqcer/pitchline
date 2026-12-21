"""Whisper speech recognition, inference only: the words sung in a vocal track, with their times.

Whisper (Radford et al. 2022, "Robust Speech Recognition via Large-Scale Weak Supervision") is
OpenAI's encoder-decoder recogniser, trained on 680,000 hours of web audio, much of it noisy. On the
separated vocals of fast, densely worded songs it hears far more of the lyric words than macOS's
on-device recogniser, so align.py gets anchors in lines that recogniser missed.

The network, the log-mel front end, the decoding rules (timestamp pairs, suppressed tokens,
temperature fallback) and word timing (cross-attention of the alignment heads, median filter, DTW)
are adapted from github.com/openai/whisper, release v20250625 (MIT License, Copyright (c) 2022
OpenAI). Changes: inference only and greedy; no tiktoken (the vocabulary file is read here and
decoded in pure Python); no numba (the DTW runs along anti-diagonals in numpy); nothing is
conditioned on the previous window's text, so one misheard window can't feed the next.

The weights are the official large-v3-turbo checkpoint (1.6 GB, MIT), checked against the SHA-256
in its URL, loaded with torch.load(weights_only=True) (tensors only, never code).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import logging
import threading
import zlib
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

VERSION = 1
SR = 16000
N_FFT, HOP = 400, 160          # 25 ms windows every 10 ms
WINDOW = 3000                  # mel frames the model reads at once (30 s)
STEP = 0.02                    # one encoder frame = one timestamp token
MODEL = {
    "label": "Whisper large-v3-turbo (OpenAI; MIT)",
    "file": "whisper/large-v3-turbo.pt",
    "url": "https://openaipublic.azureedge.net/main/whisper/models/"
           "aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a/large-v3-turbo.pt",
    "sha256": "aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a",
    "size": 1617941637,
}
VOCAB = {
    "file": "whisper/multilingual.tiktoken",
    "url": "https://raw.githubusercontent.com/openai/whisper/v20250625/whisper/assets/multilingual.tiktoken",
    "sha256": "b34b360dbb493e781e479794586d661700670d65564001f23024971d1f2fa126",
    "size": 816730,
}
# The decoder heads whose cross-attention follows the audio in time (whisper/__init__.py, turbo).
ALIGNMENT_HEADS = b"ABzY8j^C+e0{>%RARaKHP%t(lGR*)0g!tONPyhe`"
LANGUAGES = "en zh de es ru ko fr ja pt tr pl ca nl ar sv it".split()   # the start of Whisper's list
# Decoding (whisper.transcribe's defaults).
TEMPERATURES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
MAX_COMPRESSION = 4.0          # text this repetitive (a loop; whisper uses 2.4, but lyrics repeat) ...
MIN_LOGPROB = -1.0             # ... or an unsure guess: decode the window again, warmer
NO_SPEECH = 0.6                # a window this likely silent (and unsure) is skipped
MAX_TOKENS = 224

_models_dir: Path | None = None
_lock = threading.Lock()
_net: tuple[str, object] | None = None
_verified: set[tuple[str, int, int]] = set()


# ---- files -----------------------------------------------------------------------------------------

def configure(models_dir: str | Path) -> None:
    global _models_dir
    _models_dir = Path(models_dir)


def _path(spec: dict) -> Path:
    if _models_dir is None:
        from .config import Paths
        configure(Paths().models)
    return _models_dir / spec["file"]


def is_downloaded() -> bool:
    try:
        return all(_path(s).is_file() and _path(s).stat().st_size == s["size"] for s in (MODEL, VOCAB))
    except OSError:
        return False


def download(progress: Callable[[float], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> None:
    """Fetch the weights and vocabulary, each verified against its SHA-256 before it's kept."""
    from . import align
    align.download(None, cancelled, spec={**VOCAB, "dest": str(_path(VOCAB))})
    align.download(progress, cancelled, spec={**MODEL, "dest": str(_path(MODEL))})


def _verify(path: Path, spec: dict) -> None:
    st = path.stat()
    key = (str(path), st.st_size, int(st.st_mtime))
    if key in _verified:
        return
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    if st.st_size != spec["size"] or h.hexdigest() != spec["sha256"]:
        raise RuntimeError(f"{path.name} doesn't match its published fingerprint; delete it to download it again")
    _verified.add(key)


# ---- the vocabulary ----------------------------------------------------------------------------------

class Tokenizer:
    """Whisper's byte-level BPE vocabulary (tiktoken format: base64 bytes and rank per line) plus its
    special tokens, which follow the 50,257 text tokens in a fixed order."""

    def __init__(self, vocab: str | Path | list[tuple[bytes, int]], n_vocab: int):
        if isinstance(vocab, (str, Path)):
            vocab = [(base64.b64decode(tok), int(rank))
                     for tok, rank in (ln.split() for ln in Path(vocab).read_bytes().splitlines() if ln.strip())]
        self.ranks = dict(vocab)
        self.bytes = {r: b for b, r in self.ranks.items()}
        n = len(self.ranks)
        langs = n_vocab - n - 1509     # 100 for large-v3: eot, sot, languages, 6 task tokens, 1501 times
        self.eot, self.sot = n, n + 1
        self.lang0 = n + 2
        self.translate, self.transcribe, self.sot_lm, self.sot_prev, self.no_speech, self.no_timestamps = (
            n + 2 + langs + i for i in range(6))
        self.timestamp_begin = n + 8 + langs

    def language(self, code: str) -> int:
        return self.lang0 + (LANGUAGES.index(code) if code in LANGUAGES else 0)

    def decode(self, tokens) -> str:
        return b"".join(self.bytes.get(int(t), b"") for t in tokens if int(t) < self.eot).decode("utf-8", "replace")

    def encode(self, text: str) -> list[int]:
        """BPE for a short run with no letters or digits (enough for the suppressed symbols): merge the
        adjacent pair with the lowest rank until none is in the vocabulary, as tiktoken does."""
        parts = [bytes([b]) for b in text.encode("utf-8")]
        while len(parts) > 1:
            best = min(((self.ranks.get(parts[i] + parts[i + 1], 1 << 30), i) for i in range(len(parts) - 1)))
            if best[0] == 1 << 30:
                break
            i = best[1]
            parts[i:i + 2] = [parts[i] + parts[i + 1]]
        return [self.ranks[p] for p in parts]

    def suppressed(self) -> list[int]:
        """Tokens never sampled: symbols that aren't speech (music notes, brackets) and the task
        tokens (whisper's suppress_tokens="-1"), so a hum or an instrument can't become "♪"."""
        symbols = list('"#()*+/:;<=>@[\\]^_`{|}~「」『』')
        symbols += "<< >> <<< >>> -- --- -( -[ (' (\" (( )) ((( ))) [[ ]] {{ }} ♪♪ ♪♪♪".split()
        misc = list("♩♪♫♬♭♮♯")
        out = {self.encode(" -")[0], self.encode(" '")[0]}
        for s in symbols + misc:
            for toks in (self.encode(s), self.encode(" " + s)):
                if len(toks) == 1 or s in misc:
                    out.add(toks[0])
        out |= {self.translate, self.transcribe, self.sot, self.sot_prev, self.sot_lm, self.no_speech}
        return sorted(out)

    def words(self, tokens: list[int]) -> list[tuple[str, list[int]]]:
        """Group text tokens into words as whisper does for space-separated languages: a token that
        starts with a space, or is punctuation, starts a new word."""
        out: list[list] = []
        for t in tokens:
            b = self.bytes.get(t, b"")
            punct = b.strip() != b"" and all(chr(c) in _PUNCT for c in b.strip())
            if not out or b.startswith(b" ") or punct:
                out.append([b, [t]])
            else:
                out[-1][0] += b
                out[-1][1].append(t)
        return [(b.decode("utf-8", "replace").strip(), ts) for b, ts in out]


_PUNCT = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"


# ---- the network -------------------------------------------------------------------------------------

def _build(dims: dict):
    import torch
    import torch.nn.functional as F
    from torch import nn

    class LayerNorm(nn.LayerNorm):
        def forward(self, x):      # in float32 even when the network runs in float16
            return F.layer_norm(x.float(), self.normalized_shape, self.weight.float(), self.bias.float(),
                                self.eps).to(x.dtype)

    class Attention(nn.Module):
        def __init__(self, d, h):
            super().__init__()
            self.h = h
            self.query, self.key = nn.Linear(d, d), nn.Linear(d, d, bias=False)
            self.value, self.out = nn.Linear(d, d), nn.Linear(d, d)

        def split(self, x):
            b, t, d = x.shape
            return x.view(b, t, self.h, d // self.h).transpose(1, 2)

        def kv(self, x):
            return self.split(self.key(x)), self.split(self.value(x))

        def forward(self, x, kv=None, causal=False, weights=False):
            q = self.split(self.query(x))
            k, v = kv if kv is not None else self.kv(x)
            qk = None
            if weights:            # the attention logits as well: word timing reads them
                qk = (q @ k.transpose(-1, -2)).float() * q.shape[-1] ** -0.5
                if causal:
                    qk = qk + torch.full(qk.shape[-2:], float("-inf"), device=qk.device).triu(1)
                o = torch.softmax(qk, -1).to(q.dtype) @ v
            else:
                o = F.scaled_dot_product_attention(q, k, v, is_causal=causal)
            return self.out(o.transpose(1, 2).flatten(2)), qk

    class Block(nn.Module):
        def __init__(self, d, h, cross):
            super().__init__()
            self.attn, self.attn_ln = Attention(d, h), LayerNorm(d)
            self.cross_attn = Attention(d, h) if cross else None
            self.cross_attn_ln = LayerNorm(d) if cross else None
            self.mlp = nn.Sequential(nn.Linear(d, 4 * d), nn.GELU(), nn.Linear(4 * d, d))
            self.mlp_ln = LayerNorm(d)

        def forward(self, x, cross_kv=None, cache=None, i=0, weights=False):
            y = self.attn_ln(x)
            k, v = self.attn.kv(y)
            if cache is not None:  # decoder keys and values so far, one entry per block
                if cache[i] is not None:
                    k, v = torch.cat([cache[i][0], k], 2), torch.cat([cache[i][1], v], 2)
                cache[i] = (k, v)
            x = x + self.attn(y, (k, v), causal=cross_kv is not None and k.shape[2] == x.shape[1] > 1,
                              weights=weights)[0]
            qk = None
            if self.cross_attn is not None:
                a, qk = self.cross_attn(self.cross_attn_ln(x), cross_kv, weights=weights)
                x = x + a
            return x + self.mlp(self.mlp_ln(x)), qk

    class Encoder(nn.Module):
        def __init__(self, n_mels, n_ctx, d, h, n):
            super().__init__()
            self.conv1 = nn.Conv1d(n_mels, d, 3, padding=1)
            self.conv2 = nn.Conv1d(d, d, 3, stride=2, padding=1)
            self.register_buffer("positional_embedding", torch.zeros(n_ctx, d))
            self.blocks = nn.ModuleList(Block(d, h, False) for _ in range(n))
            self.ln_post = LayerNorm(d)

        def forward(self, mel):
            x = F.gelu(self.conv2(F.gelu(self.conv1(mel))))
            x = (x.transpose(1, 2) + self.positional_embedding).to(x.dtype)
            for b in self.blocks:
                x = b(x)[0]
            return self.ln_post(x)

    class Decoder(nn.Module):
        def __init__(self, n_vocab, n_ctx, d, h, n):
            super().__init__()
            self.token_embedding = nn.Embedding(n_vocab, d)
            self.positional_embedding = nn.Parameter(torch.zeros(n_ctx, d))
            self.blocks = nn.ModuleList(Block(d, h, True) for _ in range(n))
            self.ln = LayerNorm(d)

        def forward(self, tokens, cross_kv, cache=None, weights=False):
            off = cache[0][0].shape[2] if cache and cache[0] is not None else 0
            x = self.token_embedding(tokens) + self.positional_embedding[off:off + tokens.shape[1]]
            qks = []
            for i, b in enumerate(self.blocks):
                x, qk = b(x, cross_kv[i], cache, i, weights)
                qks.append(qk)
            x = self.ln(x)
            return (x @ self.token_embedding.weight.to(x.dtype).T).float(), qks

    class Whisper(nn.Module):
        def __init__(self, d):
            super().__init__()
            self.encoder = Encoder(d["n_mels"], d["n_audio_ctx"], d["n_audio_state"], d["n_audio_head"],
                                   d["n_audio_layer"])
            self.decoder = Decoder(d["n_vocab"], d["n_text_ctx"], d["n_text_state"], d["n_text_head"],
                                   d["n_text_layer"])

    return Whisper(dims)


class _Model:
    def __init__(self, net, dims: dict, tok: Tokenizer, device: str, dtype):
        self.net, self.dims, self.tok, self.device, self.dtype = net, dims, tok, device, dtype
        heads = np.frombuffer(gzip.decompress(base64.b85decode(ALIGNMENT_HEADS)), dtype=bool)
        self.heads = np.argwhere(heads.reshape(dims["n_text_layer"], dims["n_text_head"])).tolist()
        self.suppress = np.array(tok.suppressed() + [tok.no_timestamps])
        self.blank = tok.encode(" ")[0]


def load(device: str = "auto", cancelled: Callable[[], bool] | None = None) -> _Model:
    global _net
    from .separation import pick_device
    dev = pick_device(device)
    with _lock:
        if _net is not None and _net[0] == dev:
            return _net[1]
        import torch
        if not is_downloaded():
            download(cancelled=cancelled)   # a job cancelled during the 1.6 GB download stops at once
        for spec in (MODEL, VOCAB):
            _verify(_path(spec), spec)
        ck = torch.load(_path(MODEL), map_location="cpu", weights_only=True)
        dims = dict(ck["dims"])
        net = _build(dims)
        net.load_state_dict(ck["model_state_dict"])
        # float16 on the GPU (as whisper runs on CUDA), float32 on the CPU
        dtype = torch.float16 if dev in ("mps", "cuda") else torch.float32
        net.eval().to(dev, dtype)
        m = _Model(net, dims, Tokenizer(_path(VOCAB), dims["n_vocab"]), dev, dtype)
        _net = (dev, m)
        return m


# ---- audio --------------------------------------------------------------------------------------------

def log_mel(x16: np.ndarray, n_mels: int = 128) -> np.ndarray:
    """Whisper's input: log10 mel power, floored 8 below the loudest frame, scaled to about -1..1."""
    import librosa
    import torch

    x = torch.from_numpy(np.ascontiguousarray(x16, dtype=np.float32))
    spec = torch.stft(x, N_FFT, HOP, window=torch.hann_window(N_FFT), return_complex=True)
    power = spec[..., :-1].abs().numpy() ** 2
    filters = librosa.filters.mel(sr=SR, n_fft=N_FFT, n_mels=n_mels)
    mel = np.log10(np.maximum(filters @ power, 1e-10))
    mel = np.maximum(mel, mel.max() - 8.0)
    return ((mel + 4.0) / 4.0).astype(np.float32)


# ---- decoding -----------------------------------------------------------------------------------------

def _compression(text: str) -> float:
    b = text.encode("utf-8")
    return len(b) / max(1, len(zlib.compress(b)))


def _filter(logits: np.ndarray, out: list[int], m: _Model) -> None:
    """whisper's logit filters: no blank start, no non-speech symbols, and the timestamp rules
    (they come in pairs, never go back, and the first is within 1 s of the window start)."""
    tb, eot = m.tok.timestamp_begin, m.tok.eot
    logits[m.suppress] = -np.inf
    if not out:
        logits[[m.blank, eot]] = -np.inf
        logits[:tb] = -np.inf
        logits[tb + 51:] = -np.inf
    else:
        last = out[-1] >= tb
        penult = len(out) < 2 or out[-2] >= tb
        if last:
            if penult:
                logits[tb:] = -np.inf
            else:
                logits[:eot] = -np.inf
        stamps = [t for t in out if t >= tb]
        if stamps:
            logits[tb:stamps[-1] + (0 if last and not penult else 1)] = -np.inf
    lp = logits - _logsumexp(logits)
    if _logsumexp(lp[tb:]) > lp[:tb].max():
        logits[:tb] = -np.inf


def _logsumexp(x: np.ndarray) -> float:
    mx = np.max(x)
    return float(mx + np.log(np.sum(np.exp(x - mx)))) if np.isfinite(mx) else float("-inf")


def _decode(m: _Model, cross_kv, lang: int, temperature: float, rng) -> dict:
    import torch
    tok = m.tok
    cache = [None] * len(m.net.decoder.blocks)
    x = torch.tensor([[tok.sot, lang, tok.transcribe]], device=m.device)
    out, total = [], 0.0
    with torch.inference_mode():
        logits, _ = m.net.decoder(x, cross_kv, cache)
        first = logits[0, 0].cpu().numpy()
        no_speech = float(np.exp(first[tok.no_speech] - _logsumexp(first)))
        cur = logits[0, -1].cpu().numpy()
        for _ in range(MAX_TOKENS):
            _filter(cur, out, m)
            lp = cur - _logsumexp(cur)
            if temperature > 0:
                p = np.exp((cur - cur.max()) / temperature)
                nxt = int(rng.choice(len(p), p=p / p.sum()))
            else:
                nxt = int(np.argmax(cur))
            total += float(lp[nxt])
            if nxt == tok.eot:
                break
            out.append(nxt)
            logits, _ = m.net.decoder(torch.tensor([[nxt]], device=m.device), cross_kv, cache)
            cur = logits[0, -1].cpu().numpy()
    text = tok.decode(out)
    return {"tokens": out, "avg_logprob": total / (len(out) + 1), "no_speech": no_speech,
            "compression": _compression(text), "temperature": temperature}


def _dtw(cost: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """whisper's DTW (diagonal, down or right steps; ties go right), one anti-diagonal at a time."""
    n, k = cost.shape
    acc = np.full((n + 1, k + 1), np.inf)
    acc[0, 0] = 0.0
    trace = np.zeros((n + 1, k + 1), dtype=np.int8)
    for d in range(2, n + k + 1):
        i = np.arange(max(1, d - k), min(n, d - 1) + 1)
        j = d - i
        c0, c1, c2 = acc[i - 1, j - 1], acc[i - 1, j], acc[i, j - 1]
        t = np.where((c0 < c1) & (c0 < c2), 0, np.where((c1 < c0) & (c1 < c2), 1, 2))
        acc[i, j] = cost[i - 1, j - 1] + np.choose(t, [c0, c1, c2])
        trace[i, j] = t
    trace[0, :], trace[:, 0] = 2, 1
    i, j, path = n, k, []
    while i > 0 or j > 0:
        path.append((i - 1, j - 1))
        t = trace[i, j]
        i, j = (i - 1, j - 1) if t == 0 else (i - 1, j) if t == 1 else (i, j - 1)
    path = np.array(path[::-1])
    return path[:, 0], path[:, 1]


def _word_times(m: _Model, cross_kv, lang: int, groups: list[tuple[str, list[int]]], frames: int) -> list[dict]:
    """Start and end of each word: the decoder's cross-attention on the alignment heads says which
    audio frames each token looked at; DTW threads the tokens through them in order."""
    import torch
    import torch.nn.functional as F
    tok = m.tok
    text = [t for _, ts in groups for t in ts]
    seq = [tok.sot, lang, tok.transcribe, tok.no_timestamps, *text, tok.eot]
    with torch.inference_mode():
        logits, qks = m.net.decoder(torch.tensor([seq], device=m.device), cross_kv, weights=True)
        probs = torch.softmax(logits[0, 3:3 + len(text), :tok.eot], -1)
        probs = probs[torch.arange(len(text)), torch.tensor(text)].cpu().numpy()
        w = torch.stack([qks[l][0, h] for l, h in m.heads])[:, :, :frames // 2].float()
        w = torch.softmax(w, -1)
        std, mean = torch.std_mean(w, dim=-2, keepdim=True, unbiased=False)
        w = (w - mean) / std
        if w.shape[-1] > 3:      # median filter, width 7, along time
            w = F.pad(w[None], (3, 3, 0, 0), mode="reflect")[0].unfold(-1, 7, 1).sort()[0][..., 3]
        matrix = w.mean(0)[3:-1].cpu().numpy()
    rows, cols = _dtw(-matrix.astype(np.float64))
    times = cols[np.r_[True, np.diff(rows) > 0]] * STEP   # where each token (and finally the end) starts
    out, q = [], 0
    for word, ts in groups:
        a, b = q, q + len(ts)
        q = b
        out.append({"w": word, "s": float(times[a]), "e": float(times[min(b, len(times) - 1)]),
                    "c": float(np.mean(probs[a:b]))})
    return out


def chunks(x: np.ndarray, gap: float = 2.0) -> list[tuple[int, int]]:
    """Stretches of singing in a vocal track, as (start, end) mel frames, at most 29 s each, cut at
    pauses. Whisper reads each from its own start: given a window that opens on an instrumental
    intro or break, it often writes one short phrase for the whole window and skips the singing."""
    n = len(x) // HOP
    if n == 0:
        return []
    db = 10 * np.log10(np.mean(x[:n * HOP].reshape(n, HOP).astype(np.float64) ** 2, axis=1) + 1e-12)
    on = db > max(np.percentile(db, 99) - 40.0, -70.0)
    edges = np.flatnonzero(np.diff(np.r_[0, on.astype(np.int8), 0]))
    runs: list[list[int]] = []
    for s, e in zip(edges[::2], edges[1::2]):
        if runs and s - runs[-1][1] < 50:        # pauses under 0.5 s stay inside a run
            runs[-1][1] = e
        else:
            runs.append([int(s), int(e)])
    longest = WINDOW - 100
    out: list[list[int]] = []
    for s, e in runs:
        if e - s < 10:                           # a click, not singing
            continue
        s, e = max(0, s - 20), min(n, e + 20)
        if out and s - out[-1][1] < gap * 100 and e - out[-1][0] <= longest:
            out[-1][1] = e
            continue
        while e - s > longest:                   # one long run: cut at its quietest 0.1 s late on
            lo = s + longest * 2 // 3
            cut = lo + int(np.argmin(np.convolve(db[lo:s + longest], np.ones(10), "same")))
            out.append([s, cut])
            s = cut
        out.append([s, e])
    return [(s, e) for s, e in out]


def transcribe(audio: np.ndarray, sr: int, language: str = "en", device: str = "auto",
               progress: Callable[[float], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> list[dict]:
    """The words sung, [{w, s, e, c}] (c: the model's probability for the word), like words.json."""
    import torch

    from .audio_io import resample

    m = load(device, cancelled)
    x = audio.mean(axis=0) if audio.ndim == 2 else audio
    x = resample(np.ascontiguousarray(x, dtype=np.float32), sr, SR)
    mel = log_mel(x, m.dims["n_mels"])
    floor = float(mel.max()) - 2.0             # digital silence after scaling
    lang = m.tok.language(language.split("-")[0].lower())
    tb = m.tok.timestamp_begin
    words: list[dict] = []
    spans = chunks(x)
    total = max(1, sum(e - s for s, e in spans))
    done = 0
    for c0, c1 in spans:
        seek = c0
        while seek < c1 - 10:
            if cancelled and cancelled():
                from .errors import Cancelled
                raise Cancelled()
            size = min(WINDOW, c1 - seek)
            win = np.full((mel.shape[0], WINDOW), floor, np.float32)
            win[:, :size] = mel[:, seek:seek + size]
            with torch.inference_mode():
                xa = m.net.encoder(torch.from_numpy(win)[None].to(m.device, m.dtype))
                cross_kv = [b.cross_attn.kv(xa) for b in m.net.decoder.blocks]
            rng = np.random.default_rng(seek)
            tried = []
            for temp in TEMPERATURES:
                res = _decode(m, cross_kv, lang, temp, rng)
                # Lyrics repeat themselves, so repetitive text alone isn't a loop; running to the token
                # limit, or text far more repetitive than lyrics get, is.
                res["loop"] = len(res["tokens"]) >= MAX_TOKENS or res["compression"] > MAX_COMPRESSION
                silent = res["no_speech"] > NO_SPEECH and res["avg_logprob"] < MIN_LOGPROB
                tried.append(res)
                if silent or not (res["loop"] or res["avg_logprob"] < MIN_LOGPROB):
                    break
            else:   # nothing passed: the surest attempt that isn't a loop (whisper keeps the last)
                res = max(tried, key=lambda r: (not r["loop"], r["avg_logprob"]))
            offset = seek * HOP / SR
            toks = res["tokens"]
            if silent or not toks:
                break
            is_ts = [t >= tb for t in toks]
            single_end = is_ts[-2:] == [False, True]
            cuts = [i + 1 for i in range(len(toks) - 1) if is_ts[i] and is_ts[i + 1]]
            if cuts:
                if single_end:
                    cuts.append(len(toks))
                segs, last = [], 0
                for c in cuts:
                    segs.append(toks[last:c])
                    last = c
                next_seek = seek + size if single_end else seek + (toks[last - 1] - tb) * 2
            else:
                segs, next_seek = [toks], seek + size
            groups, bounds = [], []
            for seg in segs:
                stamps = [t - tb for t in seg if t >= tb]
                lo = stamps[0] * STEP if stamps else 0.0
                hi = stamps[-1] * STEP if len(stamps) > 1 else size * HOP / SR
                g = m.tok.words([t for t in seg if t < m.tok.eot])
                groups += g
                bounds += [(lo, hi)] * len(g)
            if groups:
                found = _word_times(m, cross_kv, lang, groups, size)
                mine = []
                for w, (lo, hi) in zip(found, bounds):
                    # DTW can start a word early in the silence before a segment: keep it near the
                    # segment's own timestamps
                    s = min(max(w["s"], lo - 0.3), hi)
                    e = min(max(w["e"], s), hi + 0.3)
                    if any(ch.isalnum() for ch in w["w"]):
                        mine.append({"w": w["w"], "s": round(offset + s, 3), "e": round(offset + e, 3),
                                     "c": round(w["c"], 3)})
                words += mine
                if not single_end and mine and mine[-1]["e"] > offset:   # the last segment may be cut off:
                    next_seek = int(round(mine[-1]["e"] * SR / HOP))      # read on from its last word
            seek = max(next_seek, seek + 1)
            if progress:
                progress(min(1.0, (done + min(seek, c1) - c0) / total))
        done += c1 - c0
    return words
