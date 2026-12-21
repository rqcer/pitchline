"""monitor.clean rejects non-finite numbers with ValueError (PUT /api/monitor turns that into a 400, not a 500)."""
from pitchline import monitor

for bad in ({"frames": 1e999}, {"frames": float("nan")}, {"level": float("inf")}, {"echo": float("nan")}, {"frames": True}):
    try:
        monitor.clean(bad)
    except ValueError:
        pass
    else:
        raise AssertionError(f"accepted {bad}")
assert monitor.clean({"frames": 16.7})["frames"] == 16
assert monitor.clean({"level": 5})["level"] == 2.0
print("ok")
