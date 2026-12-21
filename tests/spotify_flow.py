"""Offline test of the Spotify connection flow: login URL, callback, token refresh, errors.

Spotify itself is replaced by a fake (no network, no real account). Run with the dev venv:
    .venv/bin/python tests/spotify_flow.py
"""

import base64
import hashlib
import http.client
import io
import json
import stat
import sys
import tempfile
import urllib.error
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from pitchline import spotify as sp_mod  # noqa: E402
from pitchline.config import Paths  # noqa: E402
from pitchline.server import create_app  # noqa: E402

CLIENT_ID = "0123456789abcdef0123456789abcdef"
H = {"X-Pitchline": "1"}


class FakeSpotify:
    """Stands in for accounts.spotify.com and api.spotify.com."""

    def __init__(self):
        self.token_forms = []
        self.token_error = None      # (status, body) to fail the token endpoint
        self.api_status = {}         # path -> forced HTTP status
        self.issued = 0

    def _resp(self, payload):
        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return R(json.dumps(payload).encode())

    def _err(self, url, code, payload):
        hdrs = http.client.HTTPMessage()
        hdrs["Retry-After"] = "0"
        return urllib.error.HTTPError(url, code, "err", hdrs, io.BytesIO(json.dumps(payload).encode()))

    def urlopen(self, req, timeout=None):
        url = req.full_url
        if url.startswith(sp_mod.TOKEN_URL):
            form = dict(urllib.parse.parse_qsl(req.data.decode()))
            self.token_forms.append(form)
            if self.token_error:
                raise self._err(url, *self.token_error)
            self.issued += 1
            return self._resp({"access_token": f"AT{self.issued}", "token_type": "Bearer",
                               "expires_in": 3600, "refresh_token": f"RT{self.issued}",
                               "scope": sp_mod.SCOPES})
        path = urllib.parse.urlparse(url).path.replace("/v1", "", 1)
        assert req.headers.get("Authorization", "").startswith("Bearer AT"), req.headers
        if path in self.api_status:
            raise self._err(url, self.api_status[path], {"error": {"status": self.api_status[path]}})
        if path == "/me":
            return self._resp({"id": "user1", "display_name": "Test Singer", "images": []})
        if path == "/me/tracks":
            track = lambda i: {"id": f"t{i}", "type": "track", "name": f"Song {i}", "duration_ms": 200000 + i,
                               "artists": [{"name": "Artist"}], "explicit": False,
                               "album": {"name": "Album", "images": [{"url": "https://i.scdn.co/x", "width": 300}]}}
            return self._resp({"items": [{"added_at": "2026-12-01T00:00:00Z", "track": track(i)} for i in (1, 2)],
                               "total": 2, "next": None})
        raise AssertionError(f"unexpected Spotify call {url}")


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        check.failed += 1


check.failed = 0


