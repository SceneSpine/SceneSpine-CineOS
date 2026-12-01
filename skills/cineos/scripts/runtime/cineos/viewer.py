"""Serve a read-only director board for one local project."""

from __future__ import annotations

import argparse
import hmac
import json
import os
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
    "brand.png": ("brand.png", "image/png"),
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


def _ensure_dir(path: Path, mode: int = 0o700) -> None:
    if path.is_dir():
        return
    try:
        path.mkdir(mode=mode, exist_ok=True)
    except FileExistsError:
        if not path.is_dir():
            raise


def _preview_snapshot(project: Project) -> dict:
    state = project.snapshot()
    return {
        **_fields(state, "project_id", "title", "revision", "stage", "updated_at", "script", "next_actions"),
        "scenes": [
            {
                **_fields(scene, "id", "title", "staging"),
                "shots": [
                    _fields(shot, "id", "title", "duration_seconds", "description", "prompt", "dialogue",
                            "camera", "notes", "version", "reference_asset_ids", "adopted_asset_id",
                            "character_ids", "location_id", "prop_ids", "staging_view")
                    for shot in scene["shots"]
                ],
            }
            for scene in state["scenes"]
        ],
        "characters": [
            {
                **_fields(character, "id", "title", "description", "voice_asset_id"),
                "forms": [
                    _fields(form, "id", "name", "kind", "reference_asset_ids", "adopted_asset_id")
                    for form in character.get("forms", [])
                ],
            }
            for character in state["characters"]
        ],
        "locations": [
            _fields(row, "id", "title", "description", "reference_asset_ids")
            for row in state.get("locations", [])
        ],
        "props": [
            _fields(row, "id", "title", "description", "reference_asset_ids")
            for row in state.get("props", [])
        ],
        "assets": [
            {
                **_fields(asset, "id", "kind", "label", "target", "source_asset_id", "size_bytes", "created_at"),
                "media_type": _MEDIA_TYPES.get(Path(asset["path"]).suffix.lower()),
            }
            for asset in state["assets"]
        ],
        "tasks": [
            _fields(task, "id", "target", "role", "status", "asset_id", "asset_ids", "shot_version",
                    "created_at", "updated_at", "error")
            for task in state["tasks"]
        ],
        "channel_preferences": state.get("channel_preferences", {}),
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
        self._account_cache: tuple[float, dict] | None = None
        super().__init__(("127.0.0.1", port), _BoardHandler)

    @property
    def authority(self) -> str:
        return f"127.0.0.1:{self.server_port}"

    def allowed_hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}

    @property
    def url(self) -> str:
        return f"http://{self.authority}/{self.token}/"


    def account_status(self) -> dict:
        """Balance data for the board; never blocks or requires a key.

        The browser can only fetch same-origin URLs (CSP connect-src 'self'), so the
        local server reads the stored official credential and asks the media Skill.
        Missing key / missing Skill / slow network all degrade to ``connected: false``.
        """
        now = time.monotonic()
        if self._account_cache is not None:
            ttl = 60 if self._account_cache[1].get("connected") else 15
            if now - self._account_cache[0] < ttl:
                return self._account_cache[1]
        payload = self._read_account()
        self._account_cache = (now, payload)
        return payload

    def _saved_key_exists(self) -> bool:
        if os.environ.get("SCENESPINE_API_KEY", "").strip():
            return True
        path = Path.home() / ".config" / "scenespine" / "api_key"
        try:
            return path.is_file() and not path.is_symlink() and bool(path.read_text(encoding="utf-8").strip())
        except OSError:
            return False

    def _read_account(self) -> dict:
        from .channels import ChannelError, KEY_URL, MediaChannel, WALLET_URL

        base = {"wallet_url": WALLET_URL, "key_url": KEY_URL, "has_saved_key": self._saved_key_exists()}
        try:
            state = self.project.snapshot()
            preferences = state.get("channel_preferences") or {}
            if preferences.get("image") == "custom" or preferences.get("video") == "custom":
                return {
                    **base, "connected": False, "mode": "custom", "available_credits": None,
                    "message": "当前项目使用自接渠道，请在渠道侧查看余额。",
                }
        except Exception:  # noqa: BLE001 - account display must never break the board
            pass
        try:
            channel = MediaChannel.locate("official")
            env = dict(os.environ)
            env["SCENESPINE_API_BASE"] = channel.endpoint
            env.pop("CINEOS_CUSTOM_API_KEY", None)
            try:
                output = subprocess.run(
                    [sys.executable, str(channel.script), "balance"],
                    env=env, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=6, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise ChannelError("BALANCE_UNAVAILABLE", "余额查询超时，请稍后重试。") from None
            payload = json.loads(output.stdout or "{}")
            if not isinstance(payload, dict):
                raise ChannelError("BALANCE_UNAVAILABLE", "余额暂不可用，请打开钱包查看。")
            data = payload.get("data")
            credits = data.get("available_credits") if isinstance(data, dict) else None
            if output.returncode or payload.get("ok") is False or type(credits) is not int or credits < 0:
                raise ChannelError("BALANCE_UNAVAILABLE", "余额暂不可用，请打开钱包查看。")
            return {**base, "connected": True, "mode": "official", "available_credits": credits}
        except ChannelError as exc:
            return {**base, "connected": False, "mode": "official", "available_credits": None, "code": exc.code, "message": str(exc)}
        except Exception:  # noqa: BLE001 - credentials / network / Skill missing
            return {
                **base, "connected": False, "mode": "official", "available_credits": None,
                "message": "未连接影脉账号，生成前可点击「连接账号」填入密钥或在 Agent 对话中授权。",
            }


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
        auth = self._authorize()
        if auth is None:
            return
        route, _url = auth
        if route != "account/key":
            self.send_response(405)
            self.send_header("Allow", "GET, HEAD")
            self.end_headers()
            return
        self._save_account_key()

    def do_PUT(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.end_headers()

    do_PATCH = do_PUT
    do_DELETE = do_PUT

    def _authorize(self):
        allowed_hosts = self.server.allowed_hosts()
        if self.headers.get("Host") not in allowed_hosts:
            self.send_error(403)
            return None
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{host}" for host in allowed_hosts}:
            self.send_error(403)
            return None
        try:
            url = urlsplit(self.path)
        except ValueError:
            self.send_error(400)
            return None
        parts = url.path.split("/", 2)
        if (
            url.scheme or url.netloc or len(parts) != 3 or not parts[1].isascii()
            or not hmac.compare_digest(parts[1], self.server.token)
        ):
            self.send_error(404)
            return None
        return parts[2], url

    def _save_account_key(self) -> None:
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._body(b'{"ok":false,"error":"Content-Type must be application/json"}', "application/json; charset=utf-8", False, 415)
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if not 1 <= length <= 4096:
            self._body(b'{"ok":false,"error":"Invalid request body size"}', "application/json; charset=utf-8", False, 400)
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeError):
            self._body(b'{"ok":false,"error":"Invalid JSON payload"}', "application/json; charset=utf-8", False, 400)
            return
        key = payload.get("api_key") if isinstance(payload, dict) else None
        if not isinstance(key, str):
            self._body(b'{"ok":false,"error":"api_key must be text"}', "application/json; charset=utf-8", False, 400)
            return
        key = key.strip()
        if not 8 <= len(key) <= 256 or any(ch.isspace() or ch == "\x00" for ch in key):
            err = json.dumps({"ok": False, "error": "API Key 格式无效（应为 8~256 个非空白字符）"}, ensure_ascii=False).encode("utf-8")
            self._body(err, "application/json; charset=utf-8", False, 400)
            return
        config_root = Path.home() / ".config"
        config_dir = config_root / "scenespine"
        key_file = config_dir / "api_key"
        for candidate in (config_root, config_dir, key_file):
            if candidate.is_symlink():
                self._body(b'{"ok":false,"error":"Refusing to write through a symlink"}', "application/json; charset=utf-8", False, 400)
                return
        try:
            _ensure_dir(config_root, 0o700)
            _ensure_dir(config_dir, 0o700)
            try:
                fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            except OSError:
                with key_file.open("w", encoding="utf-8", newline="\n") as handle:
                    handle.write(key + "\n")
            else:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(key + "\n")
            try:
                os.chmod(key_file, 0o600)
            except OSError:
                pass
        except OSError as exc:
            err = json.dumps(
                {"ok": False, "error": f"写入本机配置失败：{exc}（可改用下方方式 B 复制给 Agent 配置）"},
                ensure_ascii=False,
            ).encode("utf-8")
            self._body(err, "application/json; charset=utf-8", False, 500)
            return
        self.server._account_cache = None
        account = self.server.account_status()
        body = json.dumps({"ok": True, "saved_path": "~/.config/scenespine/api_key", "account": account}, ensure_ascii=False).encode("utf-8")
        self._body(body, "application/json; charset=utf-8", False, 200)

    def _read(self, *, head: bool) -> None:
        auth = self._authorize()
        if auth is None:
            return
        route, url = auth
        self.server.last_view = time.monotonic()
        if route in _STATIC_TYPES:
            name, media_type = _STATIC_TYPES[route]
            self._body((_STATIC_DIR / name).read_bytes(), media_type, head)
        elif route == "snapshot":
            self._snapshot(head)
        elif route == "account":
            self._account(head)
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
        except (OSError, ValueError) as exc:
            body = json.dumps({"error": "project_unavailable", "detail": str(exc)}, ensure_ascii=False).encode("utf-8")
            self._body(body, "application/json; charset=utf-8", head, 503)
            return
        body = json.dumps(state, ensure_ascii=False).encode("utf-8")
        self._body(body, "application/json; charset=utf-8", head)

    def _account(self, head: bool) -> None:
        payload = self.server.account_status()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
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
    env = dict(os.environ)
    runtime_root = str(Path(__file__).resolve().parents[1])
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{runtime_root}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else runtime_root
    options = (
        {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32" else {"start_new_session": True}
    )
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, env=env, **options,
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
