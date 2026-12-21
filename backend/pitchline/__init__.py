"""Pitchline: a local singing-practice studio.

Splits songs into vocals + instrumental, extracts the reference melody, key and lyrics,
and serves a web UI that scores your singing against the original.
"""

__version__ = "0.2.0"
APP_NAME = "Pitchline"
# Bump when the analysis.json format or algorithms change in a way that needs re-analysis.
ANALYSIS_VERSION = 5  # 5: CREPE-full+RMVPE melody blend (harmonies), quiet singing kept, word alignment v2; 4: RMVPE melody (fewer false notes), every lyric word timed by forced alignment; 3: Mel-Band RoFormer
