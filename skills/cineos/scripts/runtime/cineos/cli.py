"""Structured command-line interface for agent hosts."""

from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
import shutil
import sys

from .channels import ChannelError, INSTALL_URL, MediaChannel
from .film import install_hint_ffmpeg
from .project import ASSET_KINDS, TASK_STATES, Project, ProjectError


def _read(path: str) -> str:
    return sys.stdin.read() if path == "-" else Path(path).expanduser().read_text(encoding="utf-8")


def _project(args: argparse.Namespace) -> Project:
    return Project.open(args.project)


def _command(commands, name, help_text, action, *, project=True, revision=False):
    command = commands.add_parser(name, help=help_text)
    command.set_defaults(action=action)
    if project:
        command.add_argument("project", help="Path to the local project directory")
    if revision:
        command.add_argument("--revision", type=int, help="Require the project to be at this revision")
    return command


def _group(commands, name, help_text):
    return commands.add_parser(name, help=help_text).add_subparsers(dest=f"{name}_command", required=True)


def _init(args):
    return Project.create(args.project, args.title).status()


def _project_style(args):
    if args.style_prefix is None and args.image_style_prefix is None and args.negative_prompt is None:
        return dict(_project(args).snapshot().get("style", {}))
    return _project(args).set_style(
        style_prefix=args.style_prefix,
        image_style_prefix=args.image_style_prefix,
        negative_prompt=args.negative_prompt,
        expected_revision=args.revision,
    )


def _env_check(_args):
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    ffmpeg_ok = bool(ffmpeg_path and ffprobe_path)
    try:
        caps = MediaChannel.locate("official").capabilities()
        media_status = {"installed": True, **caps, "install_url": INSTALL_URL}
    except ChannelError as exc:
        media_status = {
            "installed": False,
            "code": exc.code,
            "message": str(exc),
            "install_url": INSTALL_URL,
            "install_hint": "Fetch install.md and install scenespine-media into ~/.agents/skills/scenespine-media (or host skill dir).",
        }
    return {
        "platform": sys.platform,
        "python_version": sys.version.split()[0],
        "python_ok": sys.version_info >= (3, 10),
        "ffmpeg": {
            "installed": ffmpeg_ok,
            "ffmpeg": ffmpeg_path,
            "ffprobe": ffprobe_path,
            "install_command": None if ffmpeg_ok else install_hint_ffmpeg(),
        },
        "media_skill": media_status,
        "ready_for_export": ffmpeg_ok,
        "ready_for_official_generation": bool(media_status["installed"]),
    }


def _script_write(args):
    return _project(args).write_script(_read(args.source), expected_revision=args.revision)


def _storyboard_write(args):
    return _project(args).write_storyboard(json.loads(_read(args.source)), expected_revision=args.revision)


def _storyboard_patch(args):
    return _project(args).patch_shot(args.shot, json.loads(_read(args.source)), expected_revision=args.revision)


def _storyboard_staging(args):
    return _project(args).set_scene_staging(args.scene, json.loads(_read(args.source)), expected_revision=args.revision)


def _asset_add(args):
    return _project(args).add_asset(args.path, args.kind, args.label, target=args.target,
                                    source_asset_id=args.source_asset_id)


def _asset_bind(args):
    return _project(args).bind_reference(args.shot, args.asset, remove=args.remove, expected_revision=args.revision)


def _asset_voice(args):
    return _project(args).bind_voice(args.character, args.asset, expected_revision=args.revision)


def _asset_adopt(args):
    return _project(args).adopt_asset(args.shot, args.asset, allow_stale=args.allow_stale,
                                      expected_revision=args.revision)


def _asset_adopt_entity(args):
    return _project(args).adopt_entity_asset(args.entity_type, args.entity_id, args.asset,
                                             form_id=args.form, expected_revision=args.revision)


def _asset_bind_staging(args):
    return _project(args).bind_scene_staging_reference(
        args.scene,
        args.view,
        args.asset,
        label=args.label,
        observation=args.observation,
        expected_revision=args.revision,
    )


def _task_prepare(args):
    return _project(args).prepare_task(args.role, args.target, args.provider, json.loads(_read(args.request)),
                                       quote=json.loads(_read(args.quote)) if args.quote else None,
                                       idempotency_key=args.idempotency_key)


def _task_record(args):
    return _project(args).record_task(args.task, args.status, remote_id=args.remote_id, asset_id=args.asset,
                                      asset_ids=args.candidate, error=args.error)


def _preview_open(args):
    from .viewer import launch

    return launch(_project(args).root, port=args.port)


