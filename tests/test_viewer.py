import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from cineos.project import Project
from cineos.viewer import create_server


class DirectorBoardTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "项目"
        self.project = Project.create(self.root, "纸飞机")
        self.project.write_script("分镜预览不需要返回完整剧本。")
        self.project.write_storyboard({
            "scenes": [{"id": "scene", "title": "天台", "shots": [
                {"id": "shot", "title": "起飞", "prompt": "逆光", "duration_seconds": 4},
            ]}],
        })
        (self.root / "片段.mp4").write_bytes(b"0123456789")
        self.asset = self.project.add_asset("片段.mp4", "video", target="shot", metadata={"private": "unused"})
        self.server = create_server(self.root)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.base = urlsplit(self.server.url).path

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def get(self, route, *, headers=None, method="GET"):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            client.request(method, route, headers=headers or {})
            response = client.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            client.close()

    def test_board_and_snapshot_follow_the_local_project(self):
        status, headers, page = self.get(self.base)
        self.assertEqual(status, 200)
        self.assertIn(b"board.js", page)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(self.get(self.base + "board.css")[0], 200)

        state = json.loads(self.get(self.base + "snapshot")[2])
        self.assertEqual(state["title"], "纸飞机")
        self.assertNotIn("script", state)
        self.assertNotIn("path", state["assets"][0])
        self.assertNotIn("metadata", state["assets"][0])
        self.project.adopt_asset("shot", self.asset["id"])
        changed = json.loads(self.get(self.base + "snapshot")[2])
        self.assertGreater(changed["revision"], state["revision"])
        self.assertEqual(changed["scenes"][0]["shots"][0]["adopted_asset_id"], self.asset["id"])

    def test_video_streaming_head_and_download(self):
        path = self.base + "asset/" + self.asset["id"]
        status, headers, data = self.get(path, headers={"Range": "bytes=2-4"})
        self.assertEqual((status, data), (206, b"234"))
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertEqual(headers["Content-Range"], "bytes 2-4/10")
        self.assertEqual(self.get(path, headers={"Range": "bytes=-2"})[2], b"89")
        status, headers, data = self.get(path, headers={"Range": "bytes=11-"})
        self.assertEqual((status, data, headers["Content-Range"]), (416, b"", "bytes */10"))
        status, headers, data = self.get(path + "?download", method="HEAD")
        self.assertEqual((status, data, headers["Content-Length"]), (200, b"", "10"))
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_only_authorized_media_and_no_mutation(self):
        status, headers, _ = self.get(self.base + "snapshot", method="POST")
        self.assertEqual((status, headers["Allow"]), (405, "GET, HEAD"))
        self.assertEqual(self.get("/snapshot")[0], 404)
        self.assertEqual(self.get(self.base, headers={"Host": "other.example"})[0], 403)
        self.assertEqual(self.get(self.base, headers={"Origin": "https://other.example"})[0], 403)
        self.assertEqual(self.get(self.base + "asset/%2E%2E%2F.cineos%2Fproject.json")[0], 404)
        document = self.root / "未公开.html"
        document.write_text("<script>window.alert(1)</script>", encoding="utf-8")
        private_asset = self.project.add_asset(document, "document")
        self.assertEqual(self.get(self.base + "asset/" + private_asset["id"])[0], 404)


if __name__ == "__main__":
    unittest.main()
