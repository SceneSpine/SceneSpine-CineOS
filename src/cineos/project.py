"""Local project state shared by the CineOS CLI and read-only director board."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Iterator
from uuid import uuid4


SCHEMA_VERSION = 1
STATE_DIRECTORY = ".cineos"
STATE_FILE = "project.json"
ASSET_KINDS = {"image", "video", "audio", "voice", "film", "document"}
REFERENCE_KINDS = {"image", "video", "audio", "voice"}
TASK_STATES = {
    "prepared", "submitted", "queued", "running", "awaiting_vendor",
    "cancel_requested", "succeeded", "failed", "canceled", "cancelled", "unknown",
}
TERMINAL_TASK_STATES = {"succeeded", "failed", "canceled", "cancelled"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}")


class ProjectError(ValueError):
    """A local project operation could not be completed."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProjectError(f"{field} must be non-empty text")
    return value.strip()


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ProjectError(f"{field} must contain letters, digits, underscores or hyphens")
    return value


def _by_id(rows: list[dict], identifier: str, label: str) -> dict:
    for row in rows:
        if row["id"] == identifier:
            return row
    raise ProjectError(f"Unknown {label}: {identifier}")


def _shots(state: dict) -> Iterator[dict]:
    for scene in state["scenes"]:
        yield from scene["shots"]


