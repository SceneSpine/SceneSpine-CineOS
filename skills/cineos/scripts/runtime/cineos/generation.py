"""Quote, authorize, and resume media generation for a local project."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .channels import ChannelError, CustomChannel, INSTALL_URL, MediaChannel
from .project import Project


KINDS = ("image", "video", "voice", "upscale")
OPTIONS = {
    "image": {"prompt", "model", "resolution", "ratio", "quality", "reference_asset_ids",
              "negative_prompt", "auto_inject"},
    "video": {"prompt", "model", "resolution", "ratio", "tier", "duration", "audio", "reference_asset_ids",
              "negative_prompt", "on_screen_text", "allow_bgm", "auto_inject"},
    "voice": {"description", "preview_text", "candidate_count"},
    "upscale": {"source_asset_id", "resolution", "service", "bitrate_level", "frame_rate"},
}
RESULT_KIND = {"image": "image", "video": "video", "voice": "voice", "upscale": "video"}
RESULT_SUFFIX = {"image": "png", "video": "mp4", "upscale": "mp4"}
MAX_QUOTE_AGE = timedelta(minutes=15)
_VIDEO_BASE_NEGATIVE = ("blurry", "flickering", "morphing face", "duplicate subjects", "watermark")
_VIDEO_SUBTITLE_NEGATIVE = ("text overlay", "subtitles", "captions")
_VIDEO_DIALOGUE_SUBTITLE_NEGATIVE = ("burned-in subtitles", "on-screen dialogue text")
_VIDEO_BGM_NEGATIVE = ("background music", "bgm", "soundtrack", "musical score")
_VIDEO_SILENT_NEGATIVE = ("人声对白", "旁白", "独白")
_VIDEO_VOICE_REF_NEGATIVE = ("播放或复述音色样本",)


def _validate_text(value: object, name: str, max_length: int = 2000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length or "\x00" in value:
        raise ValueError(f"{name} must be non-empty text up to {max_length} characters.")
    return value.strip()


def _positive_int(value: object, name: str, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer between 1 and {maximum}.")
    return value


def _options(kind: str, request: object) -> dict:
    if not isinstance(request, dict) or request.keys() - OPTIONS[kind]:
        allowed = ", ".join(sorted(OPTIONS[kind]))
        raise ValueError(f"Invalid request fields. Allowed for {kind}: {allowed}.")
    values = dict(request)
    if kind in ("image", "video"):
        values["prompt"] = _validate_text(values.get("prompt"), "prompt", 4000)
        values.setdefault("resolution", "2K" if kind == "image" else "720p")
        values.setdefault("ratio", "16:9")
        refs = values.pop("reference_asset_ids", [])
        if not isinstance(refs, list) or len(refs) > 16:
            raise ValueError("reference_asset_ids must be a list of up to 16 asset IDs.")
        values["reference_asset_ids"] = [_validate_text(ref, "reference asset ID", 180) for ref in refs]
        if "negative_prompt" in values:
            neg = values["negative_prompt"]
            if not isinstance(neg, str) or len(neg) > 1000 or "\x00" in neg:
                raise ValueError("negative_prompt must be text up to 1000 characters.")
            values["negative_prompt"] = neg.strip()
        values.setdefault("auto_inject", True)
        if not isinstance(values["auto_inject"], bool):
            raise ValueError("auto_inject must be true or false.")
    if kind == "video":
        values["duration"] = _positive_int(values.get("duration", 5), "duration", 300)
        values.setdefault("audio", True)
        if not isinstance(values["audio"], bool):
            raise ValueError("audio must be true or false.")
        for flag in ("on_screen_text", "allow_bgm"):
            values.setdefault(flag, False)
            if not isinstance(values[flag], bool):
                raise ValueError(f"{flag} must be true or false.")
    if kind == "voice":
        values["description"] = _validate_text(values.get("description"), "description")
        if "preview_text" in values:
            values["preview_text"] = _validate_text(values["preview_text"], "preview_text")
        values["candidate_count"] = _positive_int(values.get("candidate_count", 1), "candidate_count", 3)
    if kind == "upscale":
        values["source_asset_id"] = _validate_text(values.get("source_asset_id"), "source_asset_id", 180)
        values.setdefault("resolution", "1080p")
        values.setdefault("frame_rate", "source")
        if values["frame_rate"] != "source":
            values["frame_rate"] = _positive_int(values["frame_rate"], "frame_rate", 120)
    for key in ("model", "resolution", "ratio", "quality", "tier", "service", "bitrate_level"):
        if key in values:
            values[key] = _validate_text(values[key], key, 180)
    return values


def _flags(values: dict, *names: str) -> list[str]:
    return [f"--{name.replace('_', '-')}={values[name]}" for name in names if name in values]


def _channel_id(channel: MediaChannel | CustomChannel) -> str:
    return hashlib.sha256(channel.endpoint.encode()).hexdigest()


def _asset(project: Project, asset_id: str) -> tuple[dict, Path]:
    assets = {asset["id"]: asset for asset in project.snapshot()["assets"]}
    if asset_id not in assets:
        raise ValueError(f"Unknown asset: {asset_id}")
    asset = assets[asset_id]
    return asset, project.resolve_asset(asset_id, verify_hash=True)


def _upload(channel: MediaChannel | CustomChannel, path: Path) -> str:
    value = channel.upload(path).get("file_id")
    if not isinstance(value, str) or not re.fullmatch(r"file_[A-Za-z0-9_-]{1,190}", value):
        raise ChannelError("INVALID_UPLOAD_RESPONSE", "The channel did not return a file ID.")
    return value


def _sources(project: Project, channel: MediaChannel | CustomChannel, kind: str, values: dict,
             target: str, allow_upload: bool, credential: str) -> dict:
    if kind in ("image", "video"):
        refs = values["reference_asset_ids"]
        if refs and not allow_upload:
            raise ValueError("Confirm reference upload for this channel with --allow-upload before requesting this quote.")
        assets = [_asset(project, asset_id) for asset_id in refs]
        values["file_ids"] = [_upload(channel, path) for _, path in assets]
    if kind == "upscale":
        source_asset_id = values["source_asset_id"]
        asset, path = _asset(project, source_asset_id)
        if asset["kind"] != "video":
            raise ValueError("The upscale source must be a project video asset.")
        if asset.get("target") not in (None, target):
            raise ValueError("The selected upscale source belongs to a different shot.")
        tasks = project.snapshot()["tasks"]
        prior = next((task for task in tasks if task.get("asset_id") == source_asset_id
                      and task.get("provider") == channel.provider and task.get("role") == "video"
                      and task.get("remote_id") and task.get("request", {}).get("channel_id") == _channel_id(channel)
                      and task.get("request", {}).get("credential_marker") == credential), None)
        cached = asset.get("metadata", {}).get("upscale_source", {})
        if prior:
            source = channel.call("upscale-source", f"--generation-task-id={prior['remote_id']}")
        elif (cached.get("channel_id") == _channel_id(channel) and cached.get("credential_marker") == credential
              and cached.get("platform_asset_id")):
            source = channel.call("upscale-asset", _remote_id(cached, "platform_asset_id"))
        elif allow_upload:
            source = channel.call("upscale-source", f"--file-id={_upload(channel, path)}")
            platform_asset_id = _remote_id(source, "asset_id", "id")
            project.update_asset_metadata(source_asset_id, {"upscale_source": {
                "channel_id": _channel_id(channel), "credential_marker": credential, "platform_asset_id": platform_asset_id,
            }})
        else:
            raise ValueError("This video must be uploaded for upscaling. Confirm with --allow-upload.")
        values["source_platform_asset_id"] = _remote_id(source, "asset_id", "id")
        source_state = source.get("status")
        if source_state not in (None, "ready"):
            detail = f"The source is {source_state}. Its asset ID is {values['source_platform_asset_id']}."
            if source_state in ("probing", "pending", "uploading"):
                raise ChannelError("UPSCALE_SOURCE_PENDING", f"{detail} Retry the source quote after the probe completes.")
            raise ChannelError("UPSCALE_SOURCE_UNAVAILABLE", detail)
    return values


def _amount(response: dict) -> int:
    credits = response.get("estimated_credits", response.get("credits"))
    if type(credits) is not int or credits < 0:
        raise ChannelError("INVALID_QUOTE", "The channel did not return a valid estimate in credits.")
    return credits


def _remote_id(response: dict, *keys: str) -> str:
    for key in keys:
        value = response.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", value):
            return value
    raise ChannelError("INVALID_REMOTE_ID", "The channel did not return a valid task or asset ID.")


def _compose_prompt(
    kind: str,
    raw_prompt: str,
    *,
    snapshot: dict,
    shot: dict | None,
    reference_asset_ids: list[str],
    negative_prompt: str,
    on_screen_text: bool,
    allow_bgm: bool,
    auto_inject: bool,
) -> tuple[str, dict]:
    if not auto_inject:
        return raw_prompt, {"auto_injected": False}
    style = snapshot.get("style") if isinstance(snapshot.get("style"), dict) else {}
    prefix = str((style.get("style_prefix") if kind == "video" else style.get("image_style_prefix")) or "").strip()
    text = raw_prompt
    style_applied = False
    if prefix and not text.startswith(prefix):
        text = f"{prefix}，{text}"
        style_applied = True

    assets = {asset["id"]: asset for asset in snapshot.get("assets", [])}
    has_voice = kind == "video" and any(
        assets.get(asset_id, {}).get("kind") in ("audio", "voice")
        for asset_id in reference_asset_ids
    )
    voice_guard = False
    if has_voice and "仅用于辨识" not in text and "音色特征" not in text:
        text = f"{text}\n参考音频仅用于辨识对应角色的音色特征，台词只念本镜对白，不复述音色试听样本。"
        voice_guard = True

    neg_terms: list[str] = []
    seen: set[str] = set()

    def add_term(term: str) -> None:
        cleaned = term.strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            neg_terms.append(cleaned)

    if kind == "video":
        for term in _VIDEO_BASE_NEGATIVE:
            add_term(term)
        if not on_screen_text:
            for term in _VIDEO_SUBTITLE_NEGATIVE:
                add_term(term)
            if "台词：" in raw_prompt:
                for term in _VIDEO_DIALOGUE_SUBTITLE_NEGATIVE:
                    add_term(term)
        if not allow_bgm:
            for term in _VIDEO_BGM_NEGATIVE:
                add_term(term)
        if "台词：" not in raw_prompt and (not shot or not shot.get("dialogue")):
            for term in _VIDEO_SILENT_NEGATIVE:
                add_term(term)
        if has_voice:
            for term in _VIDEO_VOICE_REF_NEGATIVE:
                add_term(term)

    for source in (style.get("negative_prompt") or "", negative_prompt or ""):
        for part in re.split(r"[,，\n]+", str(source)):
            add_term(part)

    applied_terms: list[str] = []
    if neg_terms and "反向约束（避免出现）：" not in text:
        clause = f"\n反向约束（避免出现）：{', '.join(neg_terms)}"
        if len(text) + len(clause) <= 4000:
            text = text + clause
            applied_terms = neg_terms

    return text, {
        "auto_injected": True,
        "style_prefix_applied": style_applied,
        "voice_guard_applied": voice_guard,
        "negative_terms": applied_terms,
    }


def quote(project: Project, kind: str, target: str, provider: str | None, request: dict, *, allow_upload: bool = False) -> dict:
    if kind not in KINDS:
        raise ValueError(f"Unsupported generation kind: {kind}")
    snapshot = project.snapshot()
    provider = provider or snapshot["channel_preferences"].get(kind)
    if not provider:
        raise ValueError("Choose a generation channel first: --channel official or --channel custom.")
    if provider == "custom" and kind not in ("image", "video"):
        raise ValueError("Custom media channels are supported only for image and video generation.")
    shot = next((entry for scene in snapshot["scenes"] for entry in scene["shots"] if entry["id"] == target), None)
    entity_ids = {
        *(row["id"] for row in snapshot.get("characters", [])),
        *(row["id"] for row in snapshot.get("locations", [])),
        *(row["id"] for row in snapshot.get("props", [])),
    }
    if kind == "voice":
        if not any(character["id"] == target for character in snapshot["characters"]):
            raise ValueError(f"Unknown character: {target}")
    elif kind == "image":
        if not shot and target not in entity_ids:
            raise ValueError(f"Unknown shot or entity: {target}")
    elif not shot:
        raise ValueError(f"Unknown shot: {target}")
    if kind in ("image", "video") and isinstance(request, dict):
        request = dict(request)
        if shot:
            request.setdefault("prompt", shot["prompt"])
            if "reference_asset_ids" not in request:
                request["reference_asset_ids"] = (
                    Project.resolve_shot_references(snapshot, shot) if kind == "video" else []
                )
            if kind == "video" and "duration" not in request:
                request["duration"] = math.ceil(shot["duration_seconds"])
        else:
            request.setdefault("reference_asset_ids", [])
    values = _options(kind, request)
    if kind in ("image", "video"):
        raw_prompt = values["prompt"]
        composed_prompt, injection = _compose_prompt(
            kind,
            raw_prompt,
            snapshot=snapshot,
            shot=shot,
            reference_asset_ids=values["reference_asset_ids"],
            negative_prompt=values.pop("negative_prompt", ""),
            on_screen_text=bool(values.pop("on_screen_text", False)),
            allow_bgm=bool(values.pop("allow_bgm", False)),
            auto_inject=bool(values.pop("auto_inject", True)),
        )
        values["raw_prompt"] = raw_prompt
        values["prompt"] = composed_prompt
        values["injection"] = injection
    channel = MediaChannel.locate(provider)
    features = [{"image": "image", "video": "video", "voice": "voice_design", "upscale": "video_upscale"}[kind]]
    if kind in ("image", "video"):
        features.extend(("generation_max_credits", "generation_download"))
    channel.require(*features)
    credential = channel.credential_marker(snapshot["project_id"])
    values = _sources(project, channel, kind, values, target, allow_upload, credential)
    if kind in ("image", "video"):
        estimate = channel.estimate(kind, values)
        if isinstance(estimate.get("model_id"), str) and estimate["model_id"]:
            values["model"] = _validate_text(estimate["model_id"], "quoted model", 180)
    elif kind == "voice":
        estimate = channel.call("voice-estimate", *_flags(values, "description", "preview_text", "candidate_count"))
    else:
        estimate = channel.call("upscale-quote", f"--asset-id={values['source_platform_asset_id']}",
                                *_flags(values, "resolution", "service", "bitrate_level", "frame_rate"))
    expires_at = (datetime.now(timezone.utc) + MAX_QUOTE_AGE).isoformat()
    raw_expiry = estimate.get("expires_at")
    price = {"estimated_credits": _amount(estimate), "expires_at": raw_expiry if isinstance(raw_expiry, str) else expires_at}
    if kind == "upscale":
        price["quote_id"] = _remote_id(estimate, "quote_id")
    values["channel_id"] = _channel_id(channel)
    values["credential_marker"] = credential
    return project.prepare_task(kind, target, provider, values, price,
                                expected_shot_version=shot["version"] if shot and kind != "voice" else None)


def _channel_for(task: dict) -> MediaChannel | CustomChannel:
    channel = MediaChannel.locate(task["provider"])
    if _channel_id(channel) != task["request"].get("channel_id"):
        raise ChannelError("CHANNEL_CHANGED", "Restore the channel endpoint used to prepare this task before resuming it.")
    return channel


def _ensure_fresh(expires_at: object) -> None:
    try:
        timestamp = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        fresh = timestamp.tzinfo is not None and timestamp > datetime.now(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        fresh = False
    if not fresh:
        raise ValueError("This quote expired. Review a new quote before submitting.")


def submit(project: Project, task_id: str, *, max_credits: int) -> dict:
    with project.lock_task(task_id):
        return _submit(project, task_id, max_credits)


def _submit(project: Project, task_id: str, max_credits: int) -> dict:
    task = project.get_task(task_id)
    if task["status"] not in ("prepared", "unknown") or task.get("remote_id"):
        return task
    estimate = _amount(task["quote"])
    if type(max_credits) is not int or max_credits < estimate:
        raise ValueError(f"Authorize at least the quoted {estimate} credits to submit this task.")
    channel = _channel_for(task)
    snapshot = project.snapshot()
    approved = task.get("metadata", {}).get("max_credits")
    if channel.credential_marker(snapshot["project_id"]) != task["request"].get("credential_marker"):
        if approved is not None:
            raise ChannelError("SUBMISSION_CREDENTIAL_CHANGED", "Restore the API key used for the unconfirmed submission to retry safely.")
        raise ChannelError("QUOTE_CREDENTIAL_CHANGED", "The API key changed after this quote. Prepare a fresh quote before submitting.")
    if approved is None:
        _ensure_fresh(task["quote"].get("expires_at"))
        if task.get("shot_version") is not None:
            shot = next((shot for scene in snapshot["scenes"] for shot in scene["shots"] if shot["id"] == task["target"]), None)
            if not shot or shot["version"] != task["shot_version"]:
                raise ValueError("The shot changed after this quote. Prepare a fresh quote before submitting.")
        # Freeze the exact ceiling before any paid request so retries reuse the same body.
        max_credits = estimate
        task = project.record_task(task_id, "unknown", metadata={"max_credits": max_credits})
    else:
        if max_credits < approved:
            raise ValueError(f"The pending submission was authorized for {approved} credits.")
        max_credits = approved
    try:
        accepted = _submit_channel(channel, task, max_credits)
    except ChannelError as exc:
        if exc.code in ("CREDIT_CAP_EXCEEDED", "PRICE_CHANGED", "QUOTE_EXPIRED"):
            project.record_task(task_id, "failed", error=str(exc), metadata={"channel_error": exc.code})
        raise
    return project.record_task(task_id, "submitted", remote_id=_remote_id(accepted, "task_id", "job_id", "id"),
                               metadata={"max_credits": max_credits, **_receipt(accepted)})


def _submit_channel(channel: MediaChannel | CustomChannel, task: dict, max_credits: int) -> dict:
    args = [f"--idempotency-key={task['idempotency_key']}"]
    values = task["request"]
    kind = task["role"]
    if kind in ("image", "video"):
        channel.require("generation_max_credits", "generation_download")
        return channel.submit(kind, values, task["idempotency_key"], max_credits)
    if kind == "voice":
        channel.require("voice_design")
        return channel.call("voice-design", *args, f"--max-credits={max_credits}",
                            *_flags(values, "description", "preview_text", "candidate_count"))
    if kind == "upscale":
        channel.require("video_upscale")
        return channel.call("upscale", *args, f"--quote-id={task['quote']['quote_id']}")
    raise ValueError(f"Unsupported generation kind: {kind}")


def _receipt(status: dict) -> dict:
    saved = {key: status[key] for key in ("held_credits", "settled_credits", "credits", "progress")
             if type(status.get(key)) is int or (type(status.get(key)) is float and math.isfinite(status[key]))}
    for key in ("billing_status", "status"):
        if isinstance(status.get(key), str) and re.fullmatch(r"[A-Za-z_]{1,40}", status[key]):
            saved["remote_status" if key == "status" else key] = status[key]
    return saved


def _output_path(project: Project, task_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,180}", task_id):
        raise ValueError("Invalid task identifier.")
    root = Path(project.root).resolve()
    out = root / "assets" / "generated" / task_id
    if out.resolve() != out:
        raise ValueError("Generated asset directory cannot be a symlink.")
    out.mkdir(parents=True, exist_ok=True)
    return out


def sync(project: Project, task_id: str) -> dict:
    with project.lock_task(task_id):
        return _sync(project, task_id)


def _sync(project: Project, task_id: str) -> dict:
    task = project.get_task(task_id)
    if task["status"] in ("prepared", "succeeded", "failed", "canceled", "cancelled"):
        return task
    if not task.get("remote_id"):
        raise ChannelError("SUBMISSION_UNCONFIRMED", "Retry generation submit for this same task with the previously authorized credits.")
    channel = _channel_for(task)
    remote_id = _remote_id(task, "remote_id")
    kind = task["role"]
    command = {"image": "task", "video": "task", "voice": "voice-task", "upscale": "upscale-task"}[kind]
    status = channel.task(remote_id) if kind in ("image", "video") else channel.call(command, remote_id)
    remote_status = status.get("status")
    receipt = _receipt(status)
    if remote_status in ("failed", "cancelled", "canceled", "abandoned", "expired"):
        final = "failed" if remote_status == "failed" else "canceled"
        return project.record_task(task_id, final, error=f"Channel task {remote_status}.", metadata=receipt)
    if remote_status == "reconciliation_required":
        return project.record_task(task_id, "unknown", error="Channel task requires reconciliation. Retain its ID and contact support.", metadata=receipt)
    if remote_status != "succeeded":
        return project.record_task(task_id, "running", metadata=receipt)
    output = _output_path(project, task_id)
    if kind == "voice":
        channel.require("voice_design")
        downloads = channel.call(command, remote_id, f"--out-dir={output}")
    else:
        destination = output / f"result.{RESULT_SUFFIX[kind]}"
        if destination.resolve() != destination:
            raise ValueError("Generated asset path cannot be a symlink.")
        if kind in ("image", "video"):
            channel.require("generation_download")
            downloads = channel.task(remote_id, destination)
        else:
            downloads = channel.call(command, remote_id, f"--out={destination}")
    paths = downloads.get("downloaded_files")
    if not isinstance(paths, list) or not paths:
        raise ChannelError("MEDIA_DOWNLOAD_INCOMPLETE", "The remote result is ready. Retry sync to finish the download.")
    assets = []
    existing = {entry["path"]: entry for entry in project.snapshot()["assets"]}
    for index, value in enumerate(paths, 1):
        if not isinstance(value, str):
            raise ValueError("The channel returned an invalid downloaded asset path.")
        path = Path(value).resolve()
        if not path.is_relative_to(output) or not path.is_file() or not path.stat().st_size:
            raise ValueError("The channel did not save a readable file in the task's output directory.")
        relative = path.relative_to(project.root).as_posix()
        asset = existing.get(relative)
        if not asset:
            label = f"Voice candidate {index}" if kind == "voice" else f"{kind.capitalize()} result"
            source = task["request"].get("source_asset_id")
            asset = project.add_asset(path, RESULT_KIND[kind], label, target=task.get("target"), source_asset_id=source)
        assets.append(asset["id"])
    return project.record_task(task_id, "succeeded", asset_id=assets[0], asset_ids=assets, metadata=receipt)


def _read_json(path: str) -> object:
    if path == "-":
        return json.load(sys.stdin)
    with Path(path).open(encoding="utf-8") as handle:
        return json.load(handle)


def _upscale_estimate(args) -> dict:
    channel = MediaChannel.locate("official")
    channel.require("video_upscale")
    return channel.call("upscale-estimate", *_flags(vars(args), "source_width", "source_height", "duration",
                                                    "source_frame_rate", "resolution", "frame_rate"))


def _choose(args) -> dict:
    if args.channel == "custom" and args.kind not in ("image", "video"):
        raise ValueError("Custom channels support only image and video generation.")
    return Project.open(args.project).set_channel(args.kind, args.channel)


def add_commands(subparsers) -> None:
    parser = subparsers.add_parser("generation", help="Quote, submit, and recover paid media tasks")
    actions = parser.add_subparsers(dest="operation", required=True)
    check = actions.add_parser("capabilities", help="Check installed media Skill capabilities without contacting the channel")
    check.add_argument("--channel", choices=("official", "custom"), default="official")
    check.set_defaults(action=lambda args: _capabilities(args.channel))

    choose = actions.add_parser("choose", help="Remember an explicitly chosen channel for a media kind")
    choose.add_argument("project")
    choose.add_argument("kind", choices=KINDS)
    choose.add_argument("channel", choices=("official", "custom"))
    choose.set_defaults(action=_choose)

    compare = actions.add_parser("estimate-upscale", help="Estimate the upscale cost before generating a source video")
    compare.add_argument("--source-width", required=True, type=int)
    compare.add_argument("--source-height", required=True, type=int)
    compare.add_argument("--source-frame-rate", required=True, type=float)
    compare.add_argument("--duration", required=True, type=float)
    compare.add_argument("--resolution", default="1080p")
    compare.add_argument("--frame-rate", default="source")
    compare.set_defaults(action=_upscale_estimate)

    cost = actions.add_parser("quote", help="Prepare a generation quote and record it in a local project")
    cost.add_argument("project")
    cost.add_argument("kind", choices=KINDS)
    cost.add_argument("target", help="Stable shot or character ID")
    cost.add_argument("--request", required=True, help="JSON request file, or - for stdin")
    cost.add_argument("--channel", choices=("official", "custom"))
    cost.add_argument("--allow-upload", action="store_true", help="Authorize uploading the selected reference assets")
    cost.set_defaults(action=lambda args: quote(Project.open(args.project), args.kind, args.target,
                                                args.channel, _read_json(args.request), allow_upload=args.allow_upload))

    pay = actions.add_parser("submit", help="Submit a quoted task after explicit budget approval")
    pay.add_argument("project")
    pay.add_argument("task_id")
    pay.add_argument("--max-credits", type=int, required=True)
    pay.set_defaults(action=lambda args: submit(Project.open(args.project), args.task_id, max_credits=args.max_credits))

    fetch = actions.add_parser("sync", help="Check a submitted task and import its completed result")
    fetch.add_argument("project")
    fetch.add_argument("task_id")
    fetch.set_defaults(action=lambda args: sync(Project.open(args.project), args.task_id))


def _capabilities(provider: str) -> dict:
    try:
        return {"channel": provider, **MediaChannel.locate(provider).capabilities()}
    except ChannelError as exc:
        result = {"channel": provider, "capabilities": [], "code": exc.code, "message": str(exc)}
        if provider == "official":
            result["install_url"] = INSTALL_URL
        return result
