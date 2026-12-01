"""Find and download CineOS releases from the SceneSpine platform."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


VERSION = "0.4.3"
PLATFORM = "https://scenespine.cn/skills/cineos"
PACKAGES = {"workbuddy": "cineos-workbuddy.zip", "plugins": "cineos-plugins.zip"}


def version_number(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", value):
        raise ValueError("Invalid CineOS release version")
    return tuple(map(int, value.split(".")))


class _PlatformRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        target = urlsplit(url)
        if target.scheme != "https" or target.netloc != "scenespine.cn":
            raise ValueError("CineOS release download left scenespine.cn")
        return super().redirect_request(request, response, code, message, headers, url)


def _fetch(path: str, limit: int) -> bytes:
    request = Request(f"{PLATFORM}/{path}", headers={"Cache-Control": "no-cache", "User-Agent": f"CineOS/{VERSION}"})
    with build_opener(_PlatformRedirect()).open(request, timeout=30) as response:
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("CineOS release exceeds the download size limit")
    return payload


def check() -> dict:
    data = json.loads(_fetch("version.json", 64 * 1024))
    if not isinstance(data, dict) or data.get("name") != "cineos" or data.get("manifest_schema") != 1:
        raise ValueError("Unsupported CineOS release manifest")
    version = data.get("version")
    latest = version_number(version)
    files = data.get("files")
    if not isinstance(files, dict) or any(not isinstance(files.get(name), str) or
                                          not re.fullmatch(r"[0-9a-f]{64}", files[name])
                                          for name in PACKAGES.values()):
        raise ValueError("CineOS release manifest is missing package checksums")
    return {"installed_version": VERSION, "version": version, "update_available": latest > version_number(VERSION),
            "install_url": f"{PLATFORM}/install.md", "files": files}


def download(package: str, directory: Path) -> dict:
    release = check()
    version = release["version"]
    if version_number(version) < version_number(VERSION):
        raise ValueError("The platform manifest is older than the installed CineOS")
    filename = PACKAGES[package]
    payload = _fetch(f"releases/{version}/{filename}", 24 * 1024 * 1024)
    expected = release["files"][filename]
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("CineOS package checksum mismatch. Retry when the release is available")
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{version}-{filename}"
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Download destination already exists with different content: {target}")
    else:
        with tempfile.TemporaryDirectory(dir=directory, prefix=".cineos-download-") as stage:
            staged = Path(stage) / filename
            staged.write_bytes(payload)
            try:
                os.link(staged, target)
            except OSError:
                if target.exists():
                    raise ValueError(f"Download destination already exists: {target}") from None
                shutil.move(str(staged), str(target))
    return {"version": version, "archive": str(target), "sha256": expected,
            "install_url": release["install_url"]}


def add_commands(commands) -> None:
    group = commands.add_parser("release", help="Check and download platform releases")
    actions = group.add_subparsers(dest="release_command", required=True)
    actions.add_parser("check", help="Show the latest platform release").set_defaults(action=lambda _: check())
    fetch = actions.add_parser("download", help="Download and verify the selected platform package")
    fetch.add_argument("package", choices=PACKAGES)
    fetch.add_argument("--out", type=Path, default=Path.cwd())
    fetch.set_defaults(action=lambda args: download(args.package, args.out))
