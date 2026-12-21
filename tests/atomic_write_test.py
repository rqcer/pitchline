"""write_json_atomic: two threads saving the same file at once never fail and never leave a torn file."""
import json
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from pitchline.config import write_json_atomic  # noqa: E402


def test_concurrent_writes():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "analysis.json"
        errors = []

        def writer(tag):
            try:
                for i in range(150):
                    write_json_atomic(p, {"who": tag, "i": i, "pad": "x" * 2000})
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))

        ts = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert not errors, errors[:2]
        d = json.loads(p.read_text())
        assert d["i"] == 149 and len(d["pad"]) == 2000
        assert not list(Path(tmp).glob("*.tmp")), "temp files left behind"


if __name__ == "__main__":
    test_concurrent_writes()
    print("atomic write test passed")
