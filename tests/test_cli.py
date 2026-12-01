import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CliTest(unittest.TestCase):
    def run_cineos(self, *args, stdin=None):
        return subprocess.run([sys.executable, "-m", "cineos", *args], cwd=ROOT, text=True,
                              input=stdin, capture_output=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})

    def test_start_create_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            project = str(Path(directory) / "示例 项目")
            init = self.run_cineos("project", "init", project, "--title", "试镜")
            self.assertEqual(init.returncode, 0, init.stderr)
            self.assertEqual(json.loads(init.stdout)["stage"], "setup")
            script = self.run_cineos("script", "write", project, "-", stdin="主角走进候场区。")
            self.assertEqual(script.returncode, 0, script.stderr)
            self.assertEqual(json.loads(script.stdout)["version"], 1)
            resume = self.run_cineos("project", "status", project)
            self.assertEqual(resume.returncode, 0, resume.stderr)
            self.assertEqual(json.loads(resume.stdout)["next_actions"], [{"action": "storyboard_write"}])

    def test_missing_project_reports_json_error(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_cineos("project", "status", directory)
            self.assertEqual(result.returncode, 1)
            self.assertIn("No CineOS project", json.loads(result.stderr)["error"])
