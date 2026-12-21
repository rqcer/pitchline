"""Vocal / instrumental separation: Mel-Band RoFormer (best) or Demucs (Hybrid Transformer models).

RoFormer can also split the lead singer from backing vocals, so the melody you're scored against
is the lead line and harmonies/ad-libs stay in the music you sing over."""

from __future__ import annotations

import logging
import threading
from typing import Callable

import numpy as np

from .errors import Cancelled

log = logging.getLogger(__name__)

MODELS = {
    "mel_roformer_kim": "Best (Mel-Band RoFormer: cleanest vocals, about 2 dB above Demucs)",
    "htdemucs_ft": "Good (fine-tuned Hybrid Transformer Demucs)",
    "htdemucs": "Fast (Hybrid Transformer Demucs)",
}
ROFORMER = ("mel_roformer_kim", "bs_roformer_viperx")
LEAD_MODEL = "mel_roformer_karaoke"
FALLBACK = "htdemucs_ft"

_lock = threading.Lock()
_separators: dict[tuple[str, str], object] = {}
_models_dir = None


def configure(models_dir) -> None:
    """The app's models folder; RoFormer checkpoints live in its roformer/ subfolder."""
    global _models_dir
    from pathlib import Path

    from . import rmvpe

    _models_dir = Path(models_dir)
    rmvpe.configure(_models_dir / "rmvpe")  # the melody tracker's weights live alongside


def _roformer():
    from . import roformer

    if _models_dir is not None:
        roformer.configure(_models_dir / "roformer")
    return roformer


def pick_device(pref: str = "auto") -> str:
    import torch

    if pref in ("cpu", "mps", "cuda"):
        if pref == "mps" and not torch.backends.mps.is_available():
            return "cpu"
        if pref == "cuda" and not torch.cuda.is_available():
            return "cpu"
        return pref
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def free_gpu_cache() -> None:
    """Give back the GPU memory PyTorch keeps cached after a batch of model work (the models stay
    loaded): one melody pass left about 10 GB cached, 0.5 GB of it in use, until the app quit."""
    import sys
    torch = sys.modules.get("torch")      # never loads torch just for this
    try:                                  # called from the job worker's finally: must never raise
        if torch is not None and torch.backends.mps.is_available():
            torch.mps.empty_cache()
    except Exception:  # noqa: BLE001
        log.debug("could not free the GPU cache", exc_info=True)


def _get_separator(model: str, device: str):
    from demucs.api import Separator

    key = (model, device)
    sep = _separators.get(key)
    if sep is None:
        log.info("loading demucs model %s on %s", model, device)
        sep = Separator(model=model, device=device, progress=False)
        _separators[key] = sep
    return sep


def model_is_downloaded(model: str, lead: bool = False) -> bool:
    """True when every weight file `model` needs (and the lead-vocal model, if asked) is on disk."""
    if model in ROFORMER:
        roformer = _roformer()
        return roformer.is_downloaded(model) and (not lead or roformer.is_downloaded(LEAD_MODEL))
    try:
        import yaml
        from demucs.hf import DEFAULT_NAMESPACE, hf_repo_name
        from huggingface_hub import try_to_load_from_cache

        repo = f"{DEFAULT_NAMESPACE}/{hf_repo_name(model)}"
        spec_path = try_to_load_from_cache(repo, f"{model}.yaml")
        if not isinstance(spec_path, str):
            return False
        with open(spec_path) as fh:
            sigs = yaml.safe_load(fh).get("models", [])
        return bool(sigs) and all(
            isinstance(try_to_load_from_cache(repo, f"{sig}.safetensors"), str) for sig in sigs)
    except Exception:  # noqa: BLE001
        return False


def preload(model: str, device: str = "auto", lead: bool = False):
    """Download (if needed) and load a model so the first song doesn't wait for it."""
    if model in ROFORMER:
        roformer = _roformer()
        for name in (model, LEAD_MODEL) if lead else (model,):
            roformer.download(name)
            roformer.verify(name)
        return
    with _lock:
        _get_separator(model, pick_device(device))


def _amp(dev: str):
    """Half precision on GPUs: about 1.6x faster for RoFormer, output within -73 dB of full precision."""
    import contextlib

    import torch

    return torch.autocast(device_type=dev, dtype=torch.float16) if dev in ("mps", "cuda") else contextlib.nullcontext()


