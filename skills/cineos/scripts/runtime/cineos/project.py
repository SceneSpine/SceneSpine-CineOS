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
FORM_KINDS = {"default", "costume"}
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


def _optional_text(value: Any, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ProjectError(f"{field} must be text")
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
                "locations": [],
                "props": [],
                "scenes": [],
                "retired_shot_ids": [],
                "assets": [],
                "tasks": [],
                "channel_preferences": {},
                "style": {
                    "style_prefix": "",
                    "image_style_prefix": "",
                    "negative_prompt": "",
                },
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
        # 0.2.0 adds entity assets (locations / props), character forms and shot entity links.
        # Older projects stay readable: fill the new fields in memory; they persist on the next write.
        state.setdefault("locations", [])
        state.setdefault("props", [])
        style = state.setdefault("style", {})
        if isinstance(style, dict):
            style.setdefault("style_prefix", "")
            style.setdefault("image_style_prefix", "")
            style.setdefault("negative_prompt", "")
        for character in state["characters"]:
            if isinstance(character, dict):
                character.setdefault("description", "")
                character.setdefault("forms", [])
        for scene in state["scenes"]:
            if isinstance(scene, dict):
                scene.setdefault("staging", None)
        for shot in _shots(state):
            shot.setdefault("character_ids", [])
            shot.setdefault("location_id", None)
            shot.setdefault("prop_ids", [])
            shot.setdefault("staging_view", None)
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
            "character_count": len(state["characters"]),
            "location_count": len(state.get("locations", [])),
            "prop_count": len(state.get("props", [])),
            "asset_count": len(state["assets"]),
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
            # Entities are normalized first: shot character/location/prop links validate against them.
            characters = (
                self._normalize_characters(storyboard["characters"], state, assets)
                if "characters" in storyboard else state["characters"]
            )
            locations = (
                self._normalize_entities(storyboard["locations"], "locations", state, assets)
                if "locations" in storyboard else state.get("locations", [])
            )
            props = (
                self._normalize_entities(storyboard["props"], "props", state, assets)
                if "props" in storyboard else state.get("props", [])
            )
            character_ids = {row["id"] for row in characters}
            location_ids = {row["id"] for row in locations}
            prop_ids = {row["id"] for row in props}
            retired = set(state.get("retired_shot_ids", []))
            previous_scenes = {
                row["id"]: row for row in state["scenes"]
                if isinstance(row, dict) and isinstance(row.get("id"), str)
            }
            scenes, scene_ids, shot_ids = [], set(), set()
            for scene_data in storyboard["scenes"]:
                if not isinstance(scene_data, dict) or not isinstance(scene_data.get("shots"), list):
                    raise ProjectError("Every scene requires a shots array")
                scene_id = _identifier(scene_data.get("id", _id("scene")), "scene ID")
                if scene_id in scene_ids:
                    raise ProjectError(f"Duplicate scene ID: {scene_id}")
                scene_ids.add(scene_id)
                old_scene = previous_scenes.get(scene_id, {})
                old_staging = old_scene.get("staging")
                if "staging" in scene_data:
                    staging = self._normalize_scene_staging(
                        scene_data["staging"], assets, character_ids, old_staging=old_staging,
                    )
                elif old_staging is not None:
                    staging = self._normalize_scene_staging(old_staging, assets, character_ids)
                else:
                    staging = None
                staging_view_ids = {
                    row["id"] for row in (staging or {}).get("views", []) if isinstance(row, dict)
                }
                scene = {
                    "id": scene_id,
                    "title": _text(scene_data.get("title"), "scene title"),
                    "staging": staging,
                    "shots": [],
                }
                for shot_data in scene_data["shots"]:
                    shot = self._normalize_shot(
                        shot_data, previous, assets, character_ids, location_ids, prop_ids,
                        staging_view_ids=staging_view_ids,
                    )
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
                state["characters"] = characters
            if "locations" in storyboard:
                state["locations"] = locations
            if "props" in storyboard:
                state["props"] = props
            style = state.setdefault("style", {"style_prefix": "", "image_style_prefix": "", "negative_prompt": ""})
            for key in ("style_prefix", "image_style_prefix", "negative_prompt"):
                if key in storyboard:
                    style[key] = _optional_text(storyboard[key], key)
        return self.status()

    def set_style(self, *, style_prefix: str | None = None, image_style_prefix: str | None = None,
                  negative_prompt: str | None = None, expected_revision: int | None = None) -> dict:
        with self._change(expected_revision) as state:
            style = state.setdefault("style", {"style_prefix": "", "image_style_prefix": "", "negative_prompt": ""})
            if style_prefix is not None:
                style["style_prefix"] = _optional_text(style_prefix, "style_prefix")
            if image_style_prefix is not None:
                style["image_style_prefix"] = _optional_text(image_style_prefix, "image_style_prefix")
            if negative_prompt is not None:
                style["negative_prompt"] = _optional_text(negative_prompt, "negative_prompt")
            return dict(style)

    def audit_storyboard(self) -> dict:
        state = self.snapshot()
        characters = {row["id"]: row for row in state.get("characters", [])}
        locations = {row["id"]: row for row in state.get("locations", [])}
        props = {row["id"]: row for row in state.get("props", [])}
        issues: list[dict] = []
        segment_re = re.compile(r"(?m)^(\d+(?:\.\d+)?)s\s*-\s*(\d+(?:\.\d+)?)s")
        negative_re = re.compile(r"(不要|避免|禁止|不能)")
        orientation_tokens = ("画面左", "画面右", "面向", "背对", "朝向", "侧身", "视线", "过肩")

        shots = list(_shots(state))
        for scene in state.get("scenes", []):
            scene_id = scene.get("id", "")
            scene_shots = scene.get("shots", [])
            scene_chars = {char_id for shot in scene_shots for char_id in shot.get("character_ids", [])}
            staging = scene.get("staging") if isinstance(scene.get("staging"), dict) else None
            staging_views = [v for v in (staging or {}).get("views", []) if isinstance(v, dict)]
            has_establishing = any(v.get("reference_asset_id") for v in staging_views)
            if len(scene_chars) >= 3 and not has_establishing:
                issue = {
                    "severity": "P1",
                    "scene_id": scene_id,
                    "code": "MISSING_SCENE_STAGING",
                    "message": (
                        f"Scene {scene_id} involves {len(scene_chars)} characters; "
                        "register scene.staging and bind an establishing reference view to prevent spatial drift."
                    ),
                }
                if scene_shots:
                    issue["shot_id"] = scene_shots[0]["id"]
                issues.append(issue)

            valid_views = {v.get("id") for v in staging_views}
            for shot in scene_shots:
                sv = shot.get("staging_view")
                if isinstance(sv, str) and sv not in valid_views:
                    issues.append({
                        "severity": "P0",
                        "scene_id": scene_id,
                        "shot_id": shot["id"],
                        "code": "INVALID_STAGING_VIEW",
                        "message": f"Shot {shot['id']} references unknown staging view: {sv}.",
                    })

        for shot in shots:
            shot_id = shot["id"]
            prompt = shot.get("prompt", "")
            core_prompt = prompt.split("反向约束（避免出现）：", 1)[0]

            segments = [(float(start), float(end)) for start, end in segment_re.findall(core_prompt)]
            if segments:
                contiguous = True
                cursor = segments[0][0]
                if abs(cursor) > 0.05:
                    contiguous = False
                for start, end in segments:
                    if end <= start or abs(start - cursor) > 0.05:
                        contiguous = False
                        break
                    cursor = end
                total = sum(end - start for start, end in segments)
                if not contiguous or abs(total - shot["duration_seconds"]) > 0.5:
                    issues.append({
                        "severity": "P0",
                        "shot_id": shot_id,
                        "code": "TIMING_MISMATCH",
                        "message": f"Segment durations sum to {total:g}s (contiguous={contiguous}) vs shot duration {shot['duration_seconds']}s.",
                    })

            if negative_re.search(core_prompt):
                issues.append({
                    "severity": "P1",
                    "shot_id": shot_id,
                    "code": "NEGATIVE_WORDING",
                    "message": "Prompt body contains negative phrasing (不要/避免/禁止/不能); convert to positive description.",
                })

            if shot.get("character_ids") and not any(token in core_prompt for token in orientation_tokens):
                issues.append({
                    "severity": "P1",
                    "shot_id": shot_id,
                    "code": "MISSING_ORIENTATION",
                    "message": "Characters appear in this shot without screen position, orientation, or eyeline cues.",
                })

            if shot.get("dialogue") and "台词：" not in core_prompt:
                issues.append({
                    "severity": "P0",
                    "shot_id": shot_id,
                    "code": "DIALOGUE_MISMATCH",
                    "message": "Shot has dialogue text but prompt is missing a '台词：' line.",
                })

            for char_id in shot.get("character_ids", []):
                char = characters.get(char_id)
                if char and not any(
                    form.get("adopted_asset_id") or form.get("reference_asset_ids")
                    for form in char.get("forms", [])
                ):
                    issues.append({
                        "severity": "P1",
                        "shot_id": shot_id,
                        "code": "MISSING_ENTITY_REF",
                        "message": f"Character {char_id} has no reference or adopted look image.",
                    })

            loc_id = shot.get("location_id")
            if loc_id and loc_id in locations and not locations[loc_id].get("reference_asset_ids"):
                issues.append({
                    "severity": "P1",
                    "shot_id": shot_id,
                    "code": "MISSING_ENTITY_REF",
                    "message": f"Location {loc_id} has no reference image.",
                })

            for prop_id in shot.get("prop_ids", []):
                prop = props.get(prop_id)
                if prop and not prop.get("reference_asset_ids"):
                    issues.append({
                        "severity": "P1",
                        "shot_id": shot_id,
                        "code": "MISSING_ENTITY_REF",
                        "message": f"Prop {prop_id} has no reference image.",
                    })

        return {
            "shot_count": len(shots),
            "issue_count": len(issues),
            "p0_count": sum(1 for item in issues if item["severity"] == "P0"),
            "p1_count": sum(1 for item in issues if item["severity"] == "P1"),
            "issues": issues,
        }

    @staticmethod
    def _normalize_scene_staging(
        staging: Any,
        assets: dict,
        character_ids: set[str],
        old_staging: dict | None = None,
    ) -> dict | None:
        if staging is None:
            return None
        if not isinstance(staging, dict):
            raise ProjectError("Scene staging must be an object")
        layout = _optional_text(staging.get("layout", ""), "scene staging layout")
        if len(layout) > 1000:
            raise ProjectError("scene staging layout exceeds 1000 characters")
        axis = _optional_text(staging.get("axis", ""), "scene staging axis")
        if len(axis) > 1000:
            raise ProjectError("scene staging axis exceeds 1000 characters")

        seats_raw = staging.get("seats", [])
        if not isinstance(seats_raw, list):
            raise ProjectError("scene staging seats must be an array")
        seats = []
        seen_seats: set[str] = set()
        for row in seats_raw:
            if not isinstance(row, dict):
                raise ProjectError("Each staging seat must be an object")
            seat_id = _identifier(row.get("id", _id("seat")), "seat ID")
            if seat_id in seen_seats:
                raise ProjectError(f"Duplicate seat ID: {seat_id}")
            seen_seats.add(seat_id)
            position = _text(row.get("position"), "seat position")
            char_id = row.get("character_id")
            if char_id is not None:
                if not isinstance(char_id, str) or char_id not in character_ids:
                    raise ProjectError(f"Staging seat {seat_id} references unknown character: {char_id}")
            label = _optional_text(row.get("label", ""), "seat label")
            seats.append({
                "id": seat_id,
                "position": position,
                "character_id": char_id,
                "label": label,
            })

        views_raw = staging.get("views", [])
        if not isinstance(views_raw, list):
            raise ProjectError("scene staging views must be an array")
        old_views = {
            row["id"]: row for row in (old_staging or {}).get("views", [])
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        }
        views = []
        seen_views: set[str] = set()
        for row in views_raw:
            if not isinstance(row, dict):
                raise ProjectError("Each staging view must be an object")
            view_id = _identifier(row.get("id", _id("view")), "staging view ID")
            if view_id in seen_views:
                raise ProjectError(f"Duplicate staging view ID: {view_id}")
            seen_views.add(view_id)
            old_view = old_views.get(view_id, {})
            label = _text(row.get("label", view_id), "staging view label")
            ref_id = row["reference_asset_id"] if "reference_asset_id" in row else old_view.get("reference_asset_id")
            if ref_id is not None:
                if not isinstance(ref_id, str) or ref_id not in assets or assets[ref_id]["kind"] not in {"image", "video"}:
                    raise ProjectError(f"Staging view {view_id} has an invalid reference asset: {ref_id}")
            observation = _optional_text(row.get("observation", old_view.get("observation", "")), "staging view observation")
            views.append({
                "id": view_id,
                "label": label,
                "reference_asset_id": ref_id,
                "observation": observation,
            })

        return {
            "layout": layout,
            "axis": axis,
            "seats": seats,
            "views": views,
        }

    @staticmethod
    def _normalize_shot(
        shot_data: dict,
        previous: dict,
        assets: dict,
        character_ids: set[str],
        location_ids: set[str],
        prop_ids: set[str],
        *,
        staging_view_ids: set[str] | None = None,
    ) -> dict:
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
        shot_characters = shot_data.get("character_ids", old.get("character_ids", []))
        if not isinstance(shot_characters, list) or any(not isinstance(value, str) for value in shot_characters):
            raise ProjectError(f"Shot {shot_id} requires character_ids to be an array of IDs")
        if len(set(shot_characters)) != len(shot_characters):
            raise ProjectError(f"Shot {shot_id} contains duplicate character IDs")
        unknown = [value for value in shot_characters if value not in character_ids]
        if unknown:
            raise ProjectError(f"Shot {shot_id} references unknown characters: {', '.join(unknown)}")
        location_id = shot_data.get("location_id", old.get("location_id"))
        if location_id is not None:
            if not isinstance(location_id, str) or location_id not in location_ids:
                raise ProjectError(f"Shot {shot_id} references an unknown location: {location_id}")
        shot_props = shot_data.get("prop_ids", old.get("prop_ids", []))
        if not isinstance(shot_props, list) or any(not isinstance(value, str) for value in shot_props):
            raise ProjectError(f"Shot {shot_id} requires prop_ids to be an array of IDs")
        if len(set(shot_props)) != len(shot_props):
            raise ProjectError(f"Shot {shot_id} contains duplicate prop IDs")
        unknown = [value for value in shot_props if value not in prop_ids]
        if unknown:
            raise ProjectError(f"Shot {shot_id} references unknown props: {', '.join(unknown)}")
        staging_view = shot_data.get("staging_view", old.get("staging_view"))
        if staging_view is True:
            raise ProjectError(f"Shot {shot_id} staging_view must be a view ID string, false, or null")
        if staging_view is not None and not isinstance(staging_view, bool):
            if not isinstance(staging_view, str) or not staging_view.strip():
                raise ProjectError(f"Shot {shot_id} staging_view must be a view ID string, false, or null")
            staging_view = staging_view.strip()
            if staging_view_ids and staging_view not in staging_view_ids:
                raise ProjectError(f"Shot {shot_id} references unknown staging view: {staging_view}")
        shot = {
            "id": shot_id,
            "title": _text(shot_data.get("title", shot_id), "shot title"),
            "prompt": _text(shot_data.get("prompt"), "shot prompt"),
            "duration_seconds": duration,
            "reference_asset_ids": reference_ids,
            "character_ids": shot_characters,
            "location_id": location_id,
            "prop_ids": shot_props,
            "staging_view": staging_view,
        }
        for name in ("description", "dialogue", "camera", "notes"):
            if name in shot_data:
                shot[name] = _optional_text(shot_data[name], name)
            elif name in old:
                shot[name] = old[name]
        old_content = {key: old.get(key) for key in shot}
        changed = shot != old_content
        shot["version"] = old.get("version", 0) + int(changed)
        shot["adopted_asset_id"] = None if changed else old.get("adopted_asset_id")
        return shot

    @staticmethod
    def _normalize_characters(characters: list[dict], state: dict, assets: dict) -> list[dict]:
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
            old_forms = {row["id"]: row for row in old.get("forms", []) if isinstance(row, dict)}
            forms = Project._normalize_forms(
                character.get("forms", old.get("forms", [])), assets, character_id, old_forms=old_forms,
            )
            entries[character_id] = {
                "id": character_id,
                "title": _text(character.get("title"), "character title"),
                "description": _optional_text(character.get("description", old.get("description", "")), "character description"),
                "voice_asset_id": old.get("voice_asset_id"),
                "forms": forms,
            }
        return list(entries.values())

    @staticmethod
    def _normalize_forms(forms: Any, assets: dict, character_id: str,
                         old_forms: dict[str, dict] | None = None) -> list[dict]:
        if forms is None:
            return []
        if not isinstance(forms, list):
            raise ProjectError(f"Character {character_id} forms must be an array")
        entries = []
        seen = set()
        default_count = 0
        for form in forms:
            if not isinstance(form, dict):
                raise ProjectError(f"Character {character_id} forms must be objects")
            form_id = _identifier(form.get("id", _id("form")), "form ID")
            if form_id in seen:
                raise ProjectError(f"Duplicate form ID: {form_id}")
            seen.add(form_id)
            old_form = (old_forms or {}).get(form_id, {})
            kind = form.get("kind", "costume")
            if kind not in FORM_KINDS:
                raise ProjectError(f"Form {form_id} has an unsupported kind: {kind}")
            if kind == "default":
                default_count += 1
            references = form.get("reference_asset_ids", old_form.get("reference_asset_ids", []))
            if not isinstance(references, list) or any(not isinstance(value, str) for value in references):
                raise ProjectError(f"Form {form_id} requires reference_asset_ids to be an array of IDs")
            if len(set(references)) != len(references):
                raise ProjectError(f"Form {form_id} contains duplicate reference assets")
            for asset_id in references:
                if asset_id not in assets or assets[asset_id]["kind"] not in {"image", "video"}:
                    raise ProjectError(f"Form {form_id} has an invalid reference asset: {asset_id}")
            adopted = form["adopted_asset_id"] if "adopted_asset_id" in form else old_form.get("adopted_asset_id")
            if adopted is not None and (not isinstance(adopted, str) or adopted not in assets
                                        or assets[adopted]["kind"] not in {"image", "video"}):
                raise ProjectError(f"Form {form_id} has an invalid adopted asset: {adopted}")
            entries.append({
                "id": form_id,
                "name": _text(form.get("name", form_id), "form name"),
                "kind": kind,
                "reference_asset_ids": references,
                "adopted_asset_id": adopted,
            })
        if len(entries) and default_count == 0:
            entries[0]["kind"] = "default"
        if default_count > 1:
            raise ProjectError(f"Character {character_id} has more than one default form")
        return entries

    @staticmethod
    def _normalize_entities(rows: list[dict], collection: str, state: dict, assets: dict) -> list[dict]:
        if not isinstance(rows, list):
            raise ProjectError(f"{collection} must be an array")
        previous = {row["id"]: row for row in state.get(collection, [])}
        entries = {}
        for row in rows:
            if not isinstance(row, dict):
                raise ProjectError(f"Each {collection} entry must be an object")
            identifier = _identifier(row.get("id", _id(collection[:-1])), f"{collection} ID")
            if identifier in entries:
                raise ProjectError(f"Duplicate {collection} ID: {identifier}")
            old = previous.get(identifier, {})
            references = row.get("reference_asset_ids", old.get("reference_asset_ids", []))
            if not isinstance(references, list) or any(not isinstance(value, str) for value in references):
                raise ProjectError(f"{collection} {identifier} requires reference_asset_ids to be an array of IDs")
            if len(set(references)) != len(references):
                raise ProjectError(f"{collection} {identifier} contains duplicate reference assets")
            for asset_id in references:
                if asset_id not in assets or assets[asset_id]["kind"] not in REFERENCE_KINDS:
                    raise ProjectError(f"{collection} {identifier} has an invalid reference asset: {asset_id}")
            entries[identifier] = {
                "id": identifier,
                "title": _text(row.get("title"), f"{collection} title"),
                "description": _optional_text(row.get("description", old.get("description", "")), f"{collection} description"),
                "reference_asset_ids": references,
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

    def patch_shot(self, shot_id: str, patch: dict, *, expected_revision: int | None = None) -> dict:
        if not isinstance(patch, dict):
            raise ProjectError("Shot patch must be an object")
        if "id" in patch and patch["id"] != shot_id:
            raise ProjectError("Shot patch cannot change shot ID")
        allowed = {
            "id", "title", "prompt", "duration_seconds", "description", "dialogue",
            "camera", "notes", "reference_asset_ids", "character_ids", "location_id", "prop_ids",
            "staging_view",
        }
        unknown = set(patch) - allowed
        if unknown:
            raise ProjectError(f"Unsupported shot patch fields: {', '.join(sorted(unknown))}")
        with self._change(expected_revision) as state:
            target_scene = None
            target_index = -1
            existing = None
            for scene in state["scenes"]:
                for index, shot in enumerate(scene["shots"]):
                    if shot["id"] == shot_id:
                        target_scene = scene
                        target_index = index
                        existing = shot
                        break
                if existing is not None:
                    break
            if existing is None or target_scene is None:
                raise ProjectError(f"Unknown shot: {shot_id}")
            merged = {**existing, **patch, "id": shot_id}
            assets = {asset["id"]: asset for asset in state["assets"]}
            character_ids = {row["id"] for row in state["characters"]}
            location_ids = {row["id"] for row in state.get("locations", [])}
            prop_ids = {row["id"] for row in state.get("props", [])}
            staging = target_scene.get("staging") if isinstance(target_scene.get("staging"), dict) else None
            staging_view_ids = {
                row["id"] for row in (staging or {}).get("views", []) if isinstance(row, dict)
            }
            updated = self._normalize_shot(
                merged, {shot_id: existing}, assets, character_ids, location_ids, prop_ids,
                staging_view_ids=staging_view_ids,
            )
            target_scene["shots"][target_index] = updated
            return dict(updated)

    def set_scene_staging(
        self, scene_id: str, staging: dict | None, *, expected_revision: int | None = None,
    ) -> dict:
        with self._change(expected_revision) as state:
            scene = _by_id(state["scenes"], scene_id, "scene")
            assets = {asset["id"]: asset for asset in state["assets"]}
            character_ids = {row["id"] for row in state["characters"]}
            normalized = self._normalize_scene_staging(
                staging, assets, character_ids, old_staging=scene.get("staging"),
            )
            scene["staging"] = normalized
            return {"scene_id": scene["id"], "staging": normalized}

    def bind_scene_staging_reference(
        self,
        scene_id: str,
        view_id: str,
        asset_id: str,
        *,
        label: str | None = None,
        observation: str | None = None,
        expected_revision: int | None = None,
    ) -> dict:
        view_id = _identifier(view_id, "staging view ID")
        self.resolve_asset(asset_id, verify_hash=True)
        with self._change(expected_revision) as state:
            scene = _by_id(state["scenes"], scene_id, "scene")
            asset = _by_id(state["assets"], asset_id, "asset")
            if asset["kind"] not in {"image", "video"}:
                raise ProjectError("Scene staging reference must be an image or video asset")
            staging = scene.get("staging")
            if not isinstance(staging, dict):
                staging = {"layout": "", "axis": "", "seats": [], "views": []}
                scene["staging"] = staging
            views = staging.setdefault("views", [])
            existing = next((row for row in views if isinstance(row, dict) and row.get("id") == view_id), None)
            if existing is None:
                existing = {
                    "id": view_id,
                    "label": _text(label, "staging view label") if label else view_id,
                    "reference_asset_id": asset_id,
                    "observation": _optional_text(observation, "staging view observation") if observation is not None else "",
                }
                views.append(existing)
            else:
                existing["reference_asset_id"] = asset_id
                if label is not None:
                    existing["label"] = _text(label, "staging view label")
                if observation is not None:
                    existing["observation"] = _optional_text(observation, "staging view observation")
            return {"scene_id": scene["id"], "staging": dict(staging)}

    def adopt_entity_asset(self, entity_type: str, entity_id: str, asset_id: str, *,
                           form_id: str | None = None, expected_revision: int | None = None) -> dict:
        if entity_type not in {"character", "location", "prop"}:
            raise ProjectError(f"Unsupported entity type: {entity_type}")
        self.resolve_asset(asset_id, verify_hash=True)
        with self._change(expected_revision) as state:
            asset = _by_id(state["assets"], asset_id, "asset")
            if asset["kind"] not in {"image", "video"} or asset.get("target") not in {None, entity_id}:
                raise ProjectError(f"Only an image or video for {entity_id} can be adopted")
            if entity_type == "character":
                character = _by_id(state["characters"], entity_id, "character")
                forms = character.get("forms", [])
                if not forms:
                    raise ProjectError(f"Character {entity_id} has no forms; define a form first")
                if form_id is not None:
                    form = _by_id(forms, form_id, "character form")
                else:
                    form = next((row for row in forms if row.get("kind") == "default"), forms[0])
                form["adopted_asset_id"] = asset_id
                refs = form.setdefault("reference_asset_ids", [])
                if asset_id not in refs:
                    refs.append(asset_id)
                return dict(character)
            collection = "locations" if entity_type == "location" else "props"
            entity = _by_id(state.get(collection, []), entity_id, entity_type)
            refs = entity.get("reference_asset_ids", [])
            entity["reference_asset_ids"] = [asset_id] + [item for item in refs if item != asset_id]
            return dict(entity)

    @staticmethod
    def resolve_shot_references(state: dict, shot: dict) -> list[str]:
        assets = {asset["id"]: asset for asset in state.get("assets", [])}
        characters = {row["id"]: row for row in state.get("characters", [])}
        locations = {row["id"]: row for row in state.get("locations", [])}
        props = {row["id"]: row for row in state.get("props", [])}
        ordered: list[str] = []
        seen: set[str] = set()

        def add(asset_id: str | None) -> None:
            if (
                isinstance(asset_id, str)
                and asset_id not in seen
                and asset_id in assets
                and assets[asset_id]["kind"] in REFERENCE_KINDS
            ):
                seen.add(asset_id)
                ordered.append(asset_id)

        for asset_id in shot.get("reference_asset_ids", []):
            add(asset_id)
        for char_id in shot.get("character_ids", []):
            character = characters.get(char_id)
            if not character:
                continue
            forms = character.get("forms", [])
            form = next((row for row in forms if row.get("kind") == "default"), forms[0] if forms else None)
            if form:
                if form.get("adopted_asset_id"):
                    add(form["adopted_asset_id"])
                elif form.get("reference_asset_ids"):
                    add(form["reference_asset_ids"][0])
            add(character.get("voice_asset_id"))
        parent_scene = next(
            (scene for scene in state.get("scenes", []) if any(s.get("id") == shot.get("id") for s in scene.get("shots", []))),
            None,
        )
        staging = parent_scene.get("staging") if isinstance(parent_scene, dict) else None
        staging_view = shot.get("staging_view")
        if staging_view is not False and isinstance(staging, dict):
            views = [row for row in staging.get("views", []) if isinstance(row, dict)]
            chosen = (
                next((row for row in views if row.get("id") == staging_view), None)
                if isinstance(staging_view, str)
                else next((row for row in views if row.get("reference_asset_id")), None)
            )
            if chosen and chosen.get("reference_asset_id"):
                add(chosen["reference_asset_id"])
        location = locations.get(shot.get("location_id")) if shot.get("location_id") else None
        if location and location.get("reference_asset_ids"):
            add(location["reference_asset_ids"][0])
        for prop_id in shot.get("prop_ids", []):
            prop = props.get(prop_id)
            if prop and prop.get("reference_asset_ids"):
                add(prop["reference_asset_ids"][0])
        return ordered[:16]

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
