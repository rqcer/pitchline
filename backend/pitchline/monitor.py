"""Hear yourself through the Mac's headphone jack with a few milliseconds of delay (native/pitchline-monitor.swift).

Chromium's microphone path is 20–40 ms late, too slow to hear your own voice dry, so the engine runs one
long-lived CoreAudio helper that plays the mic straight to the headphones, with a little reverb. It talks JSON
lines over stdin/stdout. This module builds and keeps that helper, sends one command at a time, and never lets
a helper problem reach the engine: failures come back as an error in the status instead.

The engine never opens the mic by itself: monitoring runs only after PUT /api/monitor {"on": true}, and stops on
{"on": false} or when the engine shuts down. The helper also exits when the engine goes away (its stdin closes).
"""

from __future__ import annotations

import json
import logging
import math
import os
import platform
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

HELPER = "pitchline-monitor"
_BACKEND = Path(__file__).resolve().parent.parent
_SOURCE = _BACKEND / "native" / "pitchline-monitor.swift"
HELPER_COMMAND: list[str] | None = None   # tests: run this instead of the compiled helper

# Saved in settings as "native_monitor". output/input "" = the Mac's headphone jack / the system's default mic.
DEFAULTS = {"on": False, "level": 0.8, "echo": 0.25, "frames": 16, "output": "", "input": ""}
_build_lock = threading.Lock()


def helper_path(data_dir: str | Path | None) -> Path | None:
    """The compiled helper: shipped with the app (backend/bin), or built once into the data folder (like
    wordsync's speech helper)."""
    if sys.platform != "darwin":  # CoreAudio: macOS only (elsewhere you hear yourself through your mic's jack)
        return None
    bundled = _BACKEND / "bin" / HELPER
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return bundled
    if data_dir is None:
        return None
    built = Path(data_dir) / "bin" / HELPER
    with _build_lock:
        fresh = built.is_file() and (not _SOURCE.exists() or built.stat().st_mtime >= _SOURCE.stat().st_mtime)
        if fresh and os.access(built, os.X_OK):
            return built
        swiftc = shutil.which("swiftc") or ("/usr/bin/swiftc" if Path("/usr/bin/swiftc").exists() else None)
        if not swiftc or not _SOURCE.exists():
            return None
        built.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run([swiftc, "-O", "-parse-as-library", "-target", f"{platform.machine()}-apple-macos26.0",
                            "-o", str(built), str(_SOURCE)], check=True, capture_output=True, timeout=600)
            return built
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("could not build the monitor helper: %s", e)
            return None


def clean(cfg) -> dict:
    """Saved or requested settings, made safe (unknown keys dropped, numbers clamped). Raises ValueError."""
    cfg = cfg if isinstance(cfg, dict) else {}
    out = dict(DEFAULTS)
    if "on" in cfg:
        out["on"] = bool(cfg["on"])
    for key, hi in (("level", 2.0), ("echo", 1.0)):
        if cfg.get(key) is not None:
            v = float(cfg[key])
            if isinstance(cfg[key], bool) or not math.isfinite(v):
                raise ValueError(f"{key} must be a number")
            out[key] = round(min(hi, max(0.0, v)), 3)
    if cfg.get("frames") is not None:
        f = float(cfg["frames"])
        if isinstance(cfg["frames"], bool) or not math.isfinite(f):
            raise ValueError("frames must be a number")
        out["frames"] = min(512, max(16, int(f)))
    for key in ("output", "input"):
        if cfg.get(key) is not None:
            out[key] = str(cfg[key]).strip()[:300]
    return out


