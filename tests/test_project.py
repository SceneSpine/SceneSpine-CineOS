from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pathlib import Path

from cineos.project import Project, ProjectError


def storyboard(prompt="Push in on the empty stage.", *, shot_id="shot-1"):
    return {"characters": [{"id": "actor-1", "title": "Host"}], "scenes": [{
        "id": "scene-1", "title": "Opening", "shots": [{
            "id": shot_id, "title": "Reveal", "duration_seconds": 5, "prompt": prompt,
        }],
    }]}


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Project.create(Path(self.temp.name) / "示例 project", "Opening")
        self.project.write_script("A figure crosses the empty stage.")
        self.project.write_storyboard(storyboard())

    def media(self, filename, content=b"asset"):
        path = self.project.root / filename
        path.write_bytes(content)
        return path

    def test_recover_task_and_adopt_result_in_new_session(self):
        task = self.project.prepare_task("video", "shot-1", "official", {"prompt": "Opening"},
                                         quote={"credits": 4}, idempotency_key="cineos-key")
        resumed = Project.open(self.project.root)
        duplicate = resumed.prepare_task("video", "shot-1", "official", {"prompt": "Opening"},
                                         quote={"credits": 4}, idempotency_key="cineos-key")
        self.assertEqual(task["id"], duplicate["id"])
        with self.assertRaisesRegex(ProjectError, "different request"):
            resumed.prepare_task("video", "shot-1", "official", {"prompt": "Changed"}, idempotency_key="cineos-key")
        remote = resumed.record_task(task["id"], "running", remote_id="remote-1")
        self.assertEqual(resumed.get_task(task["id"])["remote_id"], remote["remote_id"])
        self.assertIn({"action": "task_recover", "task_id": task["id"]}, resumed.status()["next_actions"])
        asset = resumed.add_asset(self.media("result.mp4"), "video", target="shot-1")
        resumed.record_task(task["id"], "succeeded", asset_id=asset["id"])
        self.assertEqual(resumed.status()["next_actions"], [{"action": "review_candidates", "shot_id": "shot-1"}])
        resumed.adopt_asset("shot-1", asset["id"])
        self.assertEqual(resumed.status()["stage"], "review")
        resumed.add_asset(self.media("film.mp4"), "film", metadata={"source_digest": resumed.timeline_digest()})
        self.assertEqual(resumed.status()["stage"], "exported")

    def test_shot_change_keeps_older_candidate_and_invalidates_adoption(self):
        task = self.project.prepare_task("video", "shot-1", "official", {})
        asset = self.project.add_asset(self.media("old.mp4"), "video", target="shot-1")
        self.project.record_task(task["id"], "succeeded", asset_id=asset["id"])
        self.project.adopt_asset("shot-1", asset["id"])
        revision = self.project.status()["revision"]
        self.project.write_storyboard(storyboard("New prompt"), expected_revision=revision)
        self.assertEqual(self.project.status()["next_actions"], [{"action": "prepare_generation", "shot_id": "shot-1"}])
        with self.assertRaisesRegex(ProjectError, "Current revision"):
            self.project.write_storyboard(storyboard("Conflict"), expected_revision=revision)
        hd_task = self.project.prepare_task("upscale", "shot-1", "official", {})
        hd_asset = self.project.add_asset(self.media("hd.mp4"), "video", target="shot-1", source_asset_id=asset["id"])
        self.project.record_task(hd_task["id"], "succeeded", asset_id=hd_asset["id"])
        with self.assertRaisesRegex(ProjectError, "earlier shot version"):
            self.project.adopt_asset("shot-1", hd_asset["id"])
        self.assertEqual(self.project.adopt_asset("shot-1", hd_asset["id"], allow_stale=True)["adopted_asset_id"],
                         hd_asset["id"])

    def test_paths_and_file_versions(self):
        outside = Path(self.temp.name) / "outside.wav"
        outside.write_bytes(b"private")
        with self.assertRaisesRegex(ProjectError, "inside the project"):
            self.project.add_asset(outside, "audio")
        with self.assertRaisesRegex(ProjectError, "inside the project"):
            self.project.add_asset(self.project.path, "document")
        path = self.media("ref.wav")
        asset = self.project.add_asset(path, "voice", target="actor-1")
        self.project.bind_voice("actor-1", asset["id"])
        self.assertEqual(self.project.add_asset(path, "voice", target="actor-1")["id"], asset["id"])
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ProjectError, "registered version"):
            self.project.resolve_asset(asset["id"], verify_hash=True)
        with self.assertRaisesRegex(ProjectError, "older asset version"):
            self.project.add_asset(path, "voice", target="actor-1")

    def test_invalid_storyboard_is_atomic(self):
        previous = self.project.snapshot()
        invalid = storyboard()
        invalid["scenes"][0]["shots"].append({"id": "shot-1", "duration_seconds": 2, "prompt": "Duplicate"})
        with self.assertRaisesRegex(ProjectError, "Duplicate shot ID"):
            self.project.write_storyboard(invalid)
        self.assertEqual(self.project.snapshot(), previous)

    def test_old_id_and_quote_cannot_be_used_for_a_new_shot(self):
        self.project.write_storyboard(storyboard("Edited after quote"))
        with self.assertRaisesRegex(ProjectError, "fresh quote"):
            self.project.prepare_task("video", "shot-1", "official", {}, expected_shot_version=1)
        self.project.write_storyboard(storyboard(shot_id="shot-2"))
        with self.assertRaisesRegex(ProjectError, "Shot ID was removed"):
            self.project.write_storyboard(storyboard())

    def test_concurrent_task_preparation_reuses_idempotency_key(self):
        def submit():
            resumed = Project.open(self.project.root)
            return resumed.prepare_task("video", "shot-1", "official", {}, idempotency_key="same-operation")["id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            identifiers = list(pool.map(lambda _: submit(), range(8)))
        self.assertEqual(len(set(identifiers)), 1)
        self.assertEqual(len(self.project.snapshot()["tasks"]), 1)
