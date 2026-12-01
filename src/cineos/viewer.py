"""Serve a read-only director board for one local project."""

from __future__ import annotations

import argparse
import hmac
import json
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from typing import BinaryIO
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .project import Project

_STATIC_DIR = Path(__file__).with_name("static")
_STATIC_TYPES = {
    "": ("index.html", "text/html; charset=utf-8"),
    "board.css": ("board.css", "text/css; charset=utf-8"),
    "board.js": ("board.js", "text/javascript; charset=utf-8"),
}
_MEDIA_TYPES = {
    ".avif": "image/avif", ".gif": "image/gif", ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4",
    ".webm": "video/webm", ".mp3": "audio/mpeg", ".wav": "audio/wav",
    ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".opus": "audio/ogg",
    ".flac": "audio/flac",
}
_RANGE = re.compile(r"bytes=([0-9]{0,20})-([0-9]{0,20})")
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "media-src 'self'; connect-src 'self'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'none'"
)


def _fields(row: dict, *names: str) -> dict:
    return {name: row[name] for name in names if name in row}


def _preview_snapshot(project: Project) -> dict:
    state = project.snapshot()
    return {
        **_fields(state, "project_id", "title", "revision", "stage"),
        "scenes": [
            {
                **_fields(scene, "id", "title"),
                "shots": [
                    _fields(shot, "id", "title", "duration_seconds", "description", "prompt", "dialogue",
                            "camera", "notes", "version", "reference_asset_ids", "adopted_asset_id")
                    for shot in scene["shots"]
                ],
            }
            for scene in state["scenes"]
        ],
        "characters": [_fields(character, "id", "title", "voice_asset_id") for character in state["characters"]],
        "assets": [
            {
                **_fields(asset, "id", "kind", "label", "target", "source_asset_id"),
                "media_type": _MEDIA_TYPES.get(Path(asset["path"]).suffix.lower()),
            }
            for asset in state["assets"]
        ],
        "tasks": [
            _fields(task, "id", "target", "role", "status", "asset_id", "asset_ids", "shot_version")
            for task in state["tasks"]
        ],
    }


def _byte_range(value: str, length: int) -> tuple[int, int] | None:
    match = _RANGE.fullmatch(value)
    if match is None or length < 1:
        return None
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), length - 1) if last else length - 1
    elif last and int(last):
        start = max(0, length - int(last))
        end = length - 1
    else:
        return None
    return (start, end) if 0 <= start <= end else None


class DirectorBoardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, project_dir: Path, port: int):
        self.project = Project.open(project_dir)
        self.token = secrets.token_urlsafe(24)
        self.last_view = time.monotonic()
        super().__init__(("127.0.0.1", port), _BoardHandler)

    @property
    def authority(self) -> str:
        return f"127.0.0.1:{self.server_port}"

    @property
    def url(self) -> str:
        return f"http://{self.authority}/{self.token}/"


