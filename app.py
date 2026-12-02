"""Local web UI for new_albums.html. Single user, listens on 127.0.0.1 only.

    python app.py            # then open http://127.0.0.1:8765
    python app.py --port 9000 --no-browser

The CLI (NewAlbumsThisYear.py, with or without --fast) keeps working on its own.
The UI runs that same script as a subprocess, so both always behave the same.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
import warnings
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import tidalapi

from tidal_common import fetch_all, quality_info, release_kind

warnings.filterwarnings("ignore", category=DeprecationWarning)

HERE = Path(__file__).resolve().parent
PAGE = HERE / "new_albums.html"
ARTISTS_PAGE = HERE / "artists.html"
SCRIPT = HERE / "NewAlbumsThisYear.py"
SESSION_FILE = HERE / "tidal_session.json"
FOLLOWED_TTL = 600  # seconds the followed-artist list is cached

_lock = threading.Lock()
_update = {"running": False, "lines": [], "returncode": None}
_tidal = {"session": None, "artists": None, "loaded": 0.0}


def get_session():
    if _tidal["session"] is None:
        session = tidalapi.Session()
        if not SESSION_FILE.exists() or not session.login_session_file(SESSION_FILE):
            raise RuntimeError("Not logged in to TIDAL. Run 'python NewAlbumsThisYear.py' once to log in.")
        _tidal["session"] = session
    return _tidal["session"]


def followed_artists():
    if _tidal["artists"] is None or time.time() - _tidal["loaded"] > FOLLOWED_TTL:
        _tidal["artists"] = fetch_all(get_session().user.favorites.artists)
        _tidal["loaded"] = time.time()
    return _tidal["artists"]


def artist_list():
    """Every followed artist, sorted by name, for the A-Z page."""
    out = []
    for artist in followed_artists():
        try:
            picture = artist.image(160) if getattr(artist, "picture", None) else ""
        except Exception:
            picture = ""
        out.append(
            {
                "name": artist.name or "",
                "app_link": f"tidal://artist/{artist.id}",
                "web_link": f"https://tidal.com/browse/artist/{artist.id}",
                "picture": picture,
            }
        )
    out.sort(key=lambda a: a["name"].casefold())
    return out


def find_artist(name):
    wanted = name.casefold().strip()
    for artist in followed_artists():
        if (artist.name or "").casefold().strip() == wanted:
            return artist
    # Release artist is not followed under this exact name (e.g. a featured main artist)
    found = get_session().search(name, models=[tidalapi.artist.Artist], limit=5)
    for artist in found.get("artists", []):
        if (artist.name or "").casefold().strip() == wanted:
            return artist
    return None


def artist_releases(name):
    """All releases of one artist with no date filter, best quality version of each."""
    artist = find_artist(name)
    if artist is None:
        raise LookupError(f"Artist '{name}' not found on TIDAL.")
    albums = []
    for fetch in (artist.get_albums, artist.get_ep_singles):
        albums.extend(fetch_all(fetch))
    best = {}
    for album in albums:
        if not album.release_date:
            continue
        kind = release_kind(album)
        key = (
            (album.name or "").casefold().strip(),
            (getattr(album, "version", "") or "").casefold().strip(),
            kind,
        )
        rank, label = quality_info(album)
        score = (rank, bool(getattr(album, "explicit", False)))
        if key not in best or score > best[key][0]:
            best[key] = (score, album, kind, label)
    out = []
    for _, album, kind, label in best.values():
        version = getattr(album, "version", None)
        out.append(
            {
                "artist": artist.name,
                "album": album.name + (f" ({version})" if version else ""),
                "kind": kind,
                "date": f"{album.release_date:%Y-%m-%d}",
                "quality": label,
                "genres": [],
                "description": "",
                "app_link": f"tidal://album/{album.id}",
                "web_link": f"https://tidal.com/browse/album/{album.id}",
                "cover": album.image(320) if album.cover else "",
            }
        )
    out.sort(key=lambda a: a["date"], reverse=True)
    return out


def _run_update(fast):
    cmd = [sys.executable, "-u", str(SCRIPT), "--no-open"] + (["--fast"] if fast else [])
    try:
        proc = subprocess.Popen(
            cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
        )
        for line in proc.stdout:
            with _lock:
                _update["lines"].append(line.rstrip())
        code = proc.wait()
    except Exception as e:
        with _lock:
            _update["lines"].append(f"Could not start update: {e}")
        code = -1
    with _lock:
        _update["returncode"] = code
        _update["running"] = False
    _tidal["artists"] = None  # followed list may have changed


class Handler(BaseHTTPRequestHandler):
    server_version = "NewAlbums"

    def log_message(self, fmt, *args):
        pass

    def handle(self):
        # The browser may cancel a request (reload, navigation); that is not an error
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def _send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        # Blocks DNS-rebinding: only accept requests addressed to localhost
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            if not PAGE.exists():
                return self._send(404, b"new_albums.html does not exist yet. Click Update after opening /api/status.", "text/plain")
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if url.path == "/artists":
            if not ARTISTS_PAGE.exists():
                return self._send(404, b"artists.html is missing.", "text/plain")
            return self._send(200, ARTISTS_PAGE.read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/artists":
            try:
                return self._send(200, {"artists": artist_list()})
            except Exception as e:
                return self._send(500, {"error": str(e)})
        if url.path == "/api/status":
            return self._send(200, {"running": _update["running"]})
        if url.path == "/api/update/status":
            since = int(query.get("since", ["0"])[0] or 0)
            with _lock:
                return self._send(
                    200,
                    {
                        "running": _update["running"],
                        "returncode": _update["returncode"],
                        "lines": _update["lines"][since:],
                        "next": len(_update["lines"]),
                    },
                )
        if url.path == "/api/artist-releases":
            name = (query.get("name", [""])[0]).strip()
            if not name:
                return self._send(400, {"error": "name is required"})
            try:
                return self._send(200, {"releases": artist_releases(name)})
            except LookupError as e:
                return self._send(404, {"error": str(e)})
            except Exception as e:
                return self._send(500, {"error": str(e)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        # JSON content type forces a CORS preflight, so other websites cannot trigger an update
        if self.path != "/api/update" or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            fast = bool(json.loads(self.rfile.read(length) or b"{}").get("fast"))
        except ValueError:
            return self._send(400, {"error": "invalid JSON"})
        with _lock:
            if _update["running"]:
                return self._send(409, {"error": "An update is already running."})
            _update.update(running=True, lines=[], returncode=None)
        threading.Thread(target=_run_update, args=(fast,), daemon=True).start()
        self._send(202, {"started": True, "fast": fast})


def main():
    parser = argparse.ArgumentParser(description="Local web UI for new_albums.html")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Serving {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
