import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cineos.channels import ChannelError, CustomChannel, MediaChannel, OFFICIAL_API
from cineos.generation import quote, submit, sync
from cineos.project import Project


class OfficialMedia:
    provider = "official"
    endpoint = OFFICIAL_API

    def __init__(self):
        self.uploads = []
        self.submissions = []
        self.unconfirmed = False
        self.ready = False
        self.credential = "test-credential-marker"

    def require(self, *_features):
        return None

    def credential_marker(self, _project_id):
        return self.credential

    def upload(self, path):
        self.uploads.append(path)
        return {"file_id": "file_test"}

    def estimate(self, kind, values):
        return {"estimated_credits": 4, "model_id": "model-test"}

    def submit(self, kind, values, idempotency_key, max_credits):
        self.submissions.append((kind, values, idempotency_key, max_credits))
        if self.unconfirmed:
            self.unconfirmed = False
            raise ChannelError("NETWORK_ERROR", "timed out")
        return {"task_id": "remote-1", "status": "queued", "held_credits": 4}

    def task(self, remote_id, destination=None):
        response = {"task_id": remote_id, "status": "succeeded" if self.ready else "running"}
        if destination:
            destination.write_bytes(b"video fixture")
            response["downloaded_files"] = [str(destination)]
        return response

    def call(self, command, *args):
        if command in ("upscale-source", "upscale-asset"):
            return {"asset_id": "remote-asset", "status": "ready" if self.ready else "probing"}
        if command == "upscale-quote":
            return {"quote_id": "remote-quote", "credits": 8}
        if command == "voice-estimate":
            return {"estimated_credits": 10}
        if command == "voice-design":
            return {"task_id": "voice-remote", "status": "queued"}
        if command == "voice-task":
            if len(args) == 1:
                return {"status": "succeeded"}
            root = Path(args[-1].split("=", 1)[1])
            files = [root / "candidate-1.mp3", root / "candidate-2.mp3"]
            for path in files:
                path.write_bytes(b"audio fixture")
            return {"status": "succeeded", "downloaded_files": [str(path) for path in files]}
        raise AssertionError(command)


class GenerationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Project.create(Path(self.temp.name), "Opening")
        self.storyboard = {"characters": [{"id": "actor-1", "title": "Host"}], "scenes": [{
            "id": "scene-1", "title": "Opening", "shots": [{
                "id": "shot-1", "duration_seconds": 5, "prompt": "A figure enters.",
            }],
        }]}
        self.project.write_storyboard(self.storyboard)
        self.media = OfficialMedia()
        replacement = patch("cineos.generation.MediaChannel.locate", return_value=self.media)
        self.addCleanup(replacement.stop)
        replacement.start()

    def test_paid_retry_reuses_approved_budget_and_uploaded_reference(self):
        path = self.project.root / "input.png"
        path.write_bytes(b"image fixture")
        asset = self.project.add_asset(path, "image")
        self.project.bind_reference("shot-1", asset["id"])
        with self.assertRaisesRegex(ValueError, "Choose a generation channel"):
            quote(self.project, "video", "shot-1", None, {})
        self.project.set_channel("video", "official")
        with self.assertRaisesRegex(ValueError, "Confirm reference upload"):
            quote(self.project, "video", "shot-1", None, {})
        task = quote(self.project, "video", "shot-1", None, {}, allow_upload=True)
        task_id = task["id"]
        self.assertEqual(task["quote"]["estimated_credits"], 4)
        self.assertEqual(task["request"]["model"], "model-test")
        self.assertEqual(self.media.uploads, [path])
        self.assertEqual(self.media.submissions, [])
        with self.assertRaisesRegex(ValueError, "quoted 4 credits"):
            submit(self.project, task_id, max_credits=3)
        self.media.unconfirmed = True
        with self.assertRaises(ChannelError):
            submit(self.project, task_id, max_credits=4)
        reopened = Project.open(self.project.root)
        self.assertEqual(reopened.get_task(task_id)["status"], "unknown")
        self.media.credential = "new-credential-marker"
        with self.assertRaisesRegex(ChannelError, "Restore the API key"):
            submit(reopened, task_id, max_credits=4)
        self.assertEqual(len(self.media.submissions), 1)
        self.media.credential = "test-credential-marker"
        submitted = submit(reopened, task_id, max_credits=10)
        self.assertEqual(submitted["remote_id"], "remote-1")
        self.assertEqual(self.media.submissions[0], self.media.submissions[1])
        self.assertEqual(self.media.submissions[1][-1], 4)
        self.assertEqual(self.media.uploads, [path])
        self.assertEqual(sync(reopened, task_id)["status"], "running")
        self.media.ready = True
        finished = sync(reopened, task_id)
        self.assertEqual(finished["status"], "succeeded")
        self.assertTrue(reopened.resolve_asset(finished["asset_id"]).is_file())
        self.assertEqual(sync(reopened, task_id), finished)

    def test_shot_changes_require_a_fresh_quote_before_submitting(self):
        task = quote(self.project, "video", "shot-1", "official", {})
        self.storyboard["scenes"][0]["shots"][0]["prompt"] = "An edit after the quote."
        self.project.write_storyboard(self.storyboard)
        with self.assertRaisesRegex(ValueError, "shot changed"):
            submit(self.project, task["id"], max_credits=4)
        self.assertEqual(self.media.submissions, [])

    def test_voice_candidates_get_distinct_project_assets(self):
        task = quote(self.project, "voice", "actor-1", "official", {"description": "Soft voice", "candidate_count": 2})
        submit(self.project, task["id"], max_credits=10)
        finished = sync(self.project, task["id"])
        self.assertEqual(len(finished["asset_ids"]), 2)
        self.assertNotEqual(*finished["asset_ids"])

    def test_upscale_uses_persisted_source_when_external_upload_is_probing(self):
        path = self.project.root / "clip.mp4"
        path.write_bytes(b"video fixture")
        asset = self.project.add_asset(path, "video", target="shot-1")
        with self.assertRaisesRegex(ChannelError, "source is probing"):
            quote(self.project, "upscale", "shot-1", "official", {"source_asset_id": asset["id"]}, allow_upload=True)
        self.media.ready = True
        reopened = Project.open(self.project.root)
        task = quote(reopened, "upscale", "shot-1", "official", {"source_asset_id": asset["id"]})
        self.assertEqual(task["quote"]["quote_id"], "remote-quote")
        self.assertEqual(self.media.uploads, [path])


class MediaChannelTest(unittest.TestCase):
    def test_custom_does_not_load_official_skill_or_use_official_key(self):
        with patch.dict("os.environ", {"CINEOS_CUSTOM_API_BASE": "http://localhost:7131/v1",
                                    "CINEOS_MEDIA_SCRIPT": "/missing-script", "SCENESPINE_API_KEY": "official"}, clear=True):
            channel = MediaChannel.locate("custom")
            self.assertIsInstance(channel, CustomChannel)
            self.assertIn("video", channel.capabilities()["capabilities"])
            with self.assertRaisesRegex(ChannelError, "CINEOS_CUSTOM_API_KEY"):
                channel.estimate("video", {"duration": 5})
            with self.assertRaisesRegex(ChannelError, "Install SceneSpine Media Skill"):
                MediaChannel.locate("official")

    def test_custom_submit_passes_idempotency_and_server_budget(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def read(self, _limit):
                return b'{"ok":true,"data":{"task_id":"remote-1"}}'

        channel = CustomChannel("custom", "https://example.invalid/open")
        with patch.dict("os.environ", {"CINEOS_CUSTOM_API_KEY": "custom", "SCENESPINE_API_KEY": "official"}), \
                patch("cineos.channels.build_opener") as opener:
            opener.return_value.open.return_value = Response()
            channel.submit("video", {"prompt": "An entry", "audio": True, "duration": 5}, "stable-key", 9)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer custom")
            self.assertEqual(request.get_header("Idempotency-key"), "stable-key")
            self.assertEqual(request.full_url, "https://example.invalid/open/videos/generations")
            self.assertEqual(json.loads(request.data), {"duration_seconds": 5, "prompt": "An entry", "max_credits": 9,
                                                        "audio_sync": True})