class _BoardHandler(BaseHTTPRequestHandler):
    server: DirectorBoardServer

    def log_message(self, format: str, *args: object) -> None:
        # The private preview URL contains a session credential.
        pass

    def do_GET(self) -> None:
        self._read(head=False)

    def do_HEAD(self) -> None:
        self._read(head=True)

    def do_POST(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.end_headers()

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST

    def _read(self, *, head: bool) -> None:
        if self.headers.get("Host") != self.server.authority:
            self.send_error(403)
            return
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.server.authority}":
            self.send_error(403)
            return
        try:
            url = urlsplit(self.path)
        except ValueError:
            self.send_error(400)
            return
        parts = url.path.split("/", 2)
        if (
            url.scheme or url.netloc or len(parts) != 3 or not parts[1].isascii()
            or not hmac.compare_digest(parts[1], self.server.token)
        ):
            self.send_error(404)
            return
        route = parts[2]
        self.server.last_view = time.monotonic()
        if route in _STATIC_TYPES:
            name, media_type = _STATIC_TYPES[route]
            self._body((_STATIC_DIR / name).read_bytes(), media_type, head)
        elif route == "snapshot":
            self._snapshot(head)
        elif route.startswith("asset/") and "/" not in route[6:]:
            self._asset(unquote(route[6:]), "download" in parse_qs(url.query, keep_blank_values=True), head)
        else:
            self.send_error(404)

    def _headers(self, media_type: str, length: int) -> None:
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", _CSP)

    def _body(self, body: bytes, media_type: str, head: bool, status: int = 200) -> None:
        self.send_response(status)
        self._headers(media_type, len(body))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _snapshot(self, head: bool) -> None:
        try:
            state = _preview_snapshot(self.server.project)
        except (OSError, ValueError):
            self._body(b'{"error":"project_unavailable"}', "application/json", head, 503)
            return
        body = json.dumps(state, ensure_ascii=False).encode("utf-8")
        self._body(body, "application/json; charset=utf-8", head)

    def _asset(self, asset_id: str, download: bool, head: bool) -> None:
        try:
            path = self.server.project.resolve_asset(asset_id)
            media_type = _MEDIA_TYPES.get(path.suffix.lower())
            if media_type is None or not path.is_file():
                self.send_error(404)
                return
            with path.open("rb") as source:
                source.seek(0, 2)
                size = source.tell()
                source.seek(0)
                self._write_asset(source, path.name, size, media_type, download, head)
        except (OSError, ValueError, KeyError):
            self.send_error(404)

    def _write_asset(self, source: BinaryIO, name: str, size: int, media_type: str, download: bool, head: bool) -> None:
        range_header = self.headers.get("Range")
        if range_header:
            limits = _byte_range(range_header, size)
            if limits is None:
                self.send_response(416)
                self._headers(media_type, 0)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            start, end = limits
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            source.seek(start)
        else:
            length = size
            self.send_response(200)
        self._headers(media_type, length)
        self.send_header("Accept-Ranges", "bytes")
        if download:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name, safe='')}")
        self.end_headers()
        if head:
            return
        try:
            while length:
                chunk = source.read(min(length, 1024 * 1024))
                if not chunk:
                    return
                self.wfile.write(chunk)
                length -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            # Seeking or closing a player can cancel an in-flight media request.
            pass


def create_server(project_dir: Path, port: int = 0) -> DirectorBoardServer:
    if not 0 <= port <= 65535:
        raise ValueError("The director board port must be between 0 and 65535")
    return DirectorBoardServer(Path(project_dir), port)


def serve(project_dir: Path, port: int = 0, *, idle_seconds: int = 0) -> None:
    with create_server(project_dir, port) as server:
        print(json.dumps({"url": server.url}), flush=True)
        if not idle_seconds:
            server.serve_forever()
            return
        server.timeout = 1
        while time.monotonic() - server.last_view < idle_seconds:
            server.handle_request()


def launch(project_dir: Path, port: int = 0) -> dict:
    """Start a detached board with an idle timeout and return the preview URL."""
    project_dir = Path(project_dir).resolve()
    Project.open(project_dir)
    command = [sys.executable, "-m", "cineos.viewer", str(project_dir), "--port", str(port), "--idle-seconds", "900"]
    options = (
        {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32" else {"start_new_session": True}
    )
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, **options,
    )
    started: Queue[str] = Queue(maxsize=1)
    stdout = process.stdout
    assert stdout is not None
    reader = threading.Thread(target=lambda: started.put(stdout.readline()), daemon=True)
    reader.start()
    try:
        line = started.get(timeout=10)
        preview = json.loads(line)
        preview["pid"] = process.pid
        return preview
    except (Empty, ValueError) as error:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise OSError("Could not start the local director board") from error
    finally:
        reader.join(timeout=1)
        stdout.close()


def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_dir", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--idle-seconds", type=int, default=0)
    args = parser.parse_args()
    try:
        serve(args.project_dir, args.port, idle_seconds=args.idle_seconds)
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    _main()