def _separate_roformer(audio: np.ndarray, sr: int, model: str, dev: str, lead: bool,
                       progress: Callable[[float], None] | None) -> dict:
    import torch

    from .audio_io import resample

    roformer = _roformer()
    x = audio if sr == roformer.SR else np.stack([resample(c, sr, roformer.SR) for c in audio])
    names = (model, LEAD_MODEL) if lead else (model,)
    for name in names:  # first use on a new Mac: fetch the weights (verified against fingerprints)
        if not roformer.is_downloaded(name):
            log.info("downloading %s", name)
            roformer.download(name)

    def run(dev: str) -> dict:
        out = {}
        for k, name in enumerate(names):
            net = roformer.load(name, dev)
            try:
                with _amp(dev):
                    est = roformer.separate(net, x, name, dev, batch_size=4 if dev != "cpu" else 1,
                                            progress=(lambda f, k=k: progress((k + f) / len(names))) if progress else None)
            finally:
                del net
                if dev == "mps":
                    torch.mps.empty_cache()
            if not np.isfinite(est).all():
                raise RuntimeError("non-finite output")
            if k == 0:
                out["vocals"], out["instrumental"] = est, (x - est).astype(np.float32)
            else:
                # The lead model is fed the whole mix, as it was trained: on vocals alone it dropped
                # parts of the lead (Love To Lay: 125 of 277 lyric words heard, vs 167 from the mix).
                out["lead"] = est
        return out

    with _lock:
        try:
            return {**run(dev), "device": dev}
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - GPU path can fail; CPU always works
            if dev == "cpu":
                raise
            log.warning("RoFormer on %s failed (%s); retrying on CPU", dev, exc)
            return {**run("cpu"), "device": "cpu"}


def separate(audio: np.ndarray, sr: int, model: str = "htdemucs_ft", device: str = "auto",
             progress: Callable[[float], None] | None = None, lead: bool = False) -> dict:
    """Split a (2, n) float32 mix into vocals and instrumental.

    Returns {"vocals": (2, n), "instrumental": (2, n), "sr", "device", "model"}; with lead=True and a
    RoFormer model also {"lead": the lead singer on their own}.
    """
    import torch

    if model not in MODELS and model not in ROFORMER:
        model = FALLBACK
    dev = pick_device(device)
    if model in ROFORMER:
        roformer = _roformer()
        try:
            out = _separate_roformer(audio, sr, model, dev, lead, progress)
            return {**out, "sr": roformer.SR, "model": model, "lead_model": LEAD_MODEL if lead else None}
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - never fail an import over the new model: use Demucs
            log.warning("RoFormer separation unavailable (%s); using %s", exc, FALLBACK)
            model = FALLBACK

    def run(dev: str):
        sep = _get_separator(model, dev)

        def cb(info: dict):
            if progress is None or info.get("state") != "end":
                return
            n_models = max(1, int(info.get("models", 1)))
            idx = int(info.get("model_idx_in_bag", 0))
            length = max(1, int(info.get("audio_length", 1)))
            seg = int(sep.samplerate * 7.8)
            frac = min(1.0, (int(info.get("segment_offset", 0)) + seg) / length)
            progress(min(1.0, (idx + frac) / n_models))

        sep.update_parameter(callback=cb)
        wav = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))
        _, stems = sep.separate_tensor(wav, sr)
        vocals = stems["vocals"]
        inst = sum(v for k, v in stems.items() if k != "vocals")
        return vocals.cpu().numpy(), inst.cpu().numpy(), sep.samplerate

    used = dev
    with _lock:
        try:
            vocals, inst, out_sr = run(dev)
            if not (np.isfinite(vocals).all() and np.isfinite(inst).all()):
                raise RuntimeError("non-finite output")
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - GPU path can fail; CPU always works
            if dev == "cpu":
                raise
            log.warning("separation on %s failed (%s); retrying on CPU", dev, exc)
            used = "cpu"
            vocals, inst, out_sr = run("cpu")
    return {"vocals": vocals.astype(np.float32), "instrumental": inst.astype(np.float32),
            "sr": out_sr, "device": used, "model": model}
