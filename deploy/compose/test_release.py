"""Exercise the release generator and health gate without changing the host."""
from pathlib import Path
import json
import os
import subprocess
import sys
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
        docker = self.tmp / "docker"
        docker.write_text("#!/bin/sh\necho gateway-id\necho mock-id\n")
        docker.chmod(0o700)

    def prepare(self):
        return subprocess.run([sys.executable, HERE / "prepare.py", ROOT, self.out],
                              env=dict(os.environ, PATH=f"{self.tmp}:{os.environ['PATH']}"),
                              capture_output=True, text=True)

    def test_generated_model_before_compose_normalization(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        model = json.loads((self.out / "compose.yaml").read_text())
        self.assertEqual(model["name"], "pulsegate-ecs")
        self.assertEqual(set(model["services"]), {"gateway", "upstream-a", "upstream-b"})
        for name, service in model["services"].items():
            self.assertNotIn("build", service)
            self.assertEqual(service["pull_policy"], "never")
            self.assertEqual(service["cap_drop"], ["ALL"])
            self.assertRegex(service["image"], r"^pulsegate-ecs/(gateway|mock):[a-f0-9]{7}$")
            if name == "gateway":
                self.assertEqual(service["ports"], ["127.0.0.1:8080:8080"])
                self.assertEqual(service["volumes"], ["./gateway.yaml:/etc/pulsegate/config.yaml:ro"])
            else:
                self.assertFalse(service.get("ports"))

    def test_pinned_private_compose(self):
        # Use the real Compose CLI, not the image-inspect stub used by prepare().
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        model = json.loads(subprocess.check_output(
            ["docker", "compose", "config", "--format", "json"], cwd=self.out))
        self.assertEqual(model["name"], "pulsegate-ecs")
        for name, service in model["services"].items():
            self.assertNotIn("build", service)
            self.assertRegex(service["image"], r"^pulsegate-ecs/(gateway|mock):[a-f0-9]{7}$")
            self.assertEqual(service["pull_policy"], "never")
            if name == "gateway":
                port, = service["ports"]
                self.assertEqual((port["host_ip"], str(port["published"]), port["target"]),
                                 ("127.0.0.1", "8080", 8080))
                self.assertTrue(service["volumes"][0]["read_only"])
            else:
                self.assertFalse(service.get("ports"))

    def test_pin_loaded_images(self):
        self.assertEqual(self.prepare().returncode, 0)
        self.assertEqual((self.out / "images.ids").read_text(), "gateway-id\nmock-id\n")

    def test_release_checksums_and_exact_source_configuration(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        sha = subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual((self.out / "source.sha").read_text(), sha + "\n")
        expected = subprocess.check_output(["git", "-C", ROOT, "show",
                                            f"{sha}:config/pulsegate.docker.yaml"])
        self.assertEqual((self.out / "gateway.yaml").read_bytes(), expected)
        checked = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=self.out,
                                 capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_health_rejects_wrong_body_or_status(self):
        for name, script in (
            ("docker", "echo 127.0.0.1:8080"),
            ("curl", 'while [ "$1" != -o ]; do shift; done\nprintf "%s\\n" "$BODY" >"$2"\necho "$STATUS"'),
        ):
            path = self.tmp / name
            path.write_text("#!/bin/sh\n" + script + "\n")
            path.chmod(0o700)
        body = "hello from mock upstream"
        for status, reply, ok in [("200", body, True), ("200", "partial", False),
                                  ("200", body + "\n", False), ("503", body, False)]:
            env = dict(os.environ, PATH=f"{self.tmp}:{os.environ['PATH']}", BODY=reply, STATUS=status)
            result = subprocess.run(["bash", HERE / "health"], env=env, capture_output=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)


if __name__ == "__main__":
    unittest.main()
