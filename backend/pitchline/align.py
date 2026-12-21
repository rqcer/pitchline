"""Word-by-word lyric timing: when each lyric word starts and ends.

wordsync times each lyric *line* from the words macOS speech recognition heard. Here every word of
every line gets its own start and end, so the practice screen can light up each word as it's sung:

1. Anchors: lyric words matched to a word a recogniser heard (wordsync's matching, per word): macOS's
   on-device recogniser and, where it's available, Whisper (whisper_asr.py), which hears far more of
   fast or densely worded singing. Where the two disagree, the anchor spans both.
2. Forced alignment: a wav2vec2 network trained for alignment in 1,100+ languages (MMS, Pratap et
   al. 2023, "Scaling Speech Technology to 1,000+ Languages"; the weights torchaudio publishes as
   MMS_FA) says, for every 20 ms of the vocal track, how likely each letter is. One Viterbi pass
   threads all the lyric letters through those probabilities in order, kept near each line's
   timing and each anchor. Filler states between words and lines soak up ad-libs, backing vocals
   and instrumental gaps, and a word the singer leaves out can be skipped at a cost. Lines the
   recogniser barely heard are then looked for again near their LRCLIB time, corrected by the
   offset the well-placed lines show (when LRCLIB agrees with those closely). Words left out are
   aligned again in the gap their neighbours left, or together with those neighbours when the gap
   is too small for them (a held note soaked up their time), and words crammed against the next
   one are aligned again with their neighbours so each lasts at least a short syllable (min_word).
3. Fallback: words the aligner skipped (or can't spell: other scripts) are spread over their gap
   by syllables and moved onto the nearest note start.

Each line gets "words": [{"t", "e", "c"}], one per whitespace-separated token of its text, so the
UI highlights the line's own text. "c" is confidence from 0 to 1: 0.6 and up = aligned and backed
by the recogniser or a clear letter match; 0.3 to 0.6 = aligned, less sure; below 0.3 = placed by
interpolation. Line t/end are tightened to the first and last word.

The weights (1.26 GB; CC-BY-NC 4.0, fine for a personal app) are downloaded once into the app's
models folder and checked against their SHA-256 before use, and loaded with weights_only=True.
Without them (offline), anchors and interpolation still time every word.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

VERSION = 6   # 2: skipped words re-aligned in their gap, LRCLIB times as a second window
              # 3: barely heard lines looked for again near their corrected LRCLIB time; a stray
              #    recognised word no longer pushes the aligned words after it out of place
              # 4: anchors from Whisper's words too (whisper_asr.py), not only Apple's
              # 5: a word lasts at least 0.1 s before the next starts (no 20 ms flashes); left-out
              #    words with no room are aligned again with their neighbours instead of crammed in
              # 6: a line both recognisers hear well away from where the previous run left it is moved
              #    there before aligning (recover_lines) instead of being matched from its old place
SR = 16000
HOP = 320                    # samples per network output frame
FRAME = HOP / SR             # 20 ms
# The network marks a word's first letter about one frame after the word starts (measured on the
# synthetic sung songs: +16 to +24 ms), and the voice runs on a little past the last voiced frame
# (a final consonant, the decay).
LATENCY = -0.02
END_PAD = 0.1
LABELS = "-aienoutsrmkldghybpwcvjzf'qx"   # MMS_FA's alphabet; index 0 is the CTC blank
_INDEX = {ch: i for i, ch in enumerate(LABELS)}
# Extra columns of the emission table: filler inside a line, filler between lines, and the blank
# between two letters of one word.
_IN_FILL, _OUT_FILL, _GAP = len(LABELS), len(LABELS) + 1, len(LABELS) + 2

MODEL = {
    "label": "MMS forced aligner (wav2vec2, Meta; CC-BY-NC 4.0)",
    "file": "mms_fa/model.pt",
    "url": "https://dl.fbaipublicfiles.com/mms/torchaudio/ctc_alignment_mling_uroman/model.pt",
    "sha256": "20ef12963ab4924bef49ac4fc7f58ad5da2ee43b2c11bc8c853c9b90ecdbc680",
    "size": 1262047414,
}
# torchaudio.pipelines.MMS_FA's network (wav2vec2 large, 24 layers, 315 M parameters).
_PARAMS = dict(
    extractor_mode="layer_norm", extractor_conv_bias=True,
    extractor_conv_layer_config=[(512, 10, 5)] + [(512, 3, 2)] * 4 + [(512, 2, 2)] * 2,
    encoder_embed_dim=1024, encoder_projection_dropout=0.0, encoder_pos_conv_kernel=128,
    encoder_pos_conv_groups=16, encoder_num_layers=24, encoder_num_heads=16,
    encoder_attention_dropout=0.0, encoder_ff_interm_features=4096, encoder_ff_interm_dropout=0.0,
    encoder_dropout=0.0, encoder_layer_norm_first=True, encoder_layer_drop=0.0, aux_num_out=28,
)

# Alignment costs (log-probability units; tuned on the synthetic sung test and leave-out anchors).
PARAMS = {
    "delta_in": 2.5,        # filler between words: this much worse than the best letter per frame
    "delta_out": 1.5,       # filler between lines (instrumental gaps, ad-libs, backing vocals)
    "blank_pen": 0.0,       # extra cost per frame of blank inside a word (keeps a word's letters together)
    "skip": 6.0,            # leaving a word out: base cost ...
    "skip_per": 3.0,        # ... plus this per letter
    "skip_heard": 15.0,     # ... plus this when the recogniser heard the word
    "skip_loose": 2.0,      # same for ad-lib lines and words in brackets
    "skip_loose_per": 0.5,
    "anchor_sim": 0.85,     # a recognised word this similar pins its lyric word ...
    "anchor_tol": 0.3,      # ... to within this many seconds of where it was heard
    "lam_anchor": 15.0,     # cost per second outside an anchor's window
    "slack_heard": 1.0,     # seconds a word may sit outside its line's timing (line had heard words)
    "slack_unheard": 3.0,   # same for lines nobody heard (their timing was interpolated)
    "lam_line": 8.0,        # cost per second outside the line window ...
    "lam_outer": 10.0,      # ... and outside the span from the previous line's start to the next one's end
    "onset_bonus": 4.0,     # reward for a word starting where a note starts ...
    "onset_early": 0.15,    # ... from this long before the note (unvoiced consonants) ...
    "onset_late": 0.06,     # ... to this long after
    "alt_max": 8.0,         # a second opinion on a line's time (LRCLIB's) counts if within this many seconds
    "realign": True,        # align left-out words again inside the gap between their neighbours ...
    "realign_max": 12.0,    # ... when that gap is at most this long (seconds)
    "refit": True,          # look for barely heard lines again near their LRCLIB time (_refit) ...
    "refit_cc": 0.8,        # ... calibrated on lines whose first word was heard there or fits this well
    "refit_min": 4,         # ... needing this many such lines
    "refit_sigma": 0.25,    # ... and LRCLIB agreeing with them this closely (seconds, robust spread)
    "refit_pad": 0.5,       # ... the line may sit this far (+ 3 x spread) outside its corrected time
    "refit_heard": 0.5,     # ... for lines with fewer than this share of their words heard
    "refit_max": 20.0,      # ... and no further than this from where wordsync put it (seconds)
    "refit_lines": False,   # without alt_t, the lines' own times are LRCLIB's (not re-timed by words)
    "whisper_pad": 0.2,     # extra room (seconds) around a word only Whisper heard: its times are looser
    "min_word": 0.1,        # a word lasts at least this long before the next one starts (seconds)
    "realign_borrow": True, # a run of left-out words with no room is aligned again with its neighbours ...
    "borrow_max": 3,        # ... adding up to this many placed words on either side until it fits
    "polish_slack": 0.1,    # crammed words aligned again may start this much earlier (seconds)
    "recover": True,        # move a line the recognisers hear far from where it sits (recover_lines) ...
    "recover_min": 0.7,     # ... when at least this far off (seconds) ...
    "recover_max": 8.0,     # ... and no further than this (a chorus repeat is not a misplacement)
    "recover_spread": 0.5,  # ... with the words that agree on the move within this spread (seconds)
    "recover_votes": 2,     # ... at least this many of them, and more than back the line where it is
}

_models_dir: Path | None = None
_lock = threading.Lock()
_net: tuple[str, object] | None = None
_verified: set[tuple[str, int, int]] = set()


# ---- the model ---------------------------------------------------------------------------------

def configure(models_dir: str | Path) -> None:
    """The app's models folder (the weights go in its mms_fa/ subfolder)."""
    global _models_dir
    _models_dir = Path(models_dir)


