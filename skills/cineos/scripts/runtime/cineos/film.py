"""Assemble and export the current sequence of adopted videos."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .project import Project, ProjectError, TERMINAL_TASK_STATES, _identifier


SIZES = {"1080p": (1920, 1080), "720p": (1280, 720), "1080p-vertical": (1080, 1920),
         "720p-vertical": (720, 1280), "1080p-square": (1080, 1080)}


def install_hint_ffmpeg() -> str:
    if sys.platform == "darwin":
        return "brew install ffmpeg"
    if sys.platform == "win32":
        return "winget install Gyan.FFmpeg"
    return "sudo apt-get install -y ffmpeg"


def _place_new_file(source: Path, destination: Path) -> None:
    if destination.exists():
        raise ProjectError(f"Destination already exists: {destination}")
    try:
        os.link(source, destination)
    except OSError:
        shutil.move(str(source), str(destination))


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
        raise ProjectError(
            f"ffmpeg (with libx264) and ffprobe are required before exporting an MP4. Install: {install_hint_ffmpeg()}"
        )
    if size not in SIZES or fps not in (24, 25, 30):
        raise ProjectError("Unsupported export size or frame rate")
    state = project.snapshot()
    initial = project.timeline_digest(state)
    shots = [shot for scene in state["scenes"] for shot in scene["shots"]]
    missing = [shot["id"] for shot in shots if not shot["adopted_asset_id"]]
    if missing and not draft:
        raise ProjectError("Shots awaiting adoption: " + ", ".join(missing))
    pending = [task["id"] for task in state["tasks"]
               if task["role"] == "upscale" and task["status"] not in TERMINAL_TASK_STATES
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
        _place_new_file(result, destination)

    metadata = {"draft": draft, "shots": [shot["id"] for shot in adopted], "frame_rate": fps,
                "width": width, "height": height}
    if not draft:
        metadata["source_digest"] = initial
    asset = project.add_asset(destination, "film", label="粗剪" if draft else "成片", metadata=metadata)
    return {"asset": asset, "missing_shots": missing, "pending_upscales": pending, "warnings": warnings}


def _probe_duration(ffprobe: str, source: Path) -> float:
    raw = _run([
        ffprobe, "-v", "error", "-show_entries", "format=duration:stream=duration",
        "-of", "json", str(source),
    ])
    info = json.loads(raw or "{}")
    candidates = [info.get("format", {}).get("duration")]
    candidates.extend(stream.get("duration") for stream in info.get("streams", []))
    for value in candidates:
        try:
            duration = float(value)
            if duration > 0:
                return duration
        except (TypeError, ValueError):
            continue
    return 0.0


def extract_frames(project: Project, asset_id: str, *, out_dir: str | None = None, count: int = 4) -> dict:
    asset_id = _identifier(asset_id, "asset ID")
    if type(count) is not int or not 1 <= count <= 6:
        raise ProjectError("Frame count must be an integer between 1 and 6")
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ProjectError(
            f"ffmpeg and ffprobe are required to extract review frames. Install: {install_hint_ffmpeg()}"
        )
    source = project.resolve_asset(asset_id, verify_hash=True)
    if "video" not in _streams(ffprobe, source):
        raise ProjectError(f"Asset {asset_id} does not contain a video stream")
    if out_dir:
        target_dir = (project.root / out_dir).resolve()
        if not target_dir.is_relative_to(project.root) or target_dir.is_relative_to(project.metadata):
            raise ProjectError("Frame output directory must be inside the project directory")
    else:
        target_dir = (project.metadata / "frames" / asset_id).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    duration = _probe_duration(ffprobe, source)
    if duration <= 0.2 or count == 1:
        timestamps = [round(min(0.1, duration / 2), 2) if duration > 0 else 0.0]
    else:
        margin = min(0.1, duration * 0.05)
        end = max(margin, duration - margin)
        timestamps = [round(margin + (end - margin) * index / (count - 1), 2) for index in range(count)]

    frames = []
    for index, ts in enumerate(timestamps, 1):
        destination = target_dir / f"frame-{index:02d}-t{ts:06.2f}.jpg"
        _run([
            ffmpeg, "-nostdin", "-v", "error", "-y",
            "-ss", f"{ts:.2f}", "-i", str(source),
            "-frames:v", "1", "-q:v", "2", str(destination),
        ])
        if not destination.is_file() or not destination.stat().st_size:
            raise ProjectError(f"ffmpeg failed to write review frame at {ts:.2f}s")
        frames.append({"index": index, "timestamp": ts, "path": str(destination)})
    return {"asset_id": asset_id, "duration": duration, "output_dir": str(target_dir), "frames": frames}


def add_commands(commands) -> None:
    film = commands.add_parser("film", help="Assemble adopted shots and extract review frames")
    actions = film.add_subparsers(dest="film_command", required=True)
    command = actions.add_parser("export", help="Export the adopted sequence as an MP4")
    command.add_argument("project", help="Path to the local project directory")
    command.add_argument("--out", required=True, help="MP4 path inside the project")
    command.add_argument("--size", choices=SIZES, default="1080p")
    command.add_argument("--fps", type=int, choices=(24, 25, 30), default=24)
    command.add_argument("--draft", action="store_true", help="Export adopted shots and report omissions")
    command.set_defaults(action=lambda args: export(Project.open(args.project), args.out, size=args.size,
                                                      fps=args.fps, draft=args.draft))

    frames = actions.add_parser("frames", help="Extract representative review frames from a video asset")
    frames.add_argument("project", help="Path to the local project directory")
    frames.add_argument("asset", help="Video asset ID")
    frames.add_argument("--out-dir", help="Optional output directory inside the project")
    frames.add_argument("--count", type=int, default=4, help="Number of frames to extract (1-6, default 4)")
    frames.set_defaults(action=lambda args: extract_frames(Project.open(args.project), args.asset,
                                                             out_dir=args.out_dir, count=args.count))
