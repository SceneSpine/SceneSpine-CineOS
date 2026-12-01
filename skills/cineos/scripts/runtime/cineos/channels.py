"""Channel adapters for the official SceneSpine Media Skill protocol."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


INSTALL_URL = "https://scenespine.cn/skills/scenespine-media/install.md"
KEY_URL = "https://scenespine.cn/account/api-keys"
WALLET_URL = "https://scenespine.cn/account/wallet"
OFFICIAL_API = "https://scenespine.cn/api/open/v1"


class ChannelError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _skill_script() -> Path | None:
    override = os.environ.get("CINEOS_MEDIA_SCRIPT")
    if override:
        script = Path(override).expanduser()
        return script.resolve() if script.is_file() else None
    candidates: list[Path] = []
    here = Path(__file__).resolve()
    if len(here.parents) > 4:
        candidates.append(here.parents[4] / "scenespine-media" / "scripts" / "scenespine_media.py")
    for root in (Path.cwd(), Path.home()):
        for directory in (".agents", ".claude", ".codex", ".workbuddy"):
            candidates.append(root / directory / "skills" / "scenespine-media" / "scripts" / "scenespine_media.py")
    for script in candidates:
        if script.is_file():
            return script.resolve()
    return None


def _api_url(base: str, config: str) -> str:
    base = base.strip().rstrip("/")
    try:
        url = urlsplit(base)
        local_http = url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
        valid = url.scheme == "https" or local_http
        if (not valid or not url.hostname or any(character.isspace() for character in base)
                or url.username or url.password or url.query or url.fragment):
            raise ValueError
        _ = url.port
    except ValueError:
        raise ChannelError(
            "INVALID_CHANNEL_ENDPOINT",
            f"Set {config} to a SceneSpine Open API-compatible HTTPS endpoint "
            "(HTTP is allowed on loopback).",
        ) from None
    return base


def _json_object(raw: str) -> dict:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _call_error(payload: dict, *, official: bool = True) -> ChannelError:
    error = payload.get("error")
    if not isinstance(error, dict):
        error = {}
    code = error.get("code")
    if not isinstance(code, str) or not code.replace("_", "").isalnum() or len(code) > 60:
        code = "MEDIA_COMMAND_FAILED"
    if code in ("API_KEY_NOT_CONFIGURED", "UNAUTHORIZED", "INVALID_API_KEY", "API_KEY_EXPIRED", "HTTP_401"):
        location = f" SceneSpine API keys: {KEY_URL}" if official else " Check CINEOS_CUSTOM_API_KEY."
        return ChannelError(code, f"Check the channel credential.{location}")
    if code.upper() in ("INSUFFICIENT_SCOPE", "MISSING_SCOPE", "KEY_SCOPE_INSUFFICIENT", "HTTP_403"):
        location = f" Enable the required permissions for the configured key at {KEY_URL}." if official else ""
        return ChannelError(code, f"The current key does not have permission for this operation.{location}")
    if code in ("INSUFFICIENT_CREDITS", "INSUFFICIENT_BALANCE", "HTTP_402"):
        location = f" SceneSpine wallet: {WALLET_URL}" if official else ""
        return ChannelError(code, f"Channel balance or authorized budget is insufficient.{location}")
    if code == "KEY_BUDGET_EXCEEDED":
        return ChannelError(code, "The channel API key's credit limit is too low for this request.")
    if code in ("CREDIT_CAP_EXCEEDED", "PRICE_CHANGED", "QUOTE_EXPIRED"):
        return ChannelError(code, "The channel price changed or the quote expired. Prepare a new quote before submitting.")
    if code in ("NETWORK_ERROR", "HTTP_502", "HTTP_503", "HTTP_504"):
        return ChannelError(code, "The channel could not complete the request. Retry the same CineOS task to resume.")
    return ChannelError(code, f"The media channel returned {code}. Check its API compatibility and call settings.")


def _credential_marker(key: str, project_id: str) -> str:
    return hashlib.sha256(f"{project_id}\0{key}".encode("utf-8")).hexdigest()


def _media_args(kind: str, values: dict) -> list[str]:
    options = ("model", "resolution", "ratio") + (("tier", "duration") if kind == "video" else ("quality",))
    args = [f"--{name}={values[name]}" for name in options if name in values]
    args += [f"--ref={file_id}" for file_id in values.get("file_ids", [])]
    return args


@dataclass(frozen=True)
class MediaChannel:
    provider: str
    endpoint: str
    script: Path

    @classmethod
    def locate(cls, provider: str) -> MediaChannel | CustomChannel:
        if provider == "custom":
            endpoint = _api_url(os.environ.get("CINEOS_CUSTOM_API_BASE", ""), "CINEOS_CUSTOM_API_BASE")
            return CustomChannel(provider, endpoint)
        if provider != "official":
            raise ChannelError("UNKNOWN_CHANNEL", f"Unknown media channel: {provider}")
        script = _skill_script()
        if not script:
            raise ChannelError("MEDIA_SKILL_REQUIRED", f"Install SceneSpine Media Skill: {INSTALL_URL}")
        endpoint = _api_url(os.environ.get("CINEOS_OFFICIAL_API_BASE") or OFFICIAL_API, "CINEOS_OFFICIAL_API_BASE")
        return cls(provider, endpoint, script)

    def _run(self, *args: str, live: bool = True) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["SCENESPINE_API_BASE"] = self.endpoint
        env.pop("CINEOS_CUSTOM_API_KEY", None)
        try:
            return subprocess.run(
                [sys.executable, str(self.script), *args],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=320 if live else 12,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ChannelError("MEDIA_COMMAND_UNAVAILABLE", "The media CLI did not respond. Retry the same CineOS task.") from None

    def capabilities(self) -> dict:
        output = self._run("capabilities", live=False)
        data = _json_object(output.stdout).get("data", {})
        capabilities = data.get("capabilities") if isinstance(data, dict) else None
        if output.returncode == 0 and isinstance(capabilities, list):
            values = [value for value in capabilities if isinstance(value, str)]
            return {"skill_version": data.get("skill_version"), "capabilities": values}
        return {"skill_version": None, "capabilities": ["image", "video"]}

    def credential_marker(self, project_id: str) -> str:
        key = os.environ.get("SCENESPINE_API_KEY", "").strip()
        if not key:
            path = Path.home() / ".config" / "scenespine" / "api_key"
            if path.is_file():
                with path.open(encoding="utf-8") as handle:
                    key = handle.readline().strip()
        if not key:
            raise _call_error({"error": {"code": "API_KEY_NOT_CONFIGURED"}})
        return _credential_marker(key, project_id)

    def require(self, *features: str) -> None:
        available = self.capabilities()["capabilities"]
        if any(feature not in available for feature in features):
            raise ChannelError("MEDIA_SKILL_UPDATE_REQUIRED", f"Update SceneSpine Media Skill: {INSTALL_URL}")

    def call(self, *args: str) -> dict:
        output = self._run(*args)
        payload = _json_object(output.stdout)
        if output.returncode or payload.get("ok") is False:
            raise _call_error(payload if "error" in payload else _json_object(output.stderr))
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ChannelError("INVALID_CHANNEL_RESPONSE", "The media channel did not return a structured result.")
        return data

    def upload(self, path: Path) -> dict:
        return self.call("upload", str(path))

    def estimate(self, kind: str, values: dict) -> dict:
        return self.call("estimate", f"--kind={kind}", *_media_args(kind, values))

    def submit(self, kind: str, values: dict, idempotency_key: str, max_credits: int) -> dict:
        args = [f"--idempotency-key={idempotency_key}", "--no-wait", f"--max-credits={max_credits}",
                f"--prompt={values['prompt']}", *_media_args(kind, values)]
        if kind == "video" and not values["audio"]:
            args.append("--no-audio")
        return self.call(kind, *args)

    def task(self, remote_id: str, destination: Path | None = None) -> dict:
        if destination is None:
            return self.call("task", remote_id)
        return self.call("task", remote_id, f"--out={destination}")


class _NoApiRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _generation_body(kind: str, values: dict) -> dict:
    mapping = {"model": "model_id", "duration": "duration_seconds", "file_ids": "reference_file_ids",
               "resolution": "resolution", "ratio": "ratio"}
    mapping["quality" if kind == "image" else "tier"] = "quality" if kind == "image" else "tier"
    return {wire: values[key] for key, wire in mapping.items() if key in values}


@dataclass(frozen=True)
class CustomChannel:
    provider: str
    endpoint: str

    def capabilities(self) -> dict:
        return {"protocol": "scenespine-open-api-v1", "capabilities": ["image", "video", "generation_max_credits",
                                                                       "generation_download"]}

    def require(self, *features: str) -> None:
        if any(feature not in self.capabilities()["capabilities"] for feature in features):
            raise ChannelError("CUSTOM_FEATURE_UNAVAILABLE", "Custom channels currently support image and video only.")

    def _api_key(self) -> str:
        key = os.environ.get("CINEOS_CUSTOM_API_KEY", "").strip()
        if not key:
            raise ChannelError("CUSTOM_KEY_REQUIRED", "Set CINEOS_CUSTOM_API_KEY for the configured channel.")
        return key

    def credential_marker(self, project_id: str) -> str:
        return _credential_marker(self._api_key(), project_id)

    def _request(self, method: str, path: str, *, body: dict | bytes | None = None,
                 content_type: str = "application/json", idempotency_key: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._api_key()}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = content_type
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if isinstance(body, dict) else body
        request = Request(f"{self.endpoint}{path}", data=data, headers=headers, method=method)
        try:
            with build_opener(_NoApiRedirect()).open(request, timeout=90) as response:
                raw = response.read(2 * 1024 * 1024).decode("utf-8", "replace")
        except HTTPError as exc:
            error = _json_object(exc.read(64 * 1024).decode("utf-8", "replace"))
            error.setdefault("error", {"code": f"HTTP_{exc.code}"})
            raise _call_error(error, official=False) from None
        except (URLError, OSError, ValueError):
            raise ChannelError("NETWORK_ERROR", "The custom channel could not complete the request. Resubmit the same task to retry.") from None
        result = _json_object(raw)
        if result.get("ok") is False:
            raise _call_error(result, official=False)
        if not isinstance(result.get("data"), dict):
            raise ChannelError("INVALID_CHANNEL_RESPONSE", "The custom endpoint is missing the SceneSpine-compatible data envelope.")
        return result["data"]

    def upload(self, path: Path) -> dict:
        if path.stat().st_size > 128 * 1024 * 1024:
            raise ChannelError("CUSTOM_UPLOAD_TOO_LARGE", "Custom reference uploads support files up to 128 MiB.")
        boundary = f"CineOS{uuid.uuid4().hex}"
        suffix = path.suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", path.suffix) else ""
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        prefix = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"reference{suffix}\"\r\n"
                  f"Content-Type: {content_type}\r\n\r\n").encode("ascii")
        return self._request("POST", "/files", body=prefix + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("ascii"),
                             content_type=f"multipart/form-data; boundary={boundary}")

    def estimate(self, kind: str, values: dict) -> dict:
        return self._request("POST", "/pricing/estimate", body={"kind": kind, **_generation_body(kind, values)})

    def submit(self, kind: str, values: dict, idempotency_key: str, max_credits: int) -> dict:
        body = {**_generation_body(kind, values), "prompt": values["prompt"], "max_credits": max_credits}
        if kind == "video":
            body["audio_sync"] = values["audio"]
        return self._request("POST", f"/{kind}s/generations", body=body, idempotency_key=idempotency_key)

    def task(self, remote_id: str, destination: Path | None = None) -> dict:
        data = self._request("GET", f"/tasks/{quote(remote_id, safe='')}")
        if destination is None or data.get("status") != "succeeded":
            return data
        result = data.get("result")
        if not isinstance(result, dict):
            raise ChannelError("INVALID_CUSTOM_RESULT", "The custom task result did not contain media metadata.")
        urls = result.get("refs") or [result.get("ref")]
        if not isinstance(urls, list) or len(urls) != 1 or not isinstance(urls[0], str):
            raise ChannelError("INVALID_CUSTOM_RESULT", "A CineOS image or video task must return one downloadable media result.")
        url = urls[0]
        parsed = urlsplit(url)
        local = parsed.hostname in ("localhost", "127.0.0.1", "::1") and parsed.netloc == urlsplit(self.endpoint).netloc
        if not parsed.hostname or parsed.username or parsed.password or (parsed.scheme != "https" and not (local and parsed.scheme == "http")):
            raise ChannelError("INVALID_CUSTOM_RESULT_URL", "The custom channel returned an unsupported download URL.")
        temporary = None
        try:
            with build_opener(_NoApiRedirect()).open(Request(url), timeout=120) as response:
                with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                    temporary = Path(output.name)
                    shutil.copyfileobj(response, output, length=1024 * 1024)
                    size = response.headers.get("Content-Length")
                    if not output.tell() or (size is not None and output.tell() != int(size)):
                        raise ValueError
            temporary.replace(destination)
        except (OSError, ValueError):
            raise ChannelError("MEDIA_DOWNLOAD_INCOMPLETE", "The remote result is ready. Retry sync to finish the download.") from None
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        return {**data, "downloaded_files": [str(destination)]}