def model_path() -> Path:
    if _models_dir is None:
        from .config import Paths
        configure(Paths().models)
    return _models_dir / MODEL["file"]


def is_downloaded() -> bool:
    try:
        p = model_path()
        return p.is_file() and p.stat().st_size == MODEL["size"]
    except OSError:
        return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(progress: Callable[[float], None] | None = None,
             cancelled: Callable[[], bool] | None = None, spec: dict | None = None) -> Path:
    """Fetch the weights into the models folder, verified against their fingerprint before use."""
    import urllib.request

    from .errors import Cancelled

    spec = spec or MODEL
    dest = model_path() if spec is MODEL else Path(spec["dest"])
    if dest.is_file() and dest.stat().st_size == spec["size"]:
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
            raise RuntimeError("The word-timing model download was damaged; try again")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    st = dest.stat()
    _verified.add((str(dest), st.st_size, int(st.st_mtime)))
    return dest


def _verify(path: Path) -> None:
    st = path.stat()
    key = (str(path), st.st_size, int(st.st_mtime))
    if key in _verified:
        return
    if st.st_size != MODEL["size"] or _sha256(path) != MODEL["sha256"]:
        raise RuntimeError(f"{path.name} doesn't match its published fingerprint; delete it to download it again")
    _verified.add(key)


def _load(device: str):
    global _net
    with _lock:
        if _net is not None and _net[0] == device:
            return _net[1]
        import torch
        import torchaudio

        path = model_path()
        _verify(path)
        sd = torch.load(path, map_location="cpu", weights_only=True)
        for k in ("aux.weight", "aux.bias"):  # fairseq dictionary slots 1-3 that the output never uses
            sd[k] = torch.cat([sd[k][:1], sd[k][4:]])
        net = torchaudio.models.wav2vec2_model(**_PARAMS)
        net.load_state_dict(sd)
        net.eval().to(device)
        _net = (device, net)
        return net


def emissions(audio: np.ndarray, sr: int, device: str = "auto",
              progress: Callable[[float], None] | None = None,
              cancelled: Callable[[], bool] | None = None) -> np.ndarray:
    """Letter log-probabilities for every 20 ms of a vocal track: (frames, 28), blank first.

    Downloads the weights first if they aren't here yet. Runs in 30 s pieces (with 1 s of context
    either side) so attention stays cheap; silent pieces are skipped and count as blank.
    """
    import torch

    from .audio_io import resample
    from .separation import pick_device

    if not is_downloaded():
        download(lambda f: progress and progress(0.5 * f), cancelled)
    x = audio.mean(axis=0) if audio.ndim == 2 else audio
    x = resample(np.ascontiguousarray(x, dtype=np.float32), sr, SR)
    dev = pick_device(device)
    net = _load(dev)
    n = len(x)
    total = max(1, (n - 400) // HOP + 1)
    out = np.full((total, len(LABELS)), -30.0, dtype=np.float32)
    out[:, 0] = 0.0
    core, ctx = 30 * SR, SR            # both whole frames, so pieces line up with the full-track grid
    starts = list(range(0, n, core))
    with torch.inference_mode():
        for p, a in enumerate(starts):
            if cancelled and cancelled():
                from .errors import Cancelled
                raise Cancelled()
            piece = x[a:a + core]
            if piece.size == 0 or float(np.sqrt(np.mean(piece ** 2))) < 10 ** (-55 / 20):
                continue
            lo, hi = max(0, a - ctx), min(n, a + core + ctx + 80)
            seg = torch.from_numpy(x[lo:hi])[None].to(dev)
            seg = torch.nn.functional.layer_norm(seg, seg.shape)
            y, _ = net(seg)
            y = torch.log_softmax(y.float(), dim=-1)[0].cpu().numpy()
            f0 = lo // HOP
            g0, g1 = a // HOP, min(total, (a + core) // HOP, f0 + len(y))
            if g1 > g0:
                out[g0:g1] = y[g0 - f0:g1 - f0]
            if progress:
                progress(0.5 + 0.5 * (p + 1) / len(starts))
    return out


# ---- lyric text ----------------------------------------------------------------------------------

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORDINAL = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
            "nine": "ninth", "twelve": "twelfth"}
