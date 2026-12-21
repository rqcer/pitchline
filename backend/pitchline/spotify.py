"""Spotify Web API access (Authorization Code + PKCE, no client secret).

Spotify is used for your library (Liked Songs, Top Tracks) and track metadata only:
the Web API does not provide audio, so the audio itself comes from files you own.
Tokens are stored in the app's data folder, readable only by you.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import Paths, Settings, write_json_atomic

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = "user-library-read user-top-read"
# The redirect URI to register in the Spotify Developer Dashboard. With PKCE, Spotify accepts any
# port on a registered loopback redirect, so login still works if Pitchline runs on another port.
REGISTERED_REDIRECT = "http://127.0.0.1:8765/callback"
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9]{16,64}$")


class SpotifyError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def simplify_track(t: dict) -> dict | None:
    if not t or not t.get("id") or t.get("type", "track") != "track":
        return None
    album = t.get("album") or {}
    images = album.get("images") or []
    image = None
    if images:  # prefer ~300px art
        image = sorted(images, key=lambda im: abs((im.get("width") or 300) - 300))[0].get("url")
    return {
        "id": t["id"],
        "title": t.get("name") or "",
        "artists": [a.get("name", "") for a in (t.get("artists") or []) if a.get("name")],
        "album": album.get("name") or "",
        "image": image,
        "duration": round((t.get("duration_ms") or 0) / 1000.0, 2),
        "isrc": (t.get("external_ids") or {}).get("isrc"),
        "explicit": bool(t.get("explicit")),
    }


class Spotify:
    def __init__(self, paths: Paths, settings: Settings):
        self.paths = paths
        self.settings = settings
        self.token_path = paths.data / "spotify_token.json"
        self.liked_path = paths.cache / "spotify_liked.json"
        self._pending: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._token: dict | None = None
        if self.token_path.exists():
            try:
                self._token = json.loads(self.token_path.read_text())
            except (OSError, ValueError):
                self._token = None

    # ---- auth -----------------------------------------------------------------------------
    @property
    def client_id(self) -> str:
        return (self.settings.get("spotify_client_id") or "").strip()

    def login_url(self, port: int) -> str:
        if not self.client_id:
            raise SpotifyError("Add your Spotify Client ID in Settings first.")
        verifier = _b64url(secrets.token_bytes(64))
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        state = secrets.token_urlsafe(16)
        redirect = f"http://127.0.0.1:{port}/callback"
        with self._lock:
            now = time.time()
            self._pending = {k: v for k, v in self._pending.items() if now - v["at"] < 900}
            self._pending[state] = {"verifier": verifier, "redirect": redirect, "at": now}
        q = {"client_id": self.client_id, "response_type": "code", "redirect_uri": redirect,
             "code_challenge_method": "S256", "code_challenge": challenge, "state": state,
             "scope": SCOPES}
        return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"

    def handle_callback(self, code: str | None, state: str | None, error: str | None) -> None:
        if error:
            if error == "access_denied":
                raise SpotifyError("The Spotify sign-in was cancelled, so nothing was connected.")
            raise SpotifyError(f"Spotify login was not completed ({error}).")
        with self._lock:
            pending = self._pending.pop(state or "", None)
        if not pending or not code:
            raise SpotifyError("This login link expired. Start the Spotify connection again from Pitchline.")
        tok = self._token_request({"grant_type": "authorization_code", "code": code,
                                   "redirect_uri": pending["redirect"], "client_id": self.client_id,
                                   "code_verifier": pending["verifier"]})
        self._store_token(tok)

    def _token_request(self, form: dict) -> dict:
        data = urllib.parse.urlencode(form).encode()
        req = urllib.request.Request(TOKEN_URL, data=data, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")
            try:
                detail = json.loads(body).get("error_description") or body
            except ValueError:
                detail = body
            status = 401 if exc.code in (400, 401) else 503  # 400/401: bad, revoked or expired grant
            raise SpotifyError(f"Spotify refused the token request: {detail}", status) from exc
        except urllib.error.URLError as exc:
            raise SpotifyError(f"Could not reach Spotify: {exc.reason}", 503) from exc

    def _store_token(self, tok: dict):
        old_refresh = (self._token or {}).get("refresh_token")
        self._token = {
            "access_token": tok["access_token"],
            "refresh_token": tok.get("refresh_token") or old_refresh,
            "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60,
            "scope": tok.get("scope", ""),
        }
        write_json_atomic(self.token_path, self._token)
        try:
            os.chmod(self.token_path, 0o600)
        except OSError:
            pass

    def _access_token(self) -> str:
        if not self._token:
            raise SpotifyError("Not connected to Spotify.", 401)
        if time.time() >= self._token.get("expires_at", 0):
            if not self._token.get("refresh_token"):
                raise SpotifyError("Spotify session expired; connect again.", 401)
            try:
                tok = self._token_request({"grant_type": "refresh_token",
                                           "refresh_token": self._token["refresh_token"],
                                           "client_id": self.client_id})
            except SpotifyError as exc:
                if exc.status == 401:  # revoked, or past Spotify's 6-month sign-in limit
                    self.logout()
                    raise SpotifyError("Your Spotify sign-in has expired (Spotify asks you to sign in "
                                       "again every 6 months). Click Connect Spotify.", 401) from exc
                raise
            self._store_token(tok)
        return self._token["access_token"]

    def connected(self) -> bool:
        return bool(self._token and self._token.get("refresh_token"))

    def logout(self):
        self._token = None
        for p in (self.token_path, self.liked_path):
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    # ---- API ------------------------------------------------------------------------------
    def get(self, path: str, params: dict | None = None, _retry: int = 0) -> dict:
        url = f"{API}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._access_token()}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and _retry < 1 and self._token:
                self._token["expires_at"] = 0  # force a refresh
                return self.get(path, params, _retry + 1)
            if exc.code == 429 and _retry < 3:
                wait = min(10.0, float(exc.headers.get("Retry-After", "2") or 2))
                time.sleep(wait)
                return self.get(path, params, _retry + 1)
            body = exc.read().decode(errors="replace")[:300]
            if exc.code == 403:
                raise SpotifyError(
                    "Spotify denied access (403). Personal apps only work when the account that "
                    "created the app in the Spotify Developer Dashboard has Premium. If you signed in "
                    "with a different Spotify account, add it under User Management there.",
                    403) from exc
            raise SpotifyError(f"Spotify API error {exc.code}: {body}", exc.code) from exc
        except urllib.error.URLError as exc:
            raise SpotifyError(f"Could not reach Spotify: {exc.reason}", 503) from exc

    def me(self) -> dict:
        d = self.get("/me")
        images = d.get("images") or []
        return {"id": d.get("id"), "name": d.get("display_name") or d.get("id"),
                "image": images[0]["url"] if images else None}

    def liked(self, refresh: bool = False, limit_total: int = 5000) -> dict:
        if not refresh and self.liked_path.exists():
            try:
                cached = json.loads(self.liked_path.read_text())
                if time.time() - cached.get("fetched_at", 0) < 6 * 3600:
                    return cached
            except (OSError, ValueError):
                pass
        tracks, offset, total = [], 0, None
        while offset < limit_total:
            page = self.get("/me/tracks", {"limit": 50, "offset": offset})
            items = page.get("items") or []
            total = page.get("total", total)
            for it in items:
                t = simplify_track(it.get("track") or {})
                if t:
                    t["added_at"] = it.get("added_at")
                    tracks.append(t)
            if not page.get("next") or not items:
                break
            offset += len(items)
        data = {"tracks": tracks, "total": total or len(tracks), "fetched_at": time.time()}
        write_json_atomic(self.liked_path, data)
        return data

    def top(self, time_range: str = "medium_term") -> list[dict]:
        page = self.get("/me/top/tracks", {"limit": 50, "time_range": time_range})
        return [t for t in (simplify_track(x) for x in page.get("items") or []) if t]

    def search(self, query: str) -> list[dict]:
        page = self.get("/search", {"q": query, "type": "track", "limit": 10})
        return [t for t in (simplify_track(x) for x in (page.get("tracks") or {}).get("items") or []) if t]
