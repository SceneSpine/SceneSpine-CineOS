import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cineos import release


class ReleaseTest(unittest.TestCase):
    def test_download_checks_the_platform_manifest_and_package(self):
        payload = b"test archive"
        checksum = hashlib.sha256(payload).hexdigest()
        files = {name: checksum for name in release.PACKAGES.values()}
        manifest = json.dumps({"name": "cineos", "manifest_schema": 1, "version": "0.2.0", "files": files}).encode()
        with tempfile.TemporaryDirectory() as directory, patch.object(release, "_fetch", side_effect=[manifest, payload]) as fetch:
            result = release.download("workbuddy", Path(directory))
            self.assertEqual(Path(result["archive"]).read_bytes(), payload)
            self.assertEqual(fetch.call_args_list[1].args[0], "releases/0.2.0/cineos-workbuddy.zip")

    def test_checksum_error_leaves_no_release_file(self):
        files = {name: "0" * 64 for name in release.PACKAGES.values()}
        manifest = json.dumps({"name": "cineos", "manifest_schema": 1, "version": "0.2.0", "files": files}).encode()
        with tempfile.TemporaryDirectory() as directory, patch.object(release, "_fetch", side_effect=[manifest, b"bad"]):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                release.download("plugins", Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])
