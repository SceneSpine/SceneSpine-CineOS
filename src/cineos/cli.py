"""Structured command-line interface for agent hosts."""

from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
import sys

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


def _script_write(args):
    return _project(args).write_script(_read(args.source), expected_revision=args.revision)


def _storyboard_write(args):
    return _project(args).write_storyboard(json.loads(_read(args.source)), expected_revision=args.revision)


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

    script = _group(commands, "script", "Manage the screenplay")
    _command(script, "write", "Write a new screenplay version", _script_write, revision=True).add_argument(
        "source", help="UTF-8 screenplay file, or - to read stdin")

    storyboard = _group(commands, "storyboard", "Manage the scene and shot structure")
    _command(storyboard, "write", "Validate and write a storyboard", _storyboard_write, revision=True).add_argument(
        "source", help="JSON storyboard file, or - to read stdin")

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