def _shot(state: dict, shot_id: str) -> dict:
    for shot in _shots(state):
        if shot["id"] == shot_id:
            return shot
    raise ProjectError(f"Unknown shot: {shot_id}")


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def _write_lock(path: Path):
    """Use an OS lock that releases automatically after a crash."""
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _save_json(path: Path, value: dict) -> None:
    handle, temp_path = tempfile.mkstemp(prefix=".project-", dir=path.parent)
    temp = Path(temp_path)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as destination:
            json.dump(value, destination, ensure_ascii=False, indent=2, allow_nan=False)
            destination.write("\n")
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Project:
    def __init__(self, root: Path):
        self.root = root
        self.metadata = root / STATE_DIRECTORY
        self.path = self.metadata / STATE_FILE

    @classmethod
    def create(cls, path: str | Path, title: str) -> Project:
        title = _text(title, "title")
        root = Path(path).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        project = cls(root)
        project.metadata.mkdir(mode=0o700, exist_ok=True)
        project._check_metadata()
        with _write_lock(project.metadata / "write.lock"):
            if project.path.exists():
                raise ProjectError(f"A CineOS project already exists at {root}")
            stamp = _now()
            _save_json(project.path, {
                "schema_version": SCHEMA_VERSION,
                "project_id": _id("project"),
                "title": title,
                "created_at": stamp,
                "updated_at": stamp,
                "revision": 0,
                "script": None,
                "characters": [],
                "scenes": [],
                "retired_shot_ids": [],
                "assets": [],
                "tasks": [],
                "channel_preferences": {},
            })
        return project

    @classmethod
    def open(cls, path: str | Path) -> Project:
        project = cls(Path(path).expanduser().resolve())
        project._check_metadata()
        project._load()
        return project

    def _check_metadata(self) -> None:
        if self.metadata.is_symlink() or self.path.is_symlink():
            raise ProjectError("Project metadata must reside inside the project directory")
        if (self.metadata / "write.lock").is_symlink():
            raise ProjectError("The project lock must reside inside the project directory")

    def _load(self) -> dict:
        self._check_metadata()
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ProjectError(f"No CineOS project found at {self.root}") from exc
        except (ValueError, UnicodeError) as exc:
            raise ProjectError(f"Invalid CineOS project state: {self.path}") from exc
        if not isinstance(state, dict) or state.get("schema_version") != SCHEMA_VERSION:
            raise ProjectError("Unsupported CineOS project schema version")
        required = {"project_id", "title", "revision", "scenes", "characters", "assets", "tasks"}
        if not required.issubset(state):
            raise ProjectError(f"CineOS project state is incomplete: {self.path}")
        return state

    @contextmanager
    def _change(self, expected_revision: int | None = None):
        self._check_metadata()
        with _write_lock(self.metadata / "write.lock"):
            state = self._load()
            if expected_revision is not None and expected_revision != state["revision"]:
                raise ProjectError(f"Project changed. Current revision is {state['revision']}")
            original = json.dumps(state, ensure_ascii=False)
            yield state
            if json.dumps(state, ensure_ascii=False) != original:
                state["revision"] += 1
                state["updated_at"] = _now()
                _save_json(self.path, state)

    def snapshot(self) -> dict:
        state = self._load()
        state["stage"], state["next_actions"] = self._progress(state)
        return state

    def status(self) -> dict:
        state = self.snapshot()
        return {
            "project_id": state["project_id"],
            "title": state["title"],
            "project_dir": str(self.root),
            "revision": state["revision"],
            "stage": state["stage"],
            "next_actions": state["next_actions"],
            "scene_count": len(state["scenes"]),
            "shot_count": sum(len(scene["shots"]) for scene in state["scenes"]),
            "pending_tasks": [task["id"] for task in state["tasks"]
                              if task["status"] not in TERMINAL_TASK_STATES],
        }

    @staticmethod
    def _progress(state: dict) -> tuple[str, list[dict]]:
        shots = list(_shots(state))
        if not shots:
            if state.get("script"):
                return "script", [{"action": "storyboard_write"}]
            return "setup", [{"action": "script_write"}]
        pending = [task for task in state["tasks"] if task["status"] not in TERMINAL_TASK_STATES]
        actions = [{"action": "task_recover", "task_id": task["id"]} for task in pending]
        pending_targets = {task["target"] for task in pending if task["role"] in {"video", "upscale"}}
        ready = {(task["target"], version) for task in state["tasks"]
                 if task["status"] == "succeeded" and task["role"] in {"video", "upscale"}
                 and task.get("asset_id")
                 for version in Project._asset_shot_versions(state, task["target"], task["asset_id"])}
        missing = [shot for shot in shots if not shot.get("adopted_asset_id")]
        for shot in missing:
            if shot["id"] not in pending_targets:
                action = "review_candidates" if (shot["id"], shot["version"]) in ready else "prepare_generation"
                actions.append({"action": action, "shot_id": shot["id"]})
        if missing or pending:
            return "production", actions
        digest = _timeline_digest(state)
        if any(asset["kind"] == "film" and asset.get("metadata", {}).get("source_digest") == digest
               for asset in state["assets"]):
            return "exported", []
        return "review", [{"action": "film_export"}]

    def timeline_digest(self, snapshot: dict | None = None) -> str:
        return _timeline_digest(self._load() if snapshot is None else snapshot)

    def write_script(self, text: str, *, expected_revision: int | None = None) -> dict:
        text = _text(text, "script")
        with self._change(expected_revision) as state:
            previous = state.get("script")
            if previous is None or previous["text"] != text:
                state["script"] = {"text": text, "version": (previous or {}).get("version", 0) + 1}
            return dict(state["script"])

    def write_storyboard(self, storyboard: dict, *, expected_revision: int | None = None) -> dict:
        if not isinstance(storyboard, dict) or not isinstance(storyboard.get("scenes"), list):
            raise ProjectError("Storyboards require a scenes array")
        with self._change(expected_revision) as state:
            previous = {shot["id"]: shot for shot in _shots(state)}
            assets = {asset["id"]: asset for asset in state["assets"]}
            retired = set(state.get("retired_shot_ids", []))
            scenes, scene_ids, shot_ids = [], set(), set()
            for scene_data in storyboard["scenes"]:
                if not isinstance(scene_data, dict) or not isinstance(scene_data.get("shots"), list):
                    raise ProjectError("Every scene requires a shots array")
                scene_id = _identifier(scene_data.get("id", _id("scene")), "scene ID")
                if scene_id in scene_ids:
                    raise ProjectError(f"Duplicate scene ID: {scene_id}")
                scene_ids.add(scene_id)
                scene = {"id": scene_id, "title": _text(scene_data.get("title"), "scene title"), "shots": []}
                for shot_data in scene_data["shots"]:
                    shot = self._normalize_shot(shot_data, previous, assets)
                    if shot["id"] in shot_ids:
                        raise ProjectError(f"Duplicate shot ID: {shot['id']}")
                    if shot["id"] in retired:
                        raise ProjectError(f"Shot ID was removed. Assign a new ID: {shot['id']}")
                    shot_ids.add(shot["id"])
                    scene["shots"].append(shot)
                scenes.append(scene)
            state["scenes"] = scenes
            state["retired_shot_ids"] = sorted(retired.union(previous.keys() - shot_ids))
            if "characters" in storyboard:
                state["characters"] = self._normalize_characters(storyboard["characters"], state)
        return self.status()

    @staticmethod
    def _normalize_shot(shot_data: dict, previous: dict, assets: dict) -> dict:
        if not isinstance(shot_data, dict):
            raise ProjectError("Each shot must be an object")
        shot_id = _identifier(shot_data.get("id", _id("shot")), "shot ID")
        old = previous.get(shot_id, {})
        duration = shot_data.get("duration_seconds")
        if isinstance(duration, bool) or not isinstance(duration, (float, int)) or not math.isfinite(duration) or duration <= 0:
            raise ProjectError(f"Shot {shot_id} requires a positive duration_seconds")
        reference_ids = shot_data.get("reference_asset_ids", old.get("reference_asset_ids", []))
        if not isinstance(reference_ids, list) or any(not isinstance(asset_id, str) for asset_id in reference_ids):
            raise ProjectError(f"Shot {shot_id} requires reference_asset_ids to be an array of asset IDs")
        if len(set(reference_ids)) != len(reference_ids):
            raise ProjectError(f"Shot {shot_id} contains duplicate reference assets")
        for asset_id in reference_ids:
            if asset_id not in assets or assets[asset_id]["kind"] not in REFERENCE_KINDS:
                raise ProjectError(f"Shot {shot_id} has an invalid reference asset: {asset_id}")
        shot = {
            "id": shot_id,
            "title": _text(shot_data.get("title", shot_id), "shot title"),
            "prompt": _text(shot_data.get("prompt"), "shot prompt"),
            "duration_seconds": duration,
            "reference_asset_ids": reference_ids,
        }
        for name in ("description", "dialogue", "camera", "notes"):
            if name in shot_data:
                shot[name] = _text(shot_data[name], name)
            elif name in old:
                shot[name] = old[name]
        old_content = {key: old.get(key) for key in shot}
        changed = shot != old_content
        shot["version"] = old.get("version", 0) + int(changed)
        shot["adopted_asset_id"] = None if changed else old.get("adopted_asset_id")
        return shot

    @staticmethod
    def _normalize_characters(characters: list[dict], state: dict) -> list[dict]:
        if not isinstance(characters, list):
            raise ProjectError("characters must be an array")
        previous = {character["id"]: character for character in state["characters"]}
        entries = {}
        for character in characters:
            if not isinstance(character, dict):
                raise ProjectError("Each character must be an object")
            character_id = _identifier(character.get("id", _id("character")), "character ID")
            if character_id in entries:
                raise ProjectError(f"Duplicate character ID: {character_id}")
            old = previous.get(character_id, {})
            entries[character_id] = {
                "id": character_id,
                "title": _text(character.get("title"), "character title"),
                "voice_asset_id": old.get("voice_asset_id"),
            }
        return list(entries.values())

    def _media_path(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.root / path
        path = path.resolve()
        if not path.is_relative_to(self.root) or path.is_relative_to(self.metadata):
            raise ProjectError("Project assets must be media or documents inside the project directory")
        if not path.is_file():
            raise ProjectError(f"Asset is unavailable: {path}")
        return path

    def resolve_asset(self, asset_id: str, *, verify_hash: bool = False) -> Path:
        asset = _by_id(self._load()["assets"], asset_id, "asset")
        path = self._media_path(asset["path"])
        if verify_hash and _file_hash(path) != asset["sha256"]:
            raise ProjectError(f"Asset differs from its registered version: {asset_id}")
        return path

    def add_asset(self, path: str | Path, kind: str, label: str = "", *,
                  source_asset_id: str | None = None, target: str | None = None,
                  metadata: dict | None = None) -> dict:
        if kind not in ASSET_KINDS:
            raise ProjectError(f"Unsupported asset kind: {kind}")
        if metadata is not None and not isinstance(metadata, dict):
            raise ProjectError("Asset metadata must be an object")
        file_path = self._media_path(path)
        relative_path = file_path.relative_to(self.root).as_posix()
        digest = _file_hash(file_path)
        with self._change() as state:
            if source_asset_id:
                _by_id(state["assets"], source_asset_id, "source asset")
            for previous in state["assets"]:
                if previous["path"] != relative_path:
                    continue
                if previous["sha256"] != digest:
                    raise ProjectError("The path already identifies an older asset version. Use a new file path")
                if (previous["kind"], previous.get("source_asset_id"), previous.get("target")) != (kind, source_asset_id, target):
                    raise ProjectError("The file is already registered with different asset metadata")
                return dict(previous)
            asset = {"id": _id("asset"), "path": relative_path, "kind": kind, "label": label or file_path.name,
                     "sha256": digest, "size_bytes": file_path.stat().st_size, "target": target,
                     "source_asset_id": source_asset_id, "metadata": metadata or {}, "created_at": _now()}
            state["assets"].append(asset)
            return dict(asset)

    def bind_reference(self, shot_id: str, asset_id: str, *,
                       remove: bool = False, expected_revision: int | None = None) -> dict:
        if not remove:
            self.resolve_asset(asset_id, verify_hash=True)
        with self._change(expected_revision) as state:
            shot = _shot(state, shot_id)
            asset = _by_id(state["assets"], asset_id, "asset")
            if asset["kind"] not in REFERENCE_KINDS:
                raise ProjectError("This asset kind cannot be used as a shot reference")
            references = shot["reference_asset_ids"]
            if remove and asset_id in references:
                references.remove(asset_id)
            elif not remove and asset_id not in references:
                references.append(asset_id)
            else:
                return dict(shot)
            shot["version"] += 1
            shot["adopted_asset_id"] = None
            return dict(shot)

    def update_asset_metadata(self, asset_id: str, metadata: dict) -> dict:
        if not isinstance(metadata, dict):
            raise ProjectError("Asset metadata must be an object")
        with self._change() as state:
            asset = _by_id(state["assets"], asset_id, "asset")
            asset["metadata"].update(metadata)
            return dict(asset)

    def bind_voice(self, character_id: str, asset_id: str, *,
                   expected_revision: int | None = None) -> dict:
        self.resolve_asset(asset_id, verify_hash=True)
        with self._change(expected_revision) as state:
            asset = _by_id(state["assets"], asset_id, "asset")
            if asset["kind"] not in {"audio", "voice"}:
                raise ProjectError("Character voices require an audio candidate")
            if asset.get("target") not in {None, character_id}:
                raise ProjectError("This voice candidate belongs to a different character")
            character = _by_id(state["characters"], character_id, "character")
            character["voice_asset_id"] = asset_id
            return dict(character)

    def adopt_asset(self, shot_id: str, asset_id: str, *, allow_stale: bool = False,
                    expected_revision: int | None = None) -> dict:
        self.resolve_asset(asset_id, verify_hash=True)
        with self._change(expected_revision) as state:
            shot = _shot(state, shot_id)
            asset = _by_id(state["assets"], asset_id, "asset")
            if asset["kind"] != "video" or asset.get("target") not in {None, shot_id}:
                raise ProjectError("Only a video for this shot can be adopted")
            if not allow_stale:
                versions = self._asset_shot_versions(state, shot_id, asset_id)
                if versions and shot["version"] not in versions:
                    raise ProjectError("This result belongs to an earlier shot version. Review it before adopting it")
            shot["adopted_asset_id"] = asset_id
            return dict(shot)

    @staticmethod
    def _asset_shot_versions(state: dict, shot_id: str, asset_id: str) -> set[int]:
        seen = set()
        while True:
            if asset_id in seen:
                raise ProjectError("Found a cycle in asset provenance")
            seen.add(asset_id)
            asset = _by_id(state["assets"], asset_id, "source asset")
            source = asset.get("source_asset_id")
            if source is None:
                break
            asset_id = source
        return {task["shot_version"] for task in state["tasks"] if task["target"] == shot_id
                and task.get("asset_id") == asset_id and task.get("shot_version") is not None}

    def set_channel(self, kind: str, provider: str, *, expected_revision: int | None = None) -> dict:
        if kind not in {"image", "video", "voice", "upscale"}:
            raise ProjectError(f"Unsupported channel kind: {kind}")
        provider = _identifier(provider, "provider")
        with self._change(expected_revision) as state:
            state["channel_preferences"][kind] = provider
            return dict(state["channel_preferences"])

    def prepare_task(self, role: str, target: str, provider: str, request: dict,
                     quote: dict | None = None, idempotency_key: str | None = None,
                     *, expected_shot_version: int | None = None) -> dict:
        role = _identifier(role, "role")
        target = _identifier(target, "target")
        provider = _identifier(provider, "provider")
        if not isinstance(request, dict) or (quote is not None and not isinstance(quote, dict)):
            raise ProjectError("Task request and quote must be objects")
        key = _identifier(idempotency_key, "idempotency key") if idempotency_key is not None else _id("cineos")
        with self._change() as state:
            shot = next((shot for shot in _shots(state) if shot["id"] == target), None)
            for existing in state["tasks"]:
                if existing["idempotency_key"] != key:
                    continue
                identity = (existing["role"], existing["provider"], existing["target"], existing["request"], existing["quote"])
                if identity != (role, provider, target, request, quote):
                    raise ProjectError("The idempotency key already belongs to a different request")
                return dict(existing)
            if expected_shot_version is not None and (shot is None or shot["version"] != expected_shot_version):
                raise ProjectError("The shot changed after quoting. Read the current shot and request a fresh quote")
            task = {
                "id": _id("task"), "target": target, "role": role, "provider": provider,
                "status": "prepared", "request": request, "quote": quote, "idempotency_key": key,
                "remote_id": None, "asset_id": None, "asset_ids": [], "error": None,
                "metadata": {}, "shot_version": shot["version"] if shot else None,
                "created_at": _now(), "updated_at": _now(),
            }
            state["tasks"].append(task)
            return dict(task)

    def get_task(self, task_id: str) -> dict:
        return dict(_by_id(self._load()["tasks"], task_id, "task"))

    @contextmanager
    def lock_task(self, task_id: str):
        task_id = _identifier(task_id, "task ID")
        self.get_task(task_id)
        locks = self.metadata / "generation-locks"
        locks.mkdir(mode=0o700, exist_ok=True)
        lock = locks / f"{task_id}.lock"
        if locks.is_symlink() or lock.is_symlink():
            raise ProjectError("Task locks must reside inside the project directory")
        with _write_lock(lock):
            yield

    def record_task(self, task_id: str, status: str, *, remote_id: str | None = None,
                    asset_id: str | None = None, asset_ids: list[str] | None = None,
                    error: str | None = None, metadata: dict | None = None) -> dict:
        if status not in TASK_STATES:
            raise ProjectError(f"Unsupported task status: {status}")
        if metadata is not None and not isinstance(metadata, dict):
            raise ProjectError("Task metadata must be an object")
        with self._change() as state:
            task = _by_id(state["tasks"], task_id, "task")
            if task["status"] in TERMINAL_TASK_STATES and status != task["status"]:
                raise ProjectError(f"Task is already {task['status']}")
            if remote_id is not None:
                remote_id = _text(remote_id, "remote ID")
                if task["remote_id"] and task["remote_id"] != remote_id:
                    raise ProjectError("The task already has a different remote ID")
                task["remote_id"] = remote_id
            for candidate_id in (asset_ids or []) + ([asset_id] if asset_id else []):
                asset = _by_id(state["assets"], candidate_id, "candidate asset")
                if asset.get("target") not in {None, task["target"]}:
                    raise ProjectError("Candidate asset belongs to a different project target")
            if asset_ids is not None:
                task["asset_ids"] = asset_ids
            if asset_id is not None:
                task["asset_id"] = asset_id
            task["status"] = status
            task["error"] = error
            if metadata is not None:
                task["metadata"].update(metadata)
            task["updated_at"] = _now()
            return dict(task)


def _timeline_digest(state: dict) -> str:
    adopted = [shot.get("adopted_asset_id") for shot in _shots(state)]
    return hashlib.sha256(json.dumps(adopted).encode("utf-8")).hexdigest()
