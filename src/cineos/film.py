"""Assemble and export the current sequence of adopted videos."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .project import Project, ProjectError


SIZES = {"1080p": (1920, 1080), "720p": (1280, 720), "1080p-vertical": (1080, 1920),
         "720p-vertical": (720, 1280), "1080p-square": (1080, 1080)}


def _run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)
    if result.returncode:
        detail = result.stderr.strip()[-1800:]
        raise ProjectError(f"{Path(command[0]).name} failed: {detail}")
    return result.stdout


def _streams(ffprobe: str, source: Path) -> set[str]:
    raw = _run([ffprobe, "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", str(source)])
    return {stream["codec_type"] for stream in json.loads(raw).get("streams", [])}


def _transcode(ffmpeg: str, source: Path, target: Path, *, has_audio: bool,
               width: int, height: int, fps: int) -> None:
    video_filter = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}")
    command = [ffmpeg, "-nostdin", "-v", "error", "-i", str(source)]
    if has_audio:
        command += ["-map", "0:v:0", "-map", "0:a:0", "-af", "apad"]
    else:
        command += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                    "-map", "0:v:0", "-map", "1:a:0"]
    command += ["-vf", video_filter, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ac", "2", "-ar", "48000", "-shortest", str(target)]
    _run(command)


def export(project: Project, output: str, *, size: str, fps: int, draft: bool = False) -> dict:
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ProjectError("Install ffmpeg (with libx264) and ffprobe before exporting an MP4")
    if size not in SIZES or fps not in (24, 25, 30):
        raise ProjectError("Unsupported export size or frame rate")
    state = project.snapshot()
    initial = project.timeline_digest(state)
    shots = [shot for scene in state["scenes"] for shot in scene["shots"]]
    missing = [shot["id"] for shot in shots if not shot["adopted_asset_id"]]
    if missing and not draft:
        raise ProjectError("Shots awaiting adoption: " + ", ".join(missing))
    pending = [task["id"] for task in state["tasks"]
               if task["role"] == "upscale" and task["status"] not in {"succeeded", "failed", "cancelled"}
               and any(shot["id"] == task["target"] and shot["version"] == task.get("shot_version")
                       for shot in shots)]
    if pending and not draft:
        raise ProjectError("Current shots are awaiting upscale: " + ", ".join(pending))
    adopted = [shot for shot in shots if shot["adopted_asset_id"]]
    if not adopted:
        raise ProjectError("Adopt at least one video before export")

    destination = (project.root / output).resolve()
    if destination.suffix.lower() != ".mp4" or not destination.is_relative_to(project.root) \
            or destination.is_relative_to(project.metadata):
        raise ProjectError("Export destination must be an MP4 inside the project directory")
    if destination.exists():
        raise ProjectError("Export destination already exists. Use a new filename")
    destination.parent.mkdir(parents=True, exist_ok=True)
    width, height = SIZES[size]
    warnings = []

    with tempfile.TemporaryDirectory(prefix=".cineos-export-", dir=destination.parent) as temporary:
        stage = Path(temporary)
        files = []
        for index, shot in enumerate(adopted):
            source = project.resolve_asset(shot["adopted_asset_id"], verify_hash=True)
            kinds = _streams(ffprobe, source)
            if "video" not in kinds:
                raise ProjectError(f"Adopted asset for {shot['id']} has no video stream")
            if "audio" not in kinds:
                warnings.append(f"{shot['id']}: silent source")
            segment = f"segment-{index:04}.mp4"
            _transcode(ffmpeg, source, stage / segment, has_audio="audio" in kinds,
                       width=width, height=height, fps=fps)
            files.append(f"file '{segment}'\n")
        manifest = stage / "sequence.txt"
        manifest.write_text("".join(files), encoding="utf-8")
        result = stage / "result.mp4"
        _run([ffmpeg, "-nostdin", "-v", "error", "-f", "concat", "-safe", "1", "-i", str(manifest),
              "-c", "copy", "-movflags", "+faststart", str(result)])
        if "video" not in _streams(ffprobe, result):
            raise ProjectError("Export verification found no video stream")
        if initial != project.timeline_digest():
            raise ProjectError("The adopted sequence changed during export. Read the project and retry")
        os.link(result, destination)

    metadata = {"draft": draft, "shots": [shot["id"] for shot in adopted], "frame_rate": fps,
                "width": width, "height": height}
    if not draft:
        metadata["source_digest"] = initial
    asset = project.add_asset(destination, "film", label="粗剪" if draft else "成片", metadata=metadata)
    return {"asset": asset, "missing_shots": missing, "pending_upscales": pending, "warnings": warnings}


def add_commands(commands) -> None:
    film = commands.add_parser("film", help="Assemble adopted shots")
    actions = film.add_subparsers(dest="film_command", required=True)
    command = actions.add_parser("export", help="Export the adopted sequence as an MP4")
    command.add_argument("project", help="Path to the local project directory")
    command.add_argument("--out", required=True, help="MP4 path inside the project")
    command.add_argument("--size", choices=SIZES, default="1080p")
    command.add_argument("--fps", type=int, choices=(24, 25, 30), default=24)
    command.add_argument("--draft", action="store_true", help="Export adopted shots and report omissions")
    command.set_defaults(action=lambda args: export(Project.open(args.project), args.out, size=args.size,
                                                      fps=args.fps, draft=args.draft))
