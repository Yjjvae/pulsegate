"""Exercise the release generator and health gate without changing the host."""
from pathlib import Path
import json
import os
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.out = self.tmp / "release"
        self.refs = self.tmp / "refs"
        self.refs.write_text("".join(
            f"127.0.0.1:15000/pulsegate/{name}@sha256:{digit * 64}\n"
            for name, digit in (("gateway", "a"), ("mock", "b"))))

    def prepare(self):
        return subprocess.run(["python3", HERE / "prepare.py", ROOT, self.refs, self.out],
                              capture_output=True, text=True)

    def test_pinned_private_compose(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        model = json.loads(subprocess.check_output(
            ["docker", "compose", "config", "--format", "json"], cwd=self.out))
        self.assertEqual(model["name"], "pulsegate-ecs")
        for name, service in model["services"].items():
            self.assertNotIn("build", service)
            self.assertIn("@sha256:", service["image"])
            self.assertEqual(service["pull_policy"], "never")
            if name == "gateway":
                port, = service["ports"]
                self.assertEqual((port["host_ip"], port["published"]), ("127.0.0.1", "8080"))
                self.assertTrue(service["volumes"][0]["read_only"])
            else:
                self.assertFalse(service.get("ports"))

    def test_reject_mutable_tag(self):
        self.refs.write_text(self.refs.read_text().replace("@sha256:" + "a" * 64, ":latest"))
        self.assertNotEqual(self.prepare().returncode, 0)
        self.assertFalse(self.out.exists())

    def test_health_rejects_wrong_body_or_status(self):
        for name, script in (
            ("docker", "echo 127.0.0.1:8080"),
            ("curl", 'while [ "$1" != -o ]; do shift; done\nprintf "%s\\n" "$BODY" >"$2"\necho "$STATUS"'),
        ):
            path = self.tmp / name
            path.write_text("#!/bin/sh\n" + script + "\n")
            path.chmod(0o700)
        body = "hello from mock upstream"
        for status, reply, ok in [("200", body, True), ("200", "partial", False), ("503", body, False)]:
            env = dict(os.environ, PATH=f"{self.tmp}:{os.environ['PATH']}", BODY=reply, STATUS=status)
            result = subprocess.run(["bash", HERE / "health"], env=env, capture_output=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)


if __name__ == "__main__":
    unittest.main()
