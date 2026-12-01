import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cineos.film import export
from cineos.project import Project, ProjectError


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are not installed")
class FilmTest(unittest.TestCase):
    def test_export_adopted_videos_and_preserve_sound(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "短剧 样例"
            project = Project.create(root, "场景测试")
            project.write_storyboard({"scenes": [{"id": "scene-a", "title": "接头", "shots": [
                {"id": f"shot-{index}", "title": f"镜头 {index}", "prompt": "城市街巷", "duration_seconds": 1}
                for index in range(2)
            ]}]})
            for index, color in enumerate(("navy", "teal")):
                source = root / f"shot {index}.mp4"
                args = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=160x90:d=1"]
                if index == 0:
                    args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=1"]
                subprocess.run([*args, "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
                asset = project.add_asset(source, "video", target=f"shot-{index}")
                project.adopt_asset(f"shot-{index}", asset["id"])
            result = export(project, "导出/样例.mp4", size="720p", fps=24)
            self.assertEqual(result["warnings"], ["shot-1: silent source"])
            path = project.resolve_asset(result["asset"]["id"], verify_hash=True)
            tracks = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                                              "-of", "csv=p=0", str(path)], text=True)
            self.assertEqual(set(tracks.splitlines()), {"video", "audio"})
            self.assertEqual(Project.open(root).status()["stage"], "exported")
            with self.assertRaisesRegex(ProjectError, "already exists"):
                export(project, "导出/样例.mp4", size="720p", fps=24)
