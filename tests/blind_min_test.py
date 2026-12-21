"""Pitch (blind) needs about 30 s of voiced blind singing before it shows (profile.BLIND_MIN_VOICED)."""
from pitchline import profile
t = lambda voiced: {"feedback": "blind", "created": 100.0, "song_id": "s1", "voiced": voiced, "inTune": 60.0}
assert profile.blind_pitch([t(168)], 0) is None, "a few seconds must not count"
r = profile.blind_pitch([t(profile.BLIND_MIN_VOICED)], 0)
assert r is not None and r["value"] == 60.0, r
print("ok")