_LETTERS = {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
_SYMBOLS = {"&": " and ", "+": " plus ", "%": " percent ", "@": " at "}


def say_number(n: int) -> str:
    """How a number is sung: 21 -> "twenty one", 1999 -> "nineteen ninety nine"."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("" if n % 10 == 0 else " " + _ONES[n % 10])
    if n < 1000:
        return _ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + say_number(n % 100))
    if 1100 <= n < 2000 or 2010 <= n < 2100:  # years
        hi, lo = divmod(n, 100)
        return say_number(hi) + (" hundred" if lo == 0 else (" oh " + _ONES[lo] if lo < 10 else " " + say_number(lo)))
    if n < 1_000_000:
        return say_number(n // 1000) + " thousand" + ("" if n % 1000 == 0 else " " + say_number(n % 1000))
    return " ".join(_ONES[int(d)] for d in str(n))


def _number(m: re.Match) -> str:
    words = say_number(int(m.group(1))).split()
    suffix = (m.group(2) or "").lower()
    if suffix in ("st", "nd", "rd", "th"):
        last = words[-1]
        words[-1] = _ORDINAL.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")
    elif suffix == "s":  # the 90s
        words[-1] = words[-1][:-1] + "ies" if words[-1].endswith("y") else words[-1] + "s"
    return " " + " ".join(words) + " "


def speakable(token: str) -> str:
    """A lyric token as the letters the aligner knows (a-z and inner apostrophes); "" if none."""
    t = str(token).lower().replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    for a, b in _LETTERS.items():
        t = t.replace(a, b)
    t = unicodedata.normalize("NFKD", t)
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    for a, b in _SYMBOLS.items():
        t = t.replace(a, b)
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    t = re.sub(r"(\d+)(st|nd|rd|th|s)?", _number, t)
    t = re.sub(r"[^a-z']+", "", t)                   # one run of letters, however many words
    return re.sub(r"(?<![a-z])'+|'+(?![a-z])", "", t)  # only apostrophes inside a word ("don't")


def line_tokens(text) -> list[str]:
    """The tokens the UI highlights: the line's text split on whitespace."""
    return str(text or "").split()


def bracketed(toks: list[str]) -> list[bool]:
    """Which tokens sit inside (...) or [...]: echoes and backing parts, often not sung by the lead."""
    out, depth = [], 0
    for tok in toks:
        opened = tok.count("(") + tok.count("[")
        closed = tok.count(")") + tok.count("]")
        out.append(depth > 0 or tok[:1] in "([")
        depth = max(0, depth + opened - closed)
    return out


def syllables(token: str) -> int:
    return max(1, len(re.findall(r"[aeiouy]+", speakable(token) or str(token).lower())))


# ---- anchors: lyric words the recogniser heard ----------------------------------------------------

def match_anchors(lines: list[dict], words: list[dict] | None) -> list[list[dict | None]]:
    """For every token of every line: the recognised word it matches {s, e, sim, first}, or None.

    Uses wordsync's in-order matching with the lines' current timing as the guide; a match far from
    its line is dropped (a repeat of the same words elsewhere). `first` says the token's first part
    was matched, so its start is the token's start ("rock-and-roll" may match only "roll").
    """
    from .wordsync import _dp, tokens

    out: list[list[dict | None]] = [[None] * len(line_tokens(ln.get("text"))) for ln in lines]
    if not words:
        return out
    sub, owner, expect = [], [], []
    for k, ln in enumerate(lines):
        toks = line_tokens(ln.get("text"))
        if not toks:
            continue
        t0 = float(ln.get("t", 0.0))
        t1 = float(ln.get("end") or t0 + 0.4 * len(toks))
        for q, tok in enumerate(toks):
            for part in tokens(tok):
                sub.append(part)
                owner.append((k, q))
                expect.append(t0 + (t1 - t0) * q / len(toks))
    if not sub:
        return out
    for i, j, sim in _dp(sub, expect, words, 0.0):
        if sim < 0.72:
            continue
        k, q = owner[i]
        w, ln = words[j], lines[k]
        if not (float(ln.get("t", 0.0)) - 1.0 <= w["s"] <= float(ln.get("end") or ln.get("t", 0.0)) + 1.0):
            continue
        cur = out[k][q]
        if cur is None:
            out[k][q] = {"s": float(w["s"]), "e": float(w["e"]), "sim": sim,
                         "first": i == 0 or owner[i - 1] != (k, q)}
        else:
            cur["e"] = max(cur["e"], float(w["e"]))
            cur["sim"] = min(cur["sim"], sim)
    return out


def merge_anchors(apple: list[list[dict | None]], whisper: list[list[dict | None]],
                  P: dict | None = None) -> list[list[dict | None]]:
    """One anchor per token from both recognisers' matches. Both heard it about the same place: Apple's
    (its word times are the tighter). They disagree: an anchor spanning both, so neither pins the word
    alone. Only Whisper heard it: Whisper's, with `whisper_pad` more room (its times come from
    attention, not the audio frames)."""
    P = {**PARAMS, **(P or {})}
    out = []
    for row_a, row_w in zip(apple, whisper):
        row = []
        for a, w in zip(row_a, row_w):
            strong_a = a is not None and a["sim"] >= P["anchor_sim"]
            if w is None or w["sim"] < P["anchor_sim"]:
                row.append(a)
            elif not strong_a:
                row.append({**w, "pad": P["whisper_pad"], "src": "whisper"})
            elif abs(a["s"] - w["s"]) <= P["anchor_tol"]:
                row.append({**a, "src": "both"})
            else:
                row.append({"s": min(a["s"], w["s"]), "e": max(a["e"], w["e"]), "sim": min(a["sim"], w["sim"]),
                            "first": a["first"] and w["first"], "src": "disagree"})
        out.append(row)
    return out


def _wide_votes(lines: list[dict], words: list[dict] | None, expect: list[float], P: dict
                ) -> list[list[tuple[int, dict]]]:
    """Per line, (token, start) of the recognised words it matches in one in-order pass over the whole
    song, guided only loosely (wordsync._dp: 4 s) by `expect`, not by where the line sits now. The
    narrow match (match_anchors) drops a word more than a second from its line, so a line left in the
    wrong place keeps finding its neighbours' repeated words there and never hears its own."""
    from .wordsync import _dp, tokens

    out: list[list[tuple[int, dict]]] = [[] for _ in lines]
    if not words:
        return out
    sub, owner, exp = [], [], []
    for k, ln in enumerate(lines):
        toks = line_tokens(ln.get("text"))
        for q, tok in enumerate(toks):
            for pi, part in enumerate(tokens(tok)):
                sub.append(part)
                owner.append((k, q, pi == 0))
                exp.append(expect[k] + 0.35 * q)
    if not sub:
        return out
    for i, j, sim in _dp(sub, exp, words, 0.0):
        k, q, first = owner[i]
        if first and sim >= P["anchor_sim"]:
            out[k].append((q, {"s": float(words[j]["s"]), "e": float(words[j]["e"]), "sim": sim, "first": True}))
    return out


def recover_lines(lines: list[dict], apple: list[dict] | None, whisper: list[dict] | None,
                  alt_t: list[float | None] | None = None, params: dict | None = None,
                  fixed: set[int] | frozenset = frozenset()
                  ) -> tuple[list[tuple[int, float]], dict[int, tuple[list, list]]]:
    """Move lines (in place) that the recognisers hear well away from where an earlier run left them.

    Re-timing starts from the lines' current times, and the aligner then looks for each word near its
    line (anchors a second off are dropped), so a line that was once put in the wrong place found
    only its neighbours' repeated words there and stayed. Here each line's words are matched again
    over the whole song, guided by LRCLIB's time (alt_t) rather than the current one, and every
    matched word votes for a shift: its start against where the earlier run put that word. A line
    moves when the largest group of votes (Apple's and Whisper's together, within recover_spread)
    has recover_votes or more, centres on a shift of recover_min..recover_max seconds, and outvotes
    both what backs the line where it is and any rival group; and it never moves before the line
    ahead of it. Lines in `fixed` (hand fixes) are left alone. The line before a moved one gets its
    end cut back to the move, and, like the moved line, its anchors from the whole-song match, since
    the narrow match would hand the moved line's words to it. Returns ([(line, shift)], {line:
    (Apple anchors, Whisper anchors)} to use for those lines in place of match_anchors').
    """
    P = {**PARAMS, **(params or {})}
    if not P["recover"] or not lines or not (apple or whisper):
        return [], {}
    expect = [float(alt_t[k]) if alt_t is not None and k < len(alt_t) and alt_t[k] is not None
              else float(ln.get("t", 0.0)) for k, ln in enumerate(lines)]
    votes = [_wide_votes(lines, w, expect, P) for w in (apple, whisper)]
    moved: list[tuple[int, float]] = []
    rows: dict[int, tuple[list, list]] = {}
    prev_t = -1.0
    for k, ln in enumerate(lines):
        t0 = float(ln.get("t", 0.0))
        if k in fixed or not line_tokens(ln.get("text")):
            prev_t = max(prev_t, t0) if line_tokens(ln.get("text")) else prev_t
            continue
        n = len(line_tokens(ln["text"]))
        t1 = float(ln.get("end") or t0 + 0.4 * n)
        prev = ln.get("words") or []
        if len(prev) != n:   # no earlier word times to compare with (a first analysis): nothing to recover
            prev_t = max(prev_t, t0)
            continue
        d = sorted(w["s"] - float(prev[q]["t"]) for v in votes for q, w in v[k] if prev[q].get("t") is not None)
        best = []
        for i in range(len(d)):   # the largest group of votes within the spread
            grp = [x for x in d[i:] if x - d[i] <= P["recover_spread"]]
            if len(grp) > len(best):
                best = grp
        if len(best) >= P["recover_votes"]:
            shift = float(np.median(best))
            stay = sum(1 for x in d if abs(x) <= P["recover_spread"])
            rival = max((sum(1 for y in d if abs(y - x) <= P["recover_spread"] / 2) for x in d
                         if abs(x - shift) > P["recover_spread"]), default=0)
            if (P["recover_min"] <= abs(shift) <= P["recover_max"] and len(best) > stay
                    and len(best) > rival and t0 + shift > prev_t):
                ln["t"], ln["end"] = round(t0 + shift, 3), round(t1 + shift, 3)
                ln["words"] = [{**w, "t": round(w["t"] + shift, 3), "e": round(w["e"] + shift, 3)} for w in prev]
                moved.append((k, round(shift, 2)))
                rows[k] = None
                for j in range(k - 1, -1, -1):   # the line before can no longer run into it
                    if line_tokens(lines[j].get("text")):
                        if float(lines[j].get("end") or 0.0) > ln["t"]:
                            lines[j]["end"] = round(max(float(lines[j]["t"]) + 0.3, ln["t"]), 3)
                        rows[j] = None
                        break
        prev_t = max(prev_t, float(ln["t"]))
    for k in rows:   # whole-song matches inside each affected line's (new) timing, as match_anchors keeps
        ln = lines[k]
        n = len(line_tokens(ln["text"]))
        lo, hi = float(ln["t"]) - 1.0, float(ln.get("end") or ln["t"]) + 1.0
        rows[k] = tuple([next((w for qq, w in v[k] if qq == q and lo <= w["s"] <= hi), None) for q in range(n)]
                        for v in votes)
    return moved, rows


# ---- forced alignment ------------------------------------------------------------------------------

def _viterbi(ext: np.ndarray, emit: np.ndarray, skip2: np.ndarray, pred3: np.ndarray, pen3: np.ndarray,
             win: np.ndarray, first: np.ndarray | None = None, bonus: np.ndarray | None = None) -> np.ndarray:
    """Best state per frame through a left-to-right graph (starts in state 0, ends in the last).

    Each state can stay, come from the state before it, from two before (skip2: CTC's optional
    blank between different letters), or from pred3 at cost pen3 (leaving a word out). ext holds
    the per-frame score of every emission column. win is (S, 6): two windows per state, each
    (lo, hi, cost): outside [lo, hi] (frames) the state pays cost per frame of distance. Entering
    a `first` state (a word's first letter) at frame t earns bonus[t] (a note starts there).
    """
    T, S = len(ext), len(emit)
    NEG = -1e18
    has3 = pred3 >= 0
    p3 = np.where(has3, pred3, 0)
    pen3 = np.where(has3, pen3, NEG)
    s2 = np.where(skip2, 0.0, NEG)
    idx = np.arange(S)
    lo1, hi1, lam1, lo2, hi2, lam2 = win.T
    bp = np.zeros((T, S), dtype=np.uint8)
    score = np.full(S, NEG)
    score[0] = ext[0, emit[0]]
    cand = np.empty((4, S))
    for t in range(1, T):
        cand[0] = score
        cand[1, 0] = NEG
        cand[1, 1:] = score[:-1]
        cand[2, :2] = NEG
        cand[2, 2:] = score[:-2]
        cand[2] += s2
        if bonus is not None and bonus[t]:
            cand[1] += first * bonus[t]
            cand[2] += first * bonus[t]
        cand[3] = score[p3] + pen3
        arg = cand.argmax(axis=0)
        d1 = np.maximum(np.maximum(lo1 - t, t - hi1), 0.0)
        d2 = np.maximum(np.maximum(lo2 - t, t - hi2), 0.0)
        score = cand[arg, idx] + ext[t, emit] - lam1 * d1 - lam2 * d2
        bp[t] = arg
    path = np.empty(T, dtype=np.int64)
    s = S - 1
    for t in range(T - 1, -1, -1):
        path[t] = s
        a = bp[t, s]
        if a == 1:
            s -= 1
        elif a == 2:
            s -= 2
        elif a == 3:
            s = int(pred3[s])
    return path


def _min_frames(ids: list[int]) -> int:
    """Frames a word's letters need at the least: one per letter, plus the blank CTC requires
    between two identical letters."""
    return len(ids) + sum(1 for a, b in zip(ids, ids[1:]) if a == b)


def _graph(units: list, line_win: dict, skips: bool = True, windows: bool = True, hold: int = 0) -> tuple:
    """The state graph for a run of words (see _viterbi): fillers between lines and words, the
    letters of each word with optional blanks between them, and (with skips) an edge around each
    word. Without windows every state may go anywhere (a local pass inside a known gap).

    hold: the fewest frames from a word's first letter to the next word's. A sung word lasts at
    least a syllable, but a short word's letters ("I", "a") fit in a frame or two of CTC spikes,
    so the next word could start 20 ms later and the first one would flash by unseen. Words with
    fewer letters than that get mandatory filler states after their last letter."""
    emit, skip2, pred3, pen3, wins, unit = [], [], [], [], [], []

    def add(col, s2, win, u):
        emit.append(col)
        skip2.append(s2)
        pred3.append(-1)
        pen3.append(0.0)
        wins.append(win)
        unit.append(u)
        return len(emit) - 1

    free = (-1e9, 1e9, 0.0) * 2
    add(_OUT_FILL, False, free, -1)
    prev_last = None
    for u, (k, q, ids, win, skip) in enumerate(units):
        win = win if windows else free
        entry = len(emit) - 1
        for m, c in enumerate(ids):
            if m == 0:
                add(c, prev_last is not None and prev_last != c, win, u)
            else:
                add(_GAP, False, win, u)                      # optional blank between letters
                add(c, ids[m - 1] != c, win, u)
        for _ in range(hold - _min_frames(ids)):
            add(_IN_FILL, False, win, u)                      # the word goes on (mandatory)
        prev_last = ids[-1] if hold <= _min_frames(ids) else -1   # after filler any letter may follow
        if u + 1 == len(units) or units[u + 1][0] != k:
            ex = add(_OUT_FILL, False, free, -1)
        else:
            ex = add(_IN_FILL, False, line_win[k] if windows else free, -1)
        if skips:
            pred3[ex] = entry
            pen3[ex] = -skip
    unit_a = np.asarray(unit)
    first = np.r_[0.0, ((unit_a[1:] >= 0) & (unit_a[1:] != unit_a[:-1])).astype(float)]
    return (np.asarray(emit), np.asarray(skip2), np.asarray(pred3), np.asarray(pen3, dtype=np.float64),
            np.asarray(wins, dtype=np.float64), first, unit_a)


def _placed(path: np.ndarray, emit: np.ndarray, unit: np.ndarray, ext: np.ndarray, offset: int = 0) -> dict:
    """{unit: (first frame, end frame, letter confidence)} for the words a best path went through.

    Confidence: is each aligned letter the likeliest letter at its frame (blank aside)? Singing
    keeps the blank on top most of the time, so raw letter probabilities say little."""
    col = emit[path]
    on_letter = (col >= 1) & (col < len(LABELS))
    u_of = np.where(on_letter, unit[path], -1)
    frames = np.nonzero(u_of >= 0)[0]
    out = {}
    if frames.size == 0:
        return out
    us = u_of[frames]
    scores = ext[frames, col[frames]] - ext[frames, 1:len(LABELS)].max(axis=1)
    cut = np.nonzero(np.diff(us))[0] + 1
    for a, b in zip(np.r_[0, cut], np.r_[cut, len(frames)]):
        out[int(us[a])] = (int(frames[a]) + offset, int(frames[b - 1]) + 1 + offset, float(np.exp(np.mean(scores[a:b]))))
    return out


def _units(lines: list[dict], anchors: list[list[dict | None]], P: dict, alt_t: list[float | None] | None,
           prior: dict | None = None) -> tuple[list, dict]:
    """The words to align, each (line, token, letter ids, windows, skip cost), and each line's soft
    window (see force_align). prior (from _refit): {line: (lo, hi, slack, anchors to ignore)}
    replaces a line's window."""
    from .wordsync import is_adlib

    prior = prior or {}
    timed = []
    for k, ln in enumerate(lines):
        if line_tokens(ln.get("text")):
            lt = float(ln.get("t", 0.0))
            le = max(lt + 0.3, float(ln.get("end") or 0.0))
            alt = alt_t[k] if alt_t is not None and k < len(alt_t) else None
            if k in prior:
                lo, hi = prior[k][:2]
            elif alt is not None and 0.0 < abs(float(alt) - lt) <= P["alt_max"]:
                lo, hi = min(lt, float(alt)), max(le, float(alt) + (le - lt))
            else:
                lo, hi = lt, le
            timed.append((k, lt, le, lo, hi))
    units = []   # (line, token, letter ids, windows (lo, hi, cost per frame) x2 in frames, skip cost)
    line_win = {}
    for n, (k, lt, le, lo_k, hi_k) in enumerate(timed):
        ln = lines[k]
        toks = line_tokens(ln["text"])
        loose_line = is_adlib(ln["text"])
        ignore = prior[k][3] if k in prior else ()
        if k in prior:
            slack = prior[k][2]
        else:
            slack = P["slack_heard"] if any(a is not None for a in anchors[k]) else P["slack_unheard"]
            if loose_line:
                slack += 1.0          # ad-lib lines' timing is the least reliable
        prev_t = timed[n - 1][3] if n > 0 else lo_k - 10.0
        next_e = timed[n + 1][4] if n + 1 < len(timed) else hi_k + 10.0
        outer = ((min(prev_t, lo_k - slack) - 0.5) / FRAME, (max(next_e, hi_k + slack) + 0.5) / FRAME,
                 P["lam_outer"] * FRAME)
        line_win[k] = ((lo_k - slack) / FRAME, (hi_k + slack) / FRAME, P["lam_line"] * FRAME) + outer
        opt = bracketed(toks)
        for q, tok in enumerate(toks):
            sp = speakable(tok)
            if not sp:
                continue
            a = anchors[k][q]
            heard = a is not None and a["sim"] >= P["anchor_sim"] and q not in ignore
            if heard:
                pad = P["anchor_tol"] + a.get("pad", 0.0)
                lo = a["s"] - pad - (0.0 if a["first"] else 0.6)
                win = (lo / FRAME, (a["e"] + pad) / FRAME, P["lam_anchor"] * FRAME) + outer
            else:
                win = line_win[k]
            loose = loose_line or opt[q]
            skip = (P["skip_loose"] + P["skip_loose_per"] * len(sp)) if loose else (P["skip"] + P["skip_per"] * len(sp))
            if heard:
                skip += P["skip_heard"]
            units.append((k, q, [_INDEX[ch] for ch in sp], win, skip))
    return units, line_win


def _refit(lines: list[dict], anchors: list[list[dict | None]], units: list, placed: dict,
           ref_t: list[float | None], P: dict) -> tuple[dict, dict]:
    """Second opinion on where the lines the recogniser barely heard are, from the first pass.

    LRCLIB's line times are usually right relative to each other, but often off by a constant for
    the recording (and wordsync's overall shift is a guess when the recogniser heard little). The
    lines the first pass placed with strong evidence (the recogniser heard the first word there, or
    its letters fit very well) say what that constant is (the median) and how far LRCLIB can be
    trusted (the spread). When the spread is small, a line with few heard words is looked for near
    its LRCLIB time plus that constant, a little more than the spread either side, instead of
    anywhere within seconds of where wordsync guessed; its recognised words that disagree by much
    more than that were matched to the wrong place and are ignored. Not where the strong lines
    either side disagree with LRCLIB (it is off for that stretch), and a well-heard line only when
    a nearby twin (same words) may have taken its recognised words. Returns (prior for _units,
    stats).
    """
    first = {}
    for u, (k, q, *_rest) in enumerate(units):
        first.setdefault(k, u)
    res = []
    for k, u in first.items():
        if ref_t[k] is None or u not in placed:
            continue
        f0, _, cc = placed[u]
        t = f0 * FRAME + LATENCY
        a = anchors[k][units[u][1]]
        heard = a is not None and a["first"] and a["sim"] >= P["anchor_sim"] and abs(t - a["s"]) <= P["anchor_tol"]
        if heard or cc >= P["refit_cc"]:
            res.append((k, t - ref_t[k]))
    stats = {"lines": len(res)}
    if len(res) < P["refit_min"]:
        return {}, stats
    r = np.asarray([x for _, x in res])
    strong = np.asarray([k for k, _ in res])
    delta = float(np.median(r))
    sigma = float(1.4826 * np.median(np.abs(r - delta)))
    stats.update(offset=round(delta, 3), spread=round(sigma, 3))
    if sigma > P["refit_sigma"]:
        return {}, stats
    slack = float(np.clip(3.0 * sigma + P["refit_pad"], P["refit_pad"], P["slack_unheard"]))
    keys = sorted(k for k in first if ref_t[k] is not None)
    norm = {k: " ".join(speakable(t) for t in line_tokens(lines[k].get("text"))) for k in keys}
    pos = {k: n for n, k in enumerate(keys)}
    has_twin = {k: any(norm.get(keys[m]) == norm[k] for m in (n - 2, n - 1, n + 1, n + 2) if 0 <= m < len(keys))
                for n, k in enumerate(keys)}
    solo = np.array([k in pos and not has_twin[k] for k in strong], dtype=bool)
    r, strong = r[solo], strong[solo]     # a twin's words may sit on the other twin's place
    prior = {}
    for n, k in enumerate(keys):
        toks = line_tokens(lines[k].get("text"))
        heard = [q for q, a in enumerate(anchors[k]) if a is not None and a["sim"] >= P["anchor_sim"]]
        lt = float(lines[k].get("t", 0.0))
        le = max(lt + 0.3, float(lines[k].get("end") or 0.0))
        lo = ref_t[k] + delta
        # LRCLIB can be off for one stretch (an intro, a line it times wrongly): only where the
        # strong lines either side agree with it
        i = int(np.searchsorted(strong, k))
        near = [r[j] for j in (i - 1, i, i + 1 if i < len(strong) and strong[i] == k else None)
                if j is not None and 0 <= j < len(strong) and strong[j] != k]
        if any(abs(x - delta) > slack for x in near) or abs(lo - lt) > P["refit_max"]:
            continue
        nxt = ref_t[keys[n + 1]] + delta if n + 1 < len(keys) else float("inf")
        hi = lo + max(0.3, min(nxt - lo, max(le - lt, 0.45 * len(toks))))
        far = tuple(q for q in heard if not (lo - slack - 1.0 <= anchors[k][q]["s"] <= hi + slack + 1.0))
        if len(heard) >= P["refit_heard"] * len(toks):
            # Well heard: its recognised words place it, unless they're mostly far from where
            # LRCLIB says and a line nearby has the same words (the recogniser's words of one
            # sung line can be given to its unsung twin; the letters fit both places equally).
            if not (has_twin[k] and len(far) * 2 > len(heard)):
                continue
        prior[k] = (lo, hi, slack, far)
    stats["relined"] = len(prior)
    return prior, stats


def _need(ids: list[int], hold: int) -> int:
    return max(2 * len(ids), hold)


def _borrow(units: list, placed: dict, u: int, r: int, ext: np.ndarray, line_win: dict,
            bonus: np.ndarray | None, hold: int, span: int, most: int) -> bool:
    """A run of left-out words units[u:r] with too little room between its placed neighbours:
    the word before took the run's time (a held note soaking up the next words), or the word
    after did, and the run would be crammed into a sliver of flashing words. Align the run again
    together with its neighbours, adding one placed word at a time on either side (up to `most`
    each) until there's room, inside each word's own window and without skipping. Updates placed;
    False when no room was found."""
    T = len(ext)
    need = sum(_need(units[i][2], hold) for i in range(u, r))
    a, b = u, r            # units[a:b] = run plus borrowed neighbours (all placed but the run)
    for step in range(2 * most):
        left = step % 2 == 0
        if left and a > 0 and (a - 1) in placed and u - a < most:
            a -= 1
        elif not left and b < len(units) and b in placed and b - r < most:
            b += 1
        else:
            continue
        g0 = max(0, placed[a][0] - 2) if a < u else (placed[u - 1][1] if u > 0 else 0)
        g1 = min(T, placed[b - 1][1] + 2) if b > r else (placed[r][0] if r < len(units) else T)
        n = need + sum(_need(units[i][2], hold) for i in list(range(a, u)) + list(range(r, b)))
        if g1 - g0 > span:
            return False
        if n + 2 > g1 - g0:
            continue
        sub = [(k, q, ids, tuple(x - g0 if j % 3 != 2 else x for j, x in enumerate(win)), sk)
               for k, q, ids, win, sk in units[a:b]]
        lw = {k: tuple(x - g0 if j % 3 != 2 else x for j, x in enumerate(w)) for k, w in line_win.items()}
        g_emit, g_s2, g_p3, g_pen, g_win, g_first, g_unit = _graph(sub, lw, skips=False, hold=hold)
        got = _placed(_viterbi(ext[g0:g1], g_emit, g_s2, g_p3, g_pen, g_win, g_first,
                               None if bonus is None else bonus[g0:g1]), g_emit, g_unit, ext[g0:g1], g0)
        if len(got) != len(sub):
            return False
        for i, (f0, f1, cc) in got.items():
            old = placed.get(a + i)
            # a borrowed neighbour keeps its own (lower) confidence; the run's letters were weak
            placed[a + i] = (f0, f1, min(old[2], cc) if old else 0.5 * cc)
        return True
    return False


def _polish(units: list, placed: dict, ext: np.ndarray, line_win: dict, bonus: np.ndarray | None,
            hold: int, slack: float, most: int) -> int:
    """Words starting less than `hold` frames after the word before (a short word's letters crammed
    against the next word's) are aligned again with the length floor,
    together with as few neighbours as give them room (up to `most` either side), inside the span
    those words had: from a little before the first (slack seconds, never before the word ahead
    of it ends) to where the next untouched word starts. Lines stay where they were put and words
    away from the crammed ones don't move. Updates placed; returns how many places were fixed."""
    T = len(ext)
    order = sorted(placed)
    sl = int(round(slack / FRAME))
    fixed, i = 0, 0
    while i + 1 < len(order):
        if placed[order[i + 1]][0] - placed[order[i]][0] >= hold:
            i += 1
            continue
        a, b = i, i + 2          # order[a:b]: the words aligned again
        done = False
        for step in range(2 * most + 1):
            if step:
                if step % 2 and a > 0 and i - a < most:
                    a -= 1
                elif not step % 2 and b < len(order) and b - (i + 2) < most:
                    b += 1
                else:
                    continue
            us = order[a:b]
            g0 = max(placed[order[a - 1]][1] if a > 0 else 0, placed[us[0]][0] - sl)
            g1 = placed[order[b]][0] if b < len(order) else min(T, placed[us[-1]][1] + sl)
            if sum(_need(units[u][2], hold) for u in us) + 2 > g1 - g0:
                continue
            sub = [(kk, q, ids, tuple(x - g0 if j % 3 != 2 else x for j, x in enumerate(win)), sk)
                   for kk, q, ids, win, sk in (units[u] for u in us)]
            lw = {kk: tuple(x - g0 if j % 3 != 2 else x for j, x in enumerate(w)) for kk, w in line_win.items()}
            g_emit, g_s2, g_p3, g_pen, g_win, g_first, g_unit = _graph(sub, lw, skips=False, hold=hold)
            got = _placed(_viterbi(ext[g0:g1], g_emit, g_s2, g_p3, g_pen, g_win, g_first,
                                   None if bonus is None else bonus[g0:g1]), g_emit, g_unit, ext[g0:g1], g0)
            if len(got) == len(sub):
                for j, (f0, f1, cc) in got.items():
                    placed[us[j]] = (f0, f1, min(placed[us[j]][2], cc))
                fixed += 1
                done = True
            break
        i = b - 1 if done else i + 1
    return fixed


def force_align(lines: list[dict], anchors: list[list[dict | None]], logp: np.ndarray,
                params: dict | None = None, note_starts: np.ndarray | None = None,
                alt_t: list[float | None] | None = None, info: dict | None = None
                ) -> list[list[tuple[float, float, float] | None]]:
    """Every speakable token's (start, end, letter confidence) from the emissions, or None if no
    good place was found.

    Where a word may go: softly near its line's timing (or the recognised word it matched), and
    firmly within its neighbouring lines' span, so a line wordsync timed wrongly can still find its
    words but a chorus line can't jump to another chorus. alt_t (per line, e.g. LRCLIB's own time
    after wordsync's overall shift) is a second opinion: when it disagrees with the line's timing,
    the soft window covers both. A sung word nearly always starts with a new note, so a word whose
    first letter lands where a note starts (note_starts, seconds) earns a bonus: that keeps the next
    word from starting inside a held note. Lines the recogniser barely heard are then looked for
    again near their LRCLIB time, corrected by what the first pass found (_refit). Words the
    whole-song pass leaves out are aligned again inside the gap their neighbours left (no skipping
    there), so a word with weak letters still lands between the right words instead of being
    guessed. info (a dict) receives the refit's numbers.
    """
    P = {**PARAMS, **(params or {})}
    T = len(logp)
    out: list[list[tuple[float, float, float] | None]] = [[None] * len(line_tokens(ln.get("text"))) for ln in lines]
    units, line_win = _units(lines, anchors, P, alt_t)
    if not units or T < 10:
        return out
    blank = logp[:, 0].astype(np.float64)
    best = logp[:, 1:].max(axis=1).astype(np.float64)
    ext = np.concatenate([logp.astype(np.float64),
                          np.maximum(blank, best - P["delta_in"])[:, None],
                          np.maximum(blank, best - P["delta_out"])[:, None],
                          (blank - P["blank_pen"])[:, None]], axis=1)
    bonus = None
    if note_starts is not None and len(note_starts) and P["onset_bonus"] > 0:
        bonus = np.zeros(T)
        for ns in note_starts:   # the first letter may come a little before the voiced note (s, t, h ...)
            a, b = max(0, int((ns - P["onset_early"]) / FRAME)), min(T, int((ns + P["onset_late"]) / FRAME) + 1)
            bonus[a:b] = P["onset_bonus"]
    hold = int(round(P["min_word"] / FRAME))
    # The whole-song passes decide where each line goes, as before, without the length floor: with
    # it there, lines whose placement is a near tie flipped by seconds either way, and no evidence
    # said either was better (data6). The floor only shapes crammed words (_polish) and left-out runs.
    emit, skip2, pred3, pen3, wins, first, unit = _graph(units, line_win)
    path = _viterbi(ext, emit, skip2, pred3, pen3, wins, first, bonus)
    placed = _placed(path, emit, unit, ext)
    if P["refit"] and (alt_t is not None or P["refit_lines"]):
        ref_t = [None] * len(lines)
        for k, ln in enumerate(lines):   # LRCLIB's time, or the line's own when it is still LRCLIB's
            alt = alt_t[k] if alt_t is not None and k < len(alt_t) else None
            ref_t[k] = float(alt) if alt is not None else (float(ln.get("t", 0.0)) if alt_t is None else None)
        prior, stats = _refit(lines, anchors, units, placed, ref_t, P)
        if info is not None:
            info["refit"] = stats
            info["ignored"] = [(k, q) for k, v in prior.items() for q in v[3]]
        if prior:
            units, line_win = _units(lines, anchors, P, alt_t, prior)
            emit, skip2, pred3, pen3, wins, first, unit = _graph(units, line_win)
            path = _viterbi(ext, emit, skip2, pred3, pen3, wins, first, bonus)
            placed = _placed(path, emit, unit, ext)
    # Second pass: runs of left-out words, aligned again in the gap between their neighbours.
    if P["realign"]:
        u = 0
        while u < len(units):
            if u in placed:
                u += 1
                continue
            r = u
            while r < len(units) and r not in placed:
                r += 1
            f0 = placed[u - 1][1] if u > 0 else None
            f1 = placed[r][0] if r < len(units) else None
            span = int(P["realign_max"] / FRAME)
            if f0 is None and f1 is not None:
                f0 = max(0, f1 - span)
            if f1 is None and f0 is not None:
                f1 = min(T, f0 + span)
            need = sum(_need(units[i][2], hold) for i in range(u, r))
            if f0 is not None and need + 2 <= f1 - f0 <= span:
                sub = units[u:r]
                g_emit, g_s2, g_p3, g_pen, g_win, g_first, g_unit = _graph(sub, line_win, skips=False, windows=False,
                                                                           hold=hold)
                sub_path = _viterbi(ext[f0:f1], g_emit, g_s2, g_p3, g_pen, g_win, g_first,
                                    None if bonus is None else bonus[f0:f1])
                for i, (a, b, cc) in _placed(sub_path, g_emit, g_unit, ext[f0:f1], f0).items():
                    placed[u + i] = (a, b, 0.5 * cc)   # the letters were weak: never "high confidence" alone
            elif f0 is not None and f1 - f0 < need + 2 and P["realign_borrow"]:
                _borrow(units, placed, u, r, ext, line_win, bonus, hold, span, P["borrow_max"])
            u = r
    if hold > 0:
        _polish(units, placed, ext, line_win, bonus, hold, P["polish_slack"], P["borrow_max"])
    for u, (f0, f1, cc) in placed.items():
        k, q = units[u][:2]
        out[k][q] = (f0 * FRAME + LATENCY, f1 * FRAME + LATENCY, cc)
    return out


# ---- putting it together -----------------------------------------------------------------------------

def _voiced_end(t: float, limit: float, voiced: np.ndarray | None, hop: float) -> float:
    """Where the singing that's going on at t stops (a held note), but not past limit."""
    if voiced is None or limit <= t:
        return min(t, limit)
    i, n = int(t / hop), len(voiced)
    stop = min(n, int(limit / hop))
    while i < stop and voiced[i]:
        i += 1
    return max(t, min(limit, i * hop))


def _spread(a: float, b: float, weights: np.ndarray, voiced: np.ndarray | None, hop: float) -> np.ndarray:
    """Word boundaries for words sharing a..b, by weight; over the sung part of a..b when there is
    enough of it, so a pause inside the gap doesn't get a word."""
    frac = np.r_[0.0, np.cumsum(weights)] / weights.sum()
    if voiced is not None:
        i0, i1 = max(0, int(a / hop)), min(len(voiced), int(np.ceil(b / hop)))
        v = voiced[i0:i1]
        if v.sum() * hop >= 0.12 * len(weights):
            cum = np.cumsum(v)
            pos = np.searchsorted(cum, frac[:-1] * cum[-1], side="right")   # frame where each word's share starts
            starts = (i0 + pos) * hop
            return np.r_[np.clip(starts, a, b), b]
    return a + (b - a) * frac


def _fill(slots: list, toks: list[str], lo: float, hi: float, note_starts: np.ndarray,
          floor: float = 0.0, ceil: float = float("inf"), voiced: np.ndarray | None = None,
          hop: float = 0.01) -> None:
    """Give untimed tokens of one line times: spread by syllables over the gap they sit in (between
    timed neighbours, or the line's lo..hi) and its singing, starts moved onto a nearby note start.
    Words before the first timed one or after the last may spill out of lo..hi, but not past
    floor/ceil."""
    n = len(slots)
    q = 0
    while q < n:
        if slots[q] is not None:
            q += 1
            continue
        r = q
        while r < n and slots[r] is None:
            r += 1
        a = slots[q - 1][1] if q > 0 else lo
        b = slots[r][0] if r < n else hi
        if q > 0 and r == n:
            b = min(max(b, a + 0.35 * (r - q)), max(ceil, a + 0.05 * (r - q)))  # after the last timed word
        if q == 0 and r < n:
            a = max(min(a, b - 0.3 * (r - q)), min(floor, b - 0.05 * (r - q)))  # before the first timed word
        b = max(b, a + 0.05 * (r - q))
        w = np.array([syllables(toks[i]) for i in range(q, r)], dtype=float)
        edges = _spread(a, b, w, voiced, hop)
        starts = edges[:-1].copy()
        for i in range(len(starts)):
            near = note_starts[(note_starts > max(a, starts[i - 1] + 0.05 if i else a) - 1e-6)
                               & (note_starts < edges[i + 1] - 0.05) & (np.abs(note_starts - starts[i]) <= 0.25)]
            snapped = near.size > 0
            if snapped:
                starts[i] = near[np.argmin(np.abs(near - starts[i]))]
            slots[q + i] = [float(starts[i]), float(edges[i + 1]), 0.3 if snapped else 0.2, "interpolated"]
        for i in range(len(starts) - 1):       # a word ends where the next starts
            slots[q + i][1] = max(slots[q + i][0] + 0.02, slots[q + i + 1][0])
        q = r


def time_words(lines: list[dict], words: list[dict] | None = None, audio: np.ndarray | None = None,
               sr: int | None = None, notes: list[dict] | None = None, voiced: np.ndarray | None = None,
               hop: float = 0.01, duration: float | None = None, device: str = "auto",
               logp: np.ndarray | None = None, use_model: bool = True, params: dict | None = None,
               progress: Callable[[float], None] | None = None,
               cancelled: Callable[[], bool] | None = None,
               alt_t: list[float | None] | None = None,
               heard2: list[dict] | None = None,
               fixed: set[int] | frozenset = frozenset()) -> tuple[list[dict], dict]:
    """Give every lyric line "words": [{t, e, c}] (one per whitespace token of its text) and tighten
    its t/end to them. Returns (lines, stats).

    lines: [{t, end, text}] as wordsync timed them; words: the recognised words (words.json);
    audio/sr: the vocal track (or logp: its emissions, already computed); notes and voiced
    (singing per hop) help place words the aligner can't; alt_t: each line's LRCLIB time (after
    wordsync's shift), a second opinion where the recogniser moved a line wrongly; heard2: Whisper's
    words (words_whisper.json), more anchors (merge_anchors). Problems with the model (not
    downloaded and offline, out of memory) never fail: the anchors and interpolation are used.
    fixed: indices of lines with hand fixes (lyricfix); recover_lines never moves those.
    """
    t_start = time.time()
    lines = [dict(ln) for ln in lines]
    toks = [line_tokens(ln.get("text")) for ln in lines]
    info: dict = {}
    # Lines an earlier run left far from where the recognisers hear them are put there first.
    moved, rows = recover_lines(lines, words, heard2, alt_t, params, fixed)
    if moved:
        info["recovered"] = [list(m) for m in moved]
    anchors = match_anchors(lines, words)
    for k, (row, _) in rows.items():
        anchors[k] = row
    engine, ctc = "anchors", None
    if heard2:
        anchors_w = match_anchors(lines, heard2)
        for k, (_, row) in rows.items():
            anchors_w[k] = row
        anchors = merge_anchors(anchors, anchors_w, params)
        src = [a.get("src") for row in anchors for a in row if a is not None]
        info["whisper"] = {"words": len(heard2), **{k: src.count(k) for k in ("whisper", "both", "disagree")}}
    note_starts = np.array(sorted(float(nt["s"]) for nt in (notes or [])), dtype=float)
    if use_model and (logp is not None or audio is not None) and any(toks):
        try:
            if logp is None:
                logp = emissions(audio, sr, device, progress, cancelled)
            ctc = force_align(lines, anchors, logp, params, note_starts, alt_t, info)
            engine = "mms_fa"
            for k, q in info.pop("ignored", ()):   # recognised words the aligner found misplaced
                anchors[k][q] = None
        except Exception as exc:  # noqa: BLE001 - fall back to the recognised words
            from .errors import Cancelled
            if isinstance(exc, Cancelled):
                raise
            log.warning("word alignment unavailable, timing words from the recognised words: %s", exc)
    end_of_song = float(duration) if duration else max([float(ln.get("end") or ln.get("t", 0)) for ln in lines] + [0.0]) + 5
    slots_all = []      # per line, per token: [start, end, confidence, source] or None
    for k, ln in enumerate(lines):
        slots = [None] * len(toks[k])
        for q in range(len(toks[k])):
            a = anchors[k][q]
            m = ctc[k][q] if ctc else None
            if m is not None:
                # Confidence: the letters fit (cc), the recogniser heard the word about there, and
                # it starts with a note: each is evidence the word is in the right place.
                t, e, cc = m
                c = 0.6 * cc
                if a is not None and a["first"] and a.get("src") != "disagree" and abs(t - a["s"]) <= 0.25:
                    c += 0.3
                if note_starts.size and np.min(np.abs(note_starts - t)) <= 0.12:
                    c += 0.2
                slots[q] = [t, e, c, "aligned"]
            elif a is not None and a["first"] and a["sim"] >= 0.85:
                slots[q] = [a["s"], a["e"], 0.6 if ctc is None else 0.4, "anchored"]
        slots_all.append(slots)
    # Keep timed words in order. The aligner's words are in order already; a recogniser time used
    # where the aligner found nothing goes in only where it fits between them (one wrongly matched
    # recognised word must not push the aligned words after it out).
    order = [(k, q) for k, slots in enumerate(slots_all) for q in range(len(slots))]
    nxt_aligned, upcoming = [float("inf")] * len(order), float("inf")
    for i in range(len(order) - 1, -1, -1):
        nxt_aligned[i] = upcoming
        s = slots_all[order[i][0]][order[i][1]]
        if s is not None and s[3] == "aligned":
            upcoming = s[0]
    last = -1.0
    for i, (k, q) in enumerate(order):
        s = slots_all[k][q]
        if s is None:
            continue
        if s[0] < last - 1e-6 or (s[3] != "aligned" and s[0] > nxt_aligned[i] + 1e-6):
            slots_all[k][q] = None
        else:
            last = s[0]
    timed = [s for slots in slots_all for s in slots if s is not None]
    for x, y in zip(timed, timed[1:]):     # and not running into the next one
        x[1] = max(x[0], min(x[1], y[0]))
    counts = {"aligned": 0, "anchored": 0, "interpolated": 0}
    for slots in slots_all:
        for s in slots:
            counts[s[3] if s is not None else "interpolated"] += 1
    # Untimed words: spread over their gap, inside the line's own timing but never before a word of
    # an earlier line or after a word of a later one.
    prev_end = 0.0
    for k, ln in enumerate(lines):
        slots = slots_all[k]
        if not slots:
            continue
        nxt = next((s[0] for later in slots_all[k + 1:] for s in later if s is not None), end_of_song)
        lo = max(float(ln.get("t", 0.0)), prev_end)
        hi = min(float(ln.get("end") or lo + 0.4 * len(slots)), nxt)
        timed = [s for s in slots if s is not None]
        if timed:
            lo, hi = min(lo, timed[0][0]), max(hi, timed[-1][1])
        hi = max(hi, lo + 0.05 * len(slots))
        _fill(slots, toks[k], lo, hi, note_starts, prev_end, nxt, voiced, hop)
        prev_end = max(prev_end, slots[-1][0])
    # Ends: a word lasts while the singing goes on (a held note), up to where the next word starts.
    flat = [s for slots in slots_all for s in slots]
    for x, y in zip(flat, flat[1:]):
        y[0] = max(y[0], x[0])
    for i, s in enumerate(flat):
        limit = flat[i + 1][0] if i + 1 < len(flat) else end_of_song
        s[1] = min(max(s[1], s[0] + 0.02), max(limit, s[0] + 0.02))
        if s[3] != "interpolated":
            s[1] = min(max(s[1], _voiced_end(s[1], limit, voiced, hop)) + END_PAD, max(limit, s[0] + 0.02))
    for k, ln in enumerate(lines):
        slots = slots_all[k]
        if not slots:
            ln["words"] = []
            continue
        ln["words"] = [{"t": round(s[0], 3), "e": round(s[1], 3), "c": round(min(1.0, s[2]), 2)} for s in slots]
        if any(s[3] != "interpolated" for s in slots):
            ln["t"] = round(slots[0][0], 3)
            ln["end"] = round(max(slots[-1][1], slots[0][0] + 0.3), 3)
    for k in range(len(lines) - 1):  # a line ends by the time the next one starts
        if lines[k].get("words") and lines[k + 1].get("t") is not None and "end" in lines[k]:
            lines[k]["end"] = round(max(lines[k]["t"] + 0.05, min(lines[k]["end"], lines[k + 1]["t"])), 3)
    n = sum(len(s) for s in slots_all)
    conf = [s[2] for s in flat]
    stats = {"version": VERSION, "engine": engine, "tokens": n, **counts,
             "confident": round(float(np.mean([c >= 0.6 for c in conf])) if conf else 0.0, 3),
             "seconds": round(time.time() - t_start, 2), **info}
    return lines, stats