class NativeMonitor:
    def __init__(self, settings, data_dir: str | Path):
        self._settings = settings
        self._data_dir = Path(data_dir)
        self._lock = threading.RLock()      # one command at a time; guards the process
        self._proc: subprocess.Popen | None = None
        self._replies: queue.Queue = queue.Queue()
        self._id = 0
        self.running = False
        self.error: str | None = None       # the last problem, for the UI
        self.code: str | None = None        # its kind: speakers, device_lost, timeout, helper, unavailable, ...

    # ---- the helper process ----

    def _argv(self) -> list[str] | None:
        if HELPER_COMMAND:
            return list(HELPER_COMMAND)
        path = helper_path(self._data_dir)
        return [str(path)] if path else None

    def _ensure(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._proc = None
        argv = self._argv()
        if not argv:
            self._fail("unavailable", "Live monitoring needs Apple's command line developer tools to build its helper.")
            return False
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, bufsize=1)
        except OSError as e:
            self._fail("unavailable", f"Couldn't start the live monitor helper ({e}).")
            return False
        self._proc, self._replies = proc, queue.Queue()
        threading.Thread(target=self._read, args=(proc, self._replies), name="monitor-helper", daemon=True).start()
        return True

    def _read(self, proc: subprocess.Popen, replies: queue.Queue):
        try:
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "event" in msg:
                    self._on_event(msg)
                else:
                    replies.put(msg)
        except (OSError, ValueError):
            pass
        replies.put(None)   # the helper exited
        if proc is self._proc and self.running:
            self.running = False
            self._fail("helper", "Live monitoring stopped unexpectedly.")

    def _on_event(self, msg: dict):
        if msg.get("event") == "stopped":   # e.g. the headphones were unplugged: the helper stopped itself
            self.running = False
            self._fail(msg.get("code") or "stopped", msg.get("error") or "Live monitoring stopped.")
        log.info("monitor helper: %s", msg.get("event"))

    def _fail(self, code: str, message: str):
        self.code, self.error = code, message

    def _kill(self):
        proc, self._proc = self._proc, None
        self.running = False
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass

    def command(self, cmd: dict, timeout: float = 5.0) -> dict:
        """Send one command and wait for its reply. Never raises: problems come back as {"ok": False, ...}."""
        with self._lock:
            if not self._ensure():
                return {"ok": False, "error": self.error, "code": self.code}
            self._id += 1
            rid = self._id
            try:
                self._proc.stdin.write(json.dumps({**cmd, "id": rid}) + "\n")
                self._proc.stdin.flush()
            except (OSError, ValueError, AttributeError):
                self._kill()
                return {"ok": False, "error": "The live monitor helper stopped unexpectedly.", "code": "helper"}
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    self._kill()   # a stuck helper might still hold the mic: a fresh one starts next time
                    return {"ok": False, "error": "The live monitor helper didn't answer.", "code": "timeout"}
                try:
                    msg = self._replies.get(timeout=left)
                except queue.Empty:
                    continue
                if msg is None:
                    self._proc = None
                    self.running = False
                    return {"ok": False, "error": "The live monitor helper stopped unexpectedly.", "code": "helper"}
                if msg.get("id") == rid:
                    return msg
                # otherwise: a late reply to a command that already timed out

    def shutdown(self):
        """Engine shutdown: stop monitoring and let the helper exit (closing its stdin is enough)."""
        with self._lock:
            proc, self._proc = self._proc, None
            self.running = False
        if proc is None:
            return
        try:
            proc.stdin.write('{"cmd":"stop"}\n')
            proc.stdin.close()
            proc.wait(timeout=2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass

    # ---- what the routes use ----

    def config(self) -> dict:
        try:
            return clean(self._settings.get("native_monitor"))
        except (TypeError, ValueError):
            return dict(DEFAULTS)

    def state(self) -> dict:
        """Status, devices and the expected (or measured) round-trip latency."""
        cfg = self.config()
        out = {"settings": cfg, "on": cfg["on"], "available": False, "running": False, "ready": False,
               "latency_ms": None, "latency": None, "warnings": [], "status": None, "devices": []}
        with self._lock:
            status = self.command({"cmd": "status"})
            if status.get("ok"):
                out["available"] = True
                self.running = bool(status.get("running"))
                out["status"] = status
                devices = self.command({"cmd": "list"})
                out["devices"] = devices.get("devices", []) if devices.get("ok") else []
                if self.running:
                    out["ready"] = True
                    out["latency_ms"], out["latency"] = status.get("latency_ms"), status.get("latency")
                    out["warnings"] = status.get("warnings") or []
                else:   # what starting would give, from device properties (no audio opened)
                    est = self.command({"cmd": "estimate", "input": cfg["input"], "output": cfg["output"],
                                        "frames": cfg["frames"]})
                    out["ready"] = bool(est.get("ok"))
                    out["latency_ms"], out["latency"] = est.get("latency_ms"), est.get("latency")
                    out["warnings"] = est.get("warnings") or []
                    if not est.get("ok"):
                        out["not_ready"] = {"code": est.get("code"), "error": est.get("error")}
            out["running"] = self.running
            out["error"], out["code"] = self.error, self.code
        return out

    def apply(self, body: dict) -> tuple[bool, dict]:
        """Change settings and start, adjust or stop monitoring. Returns (ok, state); not ok = it couldn't start."""
        with self._lock:
            cfg = self.config()
            new = clean({**cfg, **{k: body[k] for k in DEFAULTS if k in body}})
            ok = True
            if new["on"]:
                moved = any(new[k] != cfg[k] for k in ("input", "output", "frames"))
                reply = None
                if self.running and not moved:   # just the level or echo: no restart, no gap
                    reply = self.command({"cmd": "set", "level": new["level"], "echo": new["echo"]})
                    if not (reply.get("ok") and reply.get("running")):
                        reply = None             # it wasn't running after all
                if reply is None:
                    reply = self.command({"cmd": "start", **{k: new[k] for k in ("input", "output", "frames", "level", "echo")}},
                                         timeout=10)
                self.running = ok = bool(reply.get("ok") and reply.get("running"))
                if ok:
                    self.error = self.code = None
                else:
                    new["on"] = False
                    self._fail(reply.get("code") or "error", reply.get("error") or "Live monitoring couldn't start.")
            else:
                if self._proc is not None:
                    self.command({"cmd": "stop"})
                self.running = False
                self.error = self.code = None
            self._settings.update({"native_monitor": new})
            return ok, self.state()