def b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="pl-spotify-test-"))
    fake = FakeSpotify()
    sp_mod.urllib.request.urlopen = fake.urlopen
    app = create_app(Paths(tmp), ROOT / "web", 8765)
    c = TestClient(app, base_url="http://127.0.0.1:8765")

    s = c.get("/api/spotify/status").json()
    check("starts unconfigured", s["configured"] is False and s["connected"] is False)
    check("redirect URI to register", s["redirect_uri"] == "http://127.0.0.1:8765/callback", s["redirect_uri"])

    r = c.put("/api/settings", json={"spotify_client_id": "https://developer.spotify.com/dashboard"}, headers=H)
    check("rejects a pasted URL as Client ID", r.status_code == 400, r.text)
    r = c.put("/api/settings", json={"spotify_client_id": f"  '{CLIENT_ID}' "}, headers=H)
    check("accepts Client ID (trims spaces/quotes)", r.status_code == 200 and r.json()["spotify_client_id"] == CLIENT_ID, r.text)

    url = c.post("/api/spotify/login", json={"external": True}, headers=H).json()["url"]
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    check("authorize endpoint", url.startswith("https://accounts.spotify.com/authorize?"))
    check("authorize params", q["client_id"] == CLIENT_ID and q["response_type"] == "code"
          and q["redirect_uri"] == "http://127.0.0.1:8765/callback" and q["code_challenge_method"] == "S256"
          and q["scope"] == "user-library-read user-top-read" and len(q["state"]) >= 16, q)

    r = c.get("/callback", params={"state": "bogus", "code": "x"})
    check("unknown state is refused", r.status_code == 400 and "expired" in r.text)

    r = c.get("/callback", params={"state": q["state"], "code": "CODE123"})
    check("callback connects", r.status_code == 200 and "Spotify is connected." in r.text, r.text[:200])
    form = fake.token_forms[-1]
    check("token exchange uses PKCE (no secret)", form.get("grant_type") == "authorization_code"
          and form.get("code") == "CODE123" and form.get("client_id") == CLIENT_ID
          and form.get("redirect_uri") == q["redirect_uri"] and "client_secret" not in form, form)
    check("verifier matches challenge", b64url(hashlib.sha256(form["code_verifier"].encode()).digest()) == q["code_challenge"])
    tok_path = tmp / "spotify_token.json"
    check("token stored privately", tok_path.exists() and stat.S_IMODE(tok_path.stat().st_mode) == 0o600)

    s = c.get("/api/spotify/status").json()
    check("status shows the account", s["connected"] and s["user"]["name"] == "Test Singer", s)

    liked = c.get("/api/spotify/liked?refresh=true").json()
    t = liked["tracks"][0] if liked.get("tracks") else {}
    check("liked songs load", liked.get("total") == 2 and t.get("title") == "Song 1" and t.get("artists") == ["Artist"]
          and t.get("duration") == 200.0 and t.get("image") == "https://i.scdn.co/x", liked)

    # An expired access token refreshes silently (PKCE refresh: client_id, no secret).
    spotify = app.state.spotify
    spotify._token["expires_at"] = 0
    s = c.get("/api/spotify/status").json()
    form = fake.token_forms[-1]
    check("expired access token refreshes", s["connected"] and form.get("grant_type") == "refresh_token"
          and form.get("refresh_token") == "RT1" and form.get("client_id") == CLIENT_ID and "client_secret" not in form, form)

    fake.api_status["/me/tracks"] = 403
    r = c.get("/api/spotify/liked?refresh=true")
    check("403 explains Premium / User Management", r.status_code == 403 and "Premium" in r.json()["detail"], r.text)
    fake.api_status.clear()

    # Spotify's 6-month limit: the refresh token stops working -> clean "connect again".
    spotify._token["expires_at"] = 0
    fake.token_error = (400, {"error": "invalid_grant", "error_description": "Refresh token revoked"})
    s = c.get("/api/spotify/status").json()
    check("revoked sign-in asks to reconnect", not s["connected"] and "expired" in (s.get("error") or ""), s)
    check("revoked token is deleted", not tok_path.exists())
    s = c.get("/api/spotify/status").json()
    check("stays disconnected without retrying", not s["connected"] and "error" not in s, s)

    # A Spotify outage during refresh must not sign you out.
    fake.token_error = None
    url = c.post("/api/spotify/login", json={"external": True}, headers=H).json()["url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["state"]
    c.get("/callback", params={"state": state, "code": "C2"})
    spotify._token["expires_at"] = 0
    fake.token_error = (503, {"error": "server_error"})
    s = c.get("/api/spotify/status").json()
    check("outage keeps the sign-in", tok_path.exists() and spotify.connected(), s)
    fake.token_error = None

    url = c.post("/api/spotify/login", json={"external": True}, headers=H).json()["url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["state"]
    r = c.get("/callback", params={"state": state, "error": "access_denied"})
    check("cancelled sign-in is explained", r.status_code == 400 and "cancelled" in r.text)

    r = c.put("/api/settings", json={"spotify_client_id": "fedcba9876543210fedcba9876543210"}, headers=H)
    s = c.get("/api/spotify/status").json()
    check("new Client ID signs out the old app", r.status_code == 200 and not s["connected"] and not tok_path.exists(), s)

    r = c.post("/api/spotify/login", json={"external": True})
    check("login needs the app header", r.status_code == 403)

    print(f"\n{'ALL PASS' if not check.failed else str(check.failed) + ' FAILED'}")
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
