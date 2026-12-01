"""Build flat WorkBuddy Skill ZIP and plugins with their local runtime included."""

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "cineos"
sys.path.insert(0, str(ROOT / "src"))
from cineos.release import VERSION  # noqa: E402


def zip_tree(source: Path, output: Path) -> None:
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            entry = ZipInfo(path.relative_to(source).as_posix())
            entry.compress_type = ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, path.read_bytes())


def build(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    with TemporaryDirectory() as temporary:
        stage = Path(temporary)
        skill = stage / "workbuddy"
        shutil.copytree(SKILL, skill, ignore=ignore)
        shutil.copytree(ROOT / "src" / "cineos", skill / "scripts" / "runtime" / "cineos", ignore=ignore)
        shutil.copyfile(ROOT / "LICENSE", skill / "LICENSE")
        workbuddy = output / "cineos-workbuddy.zip"
        zip_tree(skill, workbuddy)

        plugin = stage / "plugin"
        shutil.copytree(skill, plugin / "skills" / "cineos")
        for name in (".claude-plugin", ".codex-plugin"):
            shutil.copytree(ROOT / name, plugin / name)
        shutil.copyfile(ROOT / "LICENSE", plugin / "LICENSE")
        plugins = output / "cineos-plugins.zip"
        zip_tree(plugin, plugins)

    checksums = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (workbuddy, plugins)}
    (output / "sha256.json").write_text(json.dumps(checksums, indent=2) + "\n", encoding="utf-8")


def build_platform(output: Path) -> None:
    release = output / "releases" / VERSION
    build(release)
    checksums = json.loads((release / "sha256.json").read_text(encoding="utf-8"))
    manifest = {"name": "cineos", "manifest_schema": 1, "version": VERSION, "files": checksums}
    (output / "version.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(ROOT / "install.md", output / "install.md")
    for filename in ("index.html", "release.js"):
        shutil.copyfile(ROOT / "platform" / filename, output / filename)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--platform", action="store_true", help="Build the platform download and update directory")
    args = parser.parse_args()
    (build_platform if args.platform else build)(args.output)