def _preview_serve(args):
    from .viewer import serve

    serve(_project(args).root, port=args.port)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cineos", description="SceneSpine CineOS local film production tools")
    commands = parser.add_subparsers(dest="command", required=True)

    project = _group(commands, "project", "Create and resume local projects")
    _command(project, "init", "Initialize a local project", _init).add_argument("--title", required=True)
    _command(project, "status", "Read progress and next actions", lambda args: _project(args).status())
    _command(project, "snapshot", "Print the project snapshot", lambda args: _project(args).snapshot())
    style_cmd = _command(project, "style", "Read or update project style prefixes and negative prompt",
                         _project_style, revision=True)
    style_cmd.add_argument("--style-prefix", help="Video style prefix prepended to video prompts")
    style_cmd.add_argument("--image-style-prefix", help="Image style prefix prepended to image prompts")
    style_cmd.add_argument("--negative-prompt", help="Comma-separated default negative constraints")

    env_group = _group(commands, "env", "Inspect local dependencies and installation commands")
    _command(env_group, "check", "Check Python, ffmpeg, and media Skill readiness", _env_check, project=False)

    script = _group(commands, "script", "Manage the screenplay")
    _command(script, "write", "Write a new screenplay version", _script_write, revision=True).add_argument(
        "source", help="UTF-8 screenplay file, or - to read stdin")

    storyboard = _group(commands, "storyboard", "Manage the scene and shot structure")
    _command(storyboard, "write", "Validate and write a storyboard", _storyboard_write, revision=True).add_argument(
        "source", help="JSON storyboard file, or - to read stdin")
    patch_cmd = _command(storyboard, "patch", "Patch a single shot without rewriting the whole storyboard",
                         _storyboard_patch, revision=True)
    patch_cmd.add_argument("shot", help="Shot ID to update")
    patch_cmd.add_argument("source", help="JSON patch file, or - to read stdin")
    staging_cmd = _command(storyboard, "staging", "Set or clear scene-level spatial staging",
                           _storyboard_staging, revision=True)
    staging_cmd.add_argument("--scene", required=True, help="Scene ID to configure")
    staging_cmd.add_argument("source", help="JSON staging file (or null), or - to read stdin")
    _command(storyboard, "audit", "Run structural and continuity QA checks on the storyboard",
             lambda args: _project(args).audit_storyboard())

    asset = _group(commands, "asset", "Register, bind and adopt local assets")
    asset_add = _command(asset, "add", "Register a file inside the project", _asset_add)
    asset_add.add_argument("path")
    asset_add.add_argument("--kind", choices=sorted(ASSET_KINDS), required=True)
    asset_add.add_argument("--label", default="")
    asset_add.add_argument("--target")
    asset_add.add_argument("--source-asset-id")
    asset_bind = _command(asset, "bind", "Bind a reference to a shot", _asset_bind, revision=True)
    asset_bind.add_argument("shot")
    asset_bind.add_argument("asset")
    asset_bind.add_argument("--remove", action="store_true")
    asset_voice = _command(asset, "voice", "Adopt a voice reference for a character", _asset_voice, revision=True)
    asset_voice.add_argument("character")
    asset_voice.add_argument("asset")
    asset_adopt = _command(asset, "adopt", "Adopt a video candidate for a shot", _asset_adopt, revision=True)
    asset_adopt.add_argument("shot")
    asset_adopt.add_argument("asset")
    asset_adopt.add_argument("--allow-stale", action="store_true", help="Adopt a reviewed candidate from an earlier shot version")
    adopt_entity = _command(asset, "adopt-entity", "Adopt a reference image for a character form, location or prop",
                            _asset_adopt_entity, revision=True)
    adopt_entity.add_argument("entity_type", choices=("character", "location", "prop"))
    adopt_entity.add_argument("entity_id")
    adopt_entity.add_argument("asset")
    adopt_entity.add_argument("--form", help="Character form ID (defaults to default form)")
    bind_staging = _command(asset, "bind-staging", "Bind an establishing reference image or video to a scene staging view",
                            _asset_bind_staging, revision=True)
    bind_staging.add_argument("--scene", required=True, help="Scene ID")
    bind_staging.add_argument("--view", required=True, help="Staging view ID")
    bind_staging.add_argument("--asset", required=True, help="Reference image or video asset ID")
    bind_staging.add_argument("--label", help="Optional display label for the camera view")
    bind_staging.add_argument("--observation", help="Optional visual inspection note for the bound reference")

    task = _group(commands, "task", "Persist and recover asynchronous tasks")
    prepare = _command(task, "prepare", "Record a generation request before submission", _task_prepare)
    prepare.add_argument("--role", required=True)
    prepare.add_argument("--target", required=True)
    prepare.add_argument("--provider", required=True)
    prepare.add_argument("--request", required=True, help="JSON request file, or - to read stdin")
    prepare.add_argument("--quote", help="JSON quote file")
    prepare.add_argument("--idempotency-key")
    record = _command(task, "record", "Record a remote task receipt or status", _task_record)
    record.add_argument("task")
    record.add_argument("status", choices=sorted(TASK_STATES))
    record.add_argument("--remote-id")
    record.add_argument("--asset")
    record.add_argument("--candidate", action="append")
    record.add_argument("--error")
    _command(task, "recover", "Read the original request and task IDs", lambda args: _project(args).get_task(args.task)).add_argument("task")

    preview = _group(commands, "preview", "Open the read-only director board")
    _command(preview, "open", "Start the local board in the background", _preview_open).add_argument("--port", type=int, default=0)
    _command(preview, "serve", "Run the local board in the foreground", _preview_serve).add_argument("--port", type=int, default=0)

    for module_name in ("generation", "film", "release"):
        try:
            module = importlib.import_module(f".{module_name}", __package__)
        except ModuleNotFoundError as exc:
            if exc.name != f"{__package__}.{module_name}":
                raise
        else:
            module.add_commands(commands)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        value = args.action(args)
        if value is not None:
            print(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (ProjectError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
