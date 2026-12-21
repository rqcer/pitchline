"""Windows support, checked on any OS: run.py's setup plan (venv paths, PyTorch build choice, step order), the
engine's Windows data folder, the Mac-only helpers standing down off macOS, the UTF-8 restart rule and the
port check. Fast, no network, no installs. Run with the app's python."""
import os
import socket
import sys
import tempfile
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from pitchline import __main__ as entry  # noqa: E402
from pitchline import config, monitor, wordsync  # noqa: E402

spec = spec_from_file_location("pitchline_run", ROOT / "run.py")
run = module_from_spec(spec)
spec.loader.exec_module(run)

CU = "https://download.pytorch.org/whl/cu132"

# The environment's Python
assert run.venv_python(Path(".venv"), "nt").parts[-2:] == ("Scripts", "python.exe")
assert run.venv_python(Path(".venv"), "posix").parts[-2:] == ("bin", "python")

# Pins come from requirements.txt
assert run.pinned("torch") == "2.15.0", run.pinned("torch")
assert run.pinned("torchaudio") == "2.11.1"  # not confused with torch
assert run.pinned("no-such-package") is None

# Which PyTorch build
assert run.torch_variant("win32", cpu=False, nvidia=True, index=CU) == CU
assert run.torch_variant("linux", cpu=False, nvidia=True, index=CU) == CU
assert run.torch_variant("win32", cpu=True, nvidia=True, index=CU) == "default"
assert run.torch_variant("win32", cpu=False, nvidia=False, index=CU) == "default"
assert run.torch_variant("darwin", cpu=False, nvidia=True, index=CU) == "default"
assert run.cuda_requirement("2.15.0", CU) == "torch==2.15.0+cu132"
assert run.cuda_requirement("2.15.0", CU + "/") == "torch==2.15.0+cu132"
assert run.cuda_requirement("2.15.0", "https://mirror.example/torch") == "torch==2.15.0"
assert run.stamp_text(run.REQS, "default") != run.stamp_text(run.REQS, CU)

# Setup steps on Windows with an NVIDIA card: venv, pip, CUDA torch (optional, before requirements), requirements
steps = run.setup_steps(Path("C:/Python314/python.exe"), Path(".venv"), CU, "2.15.0", fresh=True, os_name="nt")
labels = [s[2] for s in steps]
cmds = [s[0] for s in steps]
assert len(steps) == 4, labels
assert cmds[0][1:4] == ["-m", "venv", "--clear"] and steps[0][1] is False
assert cmds[1][0].endswith("python.exe") and "pip" in cmds[1] and "--upgrade" in cmds[1]
assert "torch==2.15.0+cu132" in cmds[2] and cmds[2][-2:] == ["--index-url", CU] and steps[2][1] is True
assert cmds[3][-2:] == ["-r", str(run.REQS)] and steps[3][1] is False
# ...and on a Mac, or with --cpu, or an existing venv: no CUDA step, no venv step
steps = run.setup_steps(Path("/usr/bin/python3"), Path(".venv"), "default", "2.15.0", fresh=False, os_name="posix")
assert len(steps) == 2 and not any("--index-url" in s[0] for s in steps)
assert steps[0][0][0].endswith("bin/python")

# Engine port for the "already running" message
assert run.engine_port(["--port", "8790"]) == 8790
assert run.engine_port(["--port=8791"]) == 8791
assert run.engine_port(["--log-level", "debug"]) == 8765

# The engine's data folder on Windows (and unchanged on a Mac)
real_platform = sys.platform
try:
    sys.platform = "win32"
    old = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = r"C:\Users\someone\AppData\Local"
    try:
        assert config.default_home() == Path(r"C:\Users\someone\AppData\Local") / "Pitchline", config.default_home()
    finally:
        if old is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old
    # Mac-only helpers stand down off macOS (no attempt to build Swift there)
    assert wordsync.helper_path() is None
    with tempfile.TemporaryDirectory() as tmp:
        assert monitor.helper_path(tmp) is None
    sys.platform = "darwin"
    assert config.default_home() == Path.home() / "Library" / "Application Support" / "Pitchline"
finally:
    sys.platform = real_platform

# UTF-8 restart: only on Windows, only when UTF-8 mode is off, never twice
argv = ["python", "-m", "pitchline", "--open"]
assert entry.utf8_relaunch_cmd("nt", 0, {}, "C:/py/python.exe", argv) == ["C:/py/python.exe", "-X", "utf8",
                                                                            "-m", "pitchline", "--open"]
assert entry.utf8_relaunch_cmd("nt", 1, {}, "py", argv) is None
assert entry.utf8_relaunch_cmd("posix", 0, {}, "py", argv) is None
assert entry.utf8_relaunch_cmd("nt", 0, {"PITCHLINE_UTF8_RELAUNCHED": "1"}, "py", argv) is None

# Port check: a listening socket makes the port busy
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind(("127.0.0.1", 0))
    s.listen()
    busy = s.getsockname()[1]
    assert not entry.port_free("127.0.0.1", busy)
assert entry.port_free("127.0.0.1", busy)

print("windows ok")
