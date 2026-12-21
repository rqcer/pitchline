"""Native live monitor: the CoreAudio helper builds, passes its offline self-test and lists devices (it never
opens audio here: no start, so no mic prompt and no sound); the engine's manager and the /api/monitor routes
work against a fake helper, including refusals, timeouts, crashes and the helper stopping itself."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from pitchline import monitor as mon  # noqa: E402
from pitchline.config import Paths, Settings  # noqa: E402

FAILED = []


def check(label, ok):
    if not ok:
        FAILED.append(label)
    print(("  ok  " if ok else "  FAIL ") + label)


# A stand-in for the helper that speaks the same JSON-lines protocol. FAKE_MODE: normal, speakers (refuses to
# start), slow (never answers status), crash (exits on start), unplug (stops itself 0.2 s after starting).
FAKE = r'''
import json, os, sys, threading
mode = os.environ.get("FAKE_MODE", "normal")
log = os.environ.get("FAKE_LOG")
state = {"running": False}
lock = threading.Lock()
def out(obj):
    with lock:
        sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()
DEVICES = [{"uid": "BuiltInHeadphoneOutputDevice", "name": "External Headphones", "input_channels": 0,
            "output_channels": 2, "transport": "built-in", "headphones": True, "speakers": False},
           {"uid": "K670", "name": "FIFINE K670 Microphone", "input_channels": 2, "output_channels": 0,
            "transport": "usb", "default_input": True}]
LAT = {"total_ms": 7.9, "input_ms": 3.75, "output_ms": 2.9, "ring_ms": 1.25}
REFUSE = {"ok": False, "running": False, "code": "speakers", "error": "Plug your headphones into the Mac's headphone jack first."}
def unplug():
    state["running"] = False
    out({"event": "stopped", "code": "speakers", "error": "The headphones were unplugged, so live monitoring stopped."})
for line in sys.stdin:
    m = json.loads(line)
    if log:
        with open(log, "a") as f: f.write(json.dumps(m) + "\n")
    cmd = m.get("cmd")
    if mode == "slow" and cmd == "status": continue
    if mode == "crash" and cmd == "start": sys.exit(3)
    if cmd == "list": r = {"ok": True, "devices": DEVICES}
    elif cmd == "status": r = {"ok": True, "running": state["running"], **({"latency_ms": 7.4, "latency": LAT} if state["running"] else {})}
    elif cmd == "estimate": r = dict(REFUSE) if mode == "speakers" else {"ok": True, "latency_ms": 7.9, "latency": LAT, "warnings": []}
    elif cmd == "start":
        if mode == "speakers": r = dict(REFUSE)
        else:
            state["running"] = True; r = {"ok": True, "running": True, "latency_ms": 7.4}
            if mode == "unplug": threading.Timer(0.2, unplug).start()
    elif cmd == "set": r = {"ok": True, "running": state["running"]}
    elif cmd == "stop": state["running"] = False; r = {"ok": True, "running": False}
    else: r = {"ok": False, "error": "unknown command"}
    r["id"] = m.get("id"); out(r)
'''


def sent(log: Path) -> list[str]:
    return [json.loads(x)["cmd"] for x in log.read_text().splitlines()] if log.exists() else []


def last(log: Path, cmd: str) -> dict:
    return [json.loads(x) for x in log.read_text().splitlines() if json.loads(x)["cmd"] == cmd][-1]


# ---- the real helper: build, self-test, list (property reads only) ----

def test_real_helper(td: Path):
    t = time.time()
    path = mon.helper_path(td)
    check(f"helper builds ({time.time() - t:.1f} s)", path is not None and path.is_file())
    if not path:
        return
    r = subprocess.run([str(path), "--selftest"], capture_output=True, text=True, timeout=120)
    # the fallback buffer sizes stay healthy too (the default above runs at 16 frames)
    for fr in (32, 64):
        r2 = subprocess.run([str(path), "--selftest"], capture_output=True, text=True, timeout=120,
                            env={**os.environ, "PITCHLINE_SELFTEST_FRAMES": str(fr)})
        check(f"selftest at {fr} frames" + (f": {r2.stderr.strip()}" if r2.returncode else ""), r2.returncode == 0)
    try:
        rep = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        rep = {}
    check("selftest passes" + (f": {r.stderr.strip()}" if r.returncode else ""), r.returncode == 0 and rep.get("ok") is True)
    for c in rep.get("drift", []):
        print(f"       {int(c['in'])}→{int(c['out'])} Hz {c['ppm']:+.0f} ppm: ring+resampler {c['ring_ms_mean']} ms "
              f"(max {c['ring_ms_max']}), {c['dropped']} dropped / {c['repeated']} repeated, step ratio {c['max_step_ratio']}")
    if rep.get("limiter"):
        print(f"       limiter peak {rep['limiter']['peak']:.4f} (ceiling {rep['limiter']['ceiling']:.2f})")
    # The control protocol without ever starting audio. stdin closes at the end: the helper must exit cleanly.
    lines = [{"cmd": "list", "id": 1}, {"cmd": "status", "id": 2}, {"cmd": "estimate", "id": 3},
             {"cmd": "estimate", "id": 4, "output": "no-such-device"}, {"cmd": "nope", "id": 5}]
    r = subprocess.run([str(path)], input="\n".join(json.dumps(x) for x in lines) + "\nnot json\n",
                       capture_output=True, text=True, timeout=30)
    out = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
    check("helper exits cleanly on EOF", r.returncode == 0)
    check("one reply per line, ids echoed", [o.get("id") for o in out] == [1, 2, 3, 4, 5, None])
    devices = out[0].get("devices") if out else None
    check("list returns devices", isinstance(devices, list) and all("uid" in d and "name" in d for d in devices))
    for d in devices or []:
        if d.get("output_channels"):
            lat = d.get("output_latency") or {}
            print(f"       out {d['name']!r}: {d['transport']}, {d['sample_rate']:.0f} Hz, buffer {d['buffer_range']}, "
                  f"latency {lat.get('device')}+{lat.get('safety')}+{lat.get('stream')} frames, "
                  f"source {d.get('data_source')}, headphones={d.get('headphones')} speakers={d.get('speakers')}")
        if d.get("input_channels"):
            lat = d.get("input_latency") or {}
            print(f"       in  {d['name']!r}: {d['transport']}, {d['sample_rate']:.0f} Hz, buffer {d['buffer_range']}, "
                  f"latency {lat.get('device')}+{lat.get('safety')}+{lat.get('stream')} frames, default={d.get('default_input')}")
        if d.get("transport") == "built-in" and d.get("data_source") == "ispk":
            check(f"built-in speakers flagged ({d['name']})", d.get("speakers") is True and d.get("headphones") is False)
    check("status: not running", out[1].get("ok") is True and out[1].get("running") is False)
    est = out[2]
    check("estimate: a latency or a clear refusal", (est.get("ok") and est.get("latency_ms", 0) > 0)
          or (not est.get("ok") and est.get("code") == "speakers" and "headphone" in est.get("error", "")))
    print(f"       default estimate: {est.get('latency_ms') or est.get('code')}")
    speakers = [d for d in devices or [] if d.get("speakers")]
    if speakers:
        r = subprocess.run([str(path)], input=json.dumps({"cmd": "estimate", "output": speakers[0]["uid"]}) + "\n",
                           capture_output=True, text=True, timeout=30)
        check("refuses the speakers as output", json.loads(r.stdout).get("code") == "speakers")
    # The output unit set up exactly as `start` does, initialised but never started (silent), on an idle display
    # output: not the default output, not speakers or headphones someone may be wearing.
    idle = [d for d in devices or [] if d.get("output_channels") and d.get("transport") in ("displayport", "hdmi")
            and not d.get("default_output")]
    if idle:
        r = subprocess.run([str(path), "--probe-output", idle[0]["uid"]], capture_output=True, text=True, timeout=30)
        probe = json.loads(r.stdout or "{}")
        check(f"output unit sets up on {idle[0]['name']!r} ({probe.get('frames')} frames)", probe.get("ok") is True
              and probe.get("frames") == max(32, idle[0]["buffer_range"][0]))
    check("unknown output refused", out[3].get("ok") is False and out[3].get("code") == "output_missing")
    check("unknown command refused", out[4].get("ok") is False)
    check("bad JSON answered", out[5].get("ok") is False)


# ---- the manager, with the fake helper ----

def fake_monitor(td: Path, mode: str, name: str):
    os.environ["FAKE_MODE"] = mode
    log = td / f"{name}.log"
    os.environ["FAKE_LOG"] = str(log)
    settings = Settings(td / f"{name}.json")
    return mon.NativeMonitor(settings, td), settings, log


def test_manager(td: Path):
    m, settings, log = fake_monitor(td, "normal", "normal")
    st = m.state()
    check("state: available, ready, not running", st["available"] and st["ready"] and not st["running"])
    check("state: devices and expected latency", len(st["devices"]) == 2 and st["latency_ms"] == 7.9)
    check("state: defaults", st["settings"] == mon.DEFAULTS)
    ok, st = m.apply({"on": True})
    start = last(log, "start")
    check("on: starts with the defaults", ok and st["running"] and start["frames"] == 16 and start["level"] == 0.8
          and start["echo"] == 0.25 and start["output"] == "" and start["input"] == "")
    check("on: saved", settings.get("native_monitor")["on"] is True)
    check("running: measured latency", st["latency_ms"] == 7.4)
    n = sent(log).count("start")
    ok, st = m.apply({"level": 0.5, "echo": 0.4})
    check("level/echo while running: set, no restart", ok and sent(log).count("start") == n and last(log, "set")["level"] == 0.5)
    ok, st = m.apply({"frames": 64})
    check("frames while running: restart", ok and sent(log).count("start") == n + 1 and last(log, "start")["frames"] == 64)
    ok, st = m.apply({"level": 9, "echo": -1, "frames": 4})
    check("values clamped", st["settings"]["level"] == 2.0 and st["settings"]["echo"] == 0.0 and st["settings"]["frames"] == 16)
    ok, st = m.apply({"on": False})
    check("off: stops and saves", ok and not st["running"] and sent(log)[-4:].count("stop") == 1
          and settings.get("native_monitor")["on"] is False)
    proc = m._proc
    m.shutdown()
    check("shutdown: helper exits", proc is not None and proc.poll() is not None and m._proc is None)

    m, settings, log = fake_monitor(td, "speakers", "speakers")
    ok, st = m.apply({"on": True})
    check("refused start: not ok, message kept, saved off", not ok and st["code"] == "speakers"
          and "headphone" in st["error"] and settings.get("native_monitor")["on"] is False)
    check("refused: not ready until headphones go in", st["ready"] is False and st["not_ready"]["code"] == "speakers")
    m.shutdown()

    m, settings, log = fake_monitor(td, "slow", "slow")
    t = time.time()
    r = m.command({"cmd": "status"}, timeout=0.5)
    check("timeout: reported, not raised", r.get("code") == "timeout" and time.time() - t < 3 and m._proc is None)
    os.environ["FAKE_MODE"] = "normal"
    check("after a timeout a fresh helper answers", m.command({"cmd": "status"}).get("ok") is True)
    m.shutdown()

    m, settings, log = fake_monitor(td, "crash", "crash")
    ok, st = m.apply({"on": True})
    check("helper crash on start: reported, engine fine", not ok and st["code"] == "helper" and not st["running"])
    m.shutdown()

    m, settings, log = fake_monitor(td, "unplug", "unplug")
    ok, st = m.apply({"on": True})
    time.sleep(0.6)
    st = m.state()
    check("helper stops itself (unplugged): shown in state", ok and not st["running"] and st["code"] == "speakers"
          and "unplugged" in (st["error"] or ""))
    m.shutdown()

    saved_cmd, saved_path = mon.HELPER_COMMAND, mon.helper_path
    mon.HELPER_COMMAND, mon.helper_path = None, (lambda d: None)
    try:
        m = mon.NativeMonitor(Settings(td / "none.json"), td)
        st = m.state()
        ok, st2 = m.apply({"on": True})
        check("no helper (no compiler): unavailable, explained", not st["available"] and "developer tools" in (st["error"] or "")
              and not ok and not st2["running"])
    finally:
        mon.HELPER_COMMAND, mon.helper_path = saved_cmd, saved_path


# ---- the routes ----

def asgi(app, method, path, body=None, header=True):
    """One request to the app in-process (the app's Python has no httpx for TestClient)."""
    import asyncio

    async def go():
        raw = json.dumps(body).encode() if body is not None else b""
        headers = [(b"host", b"127.0.0.1"), (b"content-type", b"application/json")] + ([(b"x-pitchline", b"1")] if header else [])
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
                 "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "", "headers": headers,
                 "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80)}
        out, sent_ = {"body": b""}, []

        async def receive():
            if not sent_:
                sent_.append(1)
                return {"type": "http.request", "body": raw, "more_body": False}
            await asyncio.sleep(60)

        async def send(msg):
            if msg["type"] == "http.response.start":
                out["status"] = msg["status"]
            elif msg["type"] == "http.response.body":
                out["body"] += msg.get("body", b"")
        await app(scope, receive, send)
        return out["status"], json.loads(out["body"] or b"null")
    return asyncio.run(go())


def test_routes(td: Path):
    from pitchline import server

    os.environ["FAKE_MODE"] = "normal"
    os.environ["FAKE_LOG"] = str(td / "routes.log")
    app = server.create_app(Paths(td / "data"), Path(__file__).resolve().parents[1] / "web", 8795)
    code, st = asgi(app, "GET", "/api/monitor")
    check("GET /api/monitor", code == 200 and st["available"] and st["settings"]["frames"] == 16 and st["latency_ms"] == 7.9)
    code, _ = asgi(app, "PUT", "/api/monitor", {"on": True}, header=False)
    check("PUT needs the X-Pitchline header", code == 403)
    code, st = asgi(app, "PUT", "/api/monitor", {"on": True, "level": 0.6, "echo": 0.3})
    check("PUT on", code == 200 and st["running"] and st["settings"]["level"] == 0.6)
    code, saved = asgi(app, "GET", "/api/settings")
    check("saved in settings", saved["native_monitor"]["on"] is True and saved["native_monitor"]["echo"] == 0.3)
    code, _ = asgi(app, "PUT", "/api/monitor", {"level": "loud"})
    check("PUT bad level: 400", code == 400)
    code, _ = asgi(app, "PUT", "/api/monitor", [1, 2])
    check("PUT non-object rejected", code in (400, 422))
    code, st = asgi(app, "PUT", "/api/monitor", {"on": False})
    check("PUT off", code == 200 and not st["running"])
    os.environ["FAKE_MODE"] = "speakers"
    app.state.monitor.shutdown()   # the next command starts a fresh (refusing) helper
    code, st = asgi(app, "PUT", "/api/monitor", {"on": True})
    check("PUT on refused: 409 with the reason", code == 409 and "headphone" in st.get("detail", "") and st["code"] == "speakers")
    proc = app.state.monitor._proc
    app.state.monitor.shutdown()
    check("engine shutdown stops the helper", proc is None or proc.poll() is not None)
    app.state.jobs.stop()


def main():
    with tempfile.TemporaryDirectory(prefix="pl-monitor-") as tmp:
        td = Path(tmp)
        print("real helper (no audio opened):")
        test_real_helper(td)
        fake = td / "fake_helper.py"
        fake.write_text(FAKE)
        mon.HELPER_COMMAND = [sys.executable, str(fake)]
        print("manager (fake helper):")
        test_manager(td)
        print("routes (fake helper):")
        test_routes(td)
    print("FAILED: " + ", ".join(FAILED) if FAILED else "all monitor tests passed")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
