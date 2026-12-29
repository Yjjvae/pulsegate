#!/usr/bin/env python3
"""Offline checks for the P7.1 demo; no cluster or kubeconfig access."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parent


def manifests(filename):
    return list(yaml.safe_load_all((ROOT / filename).read_text(encoding="utf-8")))


class ManifestTest(unittest.TestCase):
    def setUp(self):
        (self.configmap,) = manifests("configmap.yaml")
        (self.deployment,) = manifests("deployment.yaml")
        (self.service,) = manifests("service.yaml")
        self.mock, self.mock_service = manifests("mock-upstream.yaml")
        self.spec = self.deployment["spec"]
        self.pod = self.spec["template"]["spec"]
        (self.gateway,) = self.pod["containers"]
        self.config = yaml.safe_load(self.configmap["data"]["config.yaml"])

    def test_service_selectors_and_ports_match_pods(self):
        for deployment, service in (
            (self.deployment, self.service), (self.mock, self.mock_service)
        ):
            labels = deployment["spec"]["template"]["metadata"]["labels"]
            self.assertEqual(labels, deployment["spec"]["selector"]["matchLabels"])
            self.assertEqual(labels, service["spec"]["selector"])
            self.assertEqual("ClusterIP", service["spec"]["type"])
            self.assertFalse(service["spec"].get("publishNotReadyAddresses", False))
            self.assertNotIn("externalIPs", service["spec"])
            for port in service["spec"]["ports"]:
                self.assertNotIn("nodePort", port)
                (container,) = deployment["spec"]["template"]["spec"]["containers"]
                self.assertIn(port["targetPort"], {p["name"] for p in container["ports"]})
        self.assertNotEqual(self.service["spec"]["selector"], self.mock_service["spec"]["selector"])
        self.assertEqual(self.config["server"]["listen_port"], self.service["spec"]["ports"][0]["port"])
        self.assertEqual(self.config["server"]["listen_port"], self.gateway["ports"][0]["containerPort"])
        self.assertEqual(
            [f'{self.mock_service["metadata"]["name"]}:{self.mock_service["spec"]["ports"][0]["port"]}'],
            self.config["upstreams"][0]["endpoints"],
        )

    def test_versioned_config_read_only_and_static(self):
        self.assertIs(self.configmap["immutable"], True)
        name = self.configmap["metadata"]["name"]
        self.assertRegex(name, r"^pulsegate-config-v[0-9]+$")
        (volume,) = self.pod["volumes"]
        (mount,) = self.gateway["volumeMounts"]
        self.assertEqual(name, volume["configMap"]["name"])
        self.assertEqual(volume["name"], mount["name"])
        self.assertIs(mount["readOnly"], True)
        self.assertEqual([{"key": "config.yaml", "path": "config.yaml"}],
                         volume["configMap"]["items"])
        self.assertEqual(["--config", mount["mountPath"] + "/config.yaml"], self.gateway["args"])
        self.assertNotIn("command", self.gateway)  # Preserve exec-form image ENTRYPOINT/TERM.
        self.assertEqual("0.0.0.0", self.config["server"]["listen_host"])
        self.assertEqual(1, self.config["server"]["io_threads"])
        self.assertNotIn("redis", self.config)
        self.assertNotIn("global_rate_limit", self.config)
        self.assertEqual([{"path_prefix": "/api/", "upstream": "demo"}],
                         self.config["routes"])

    def test_rolling_update_and_shutdown_budget(self):
        self.assertEqual(2, self.spec["replicas"])
        self.assertEqual("RollingUpdate", self.spec["strategy"]["type"])
        self.assertEqual({"maxUnavailable": 0, "maxSurge": 1},
                         self.spec["strategy"]["rollingUpdate"])
        self.assertGreaterEqual(self.spec["revisionHistoryLimit"], 2)
        self.assertGreaterEqual(self.spec["minReadySeconds"], 1)
        self.assertGreater(self.spec["progressDeadlineSeconds"], self.spec["minReadySeconds"])
        command = self.gateway["lifecycle"]["preStop"]["exec"]["command"]
        self.assertEqual("/bin/sleep", command[0])
        delay = int(command[1])
        self.assertGreater(delay, 0)
        grace = self.pod["terminationGracePeriodSeconds"] * 1000
        self.assertGreaterEqual(grace, delay * 1000 + self.config["server"]["graceful_shutdown_ms"] + 10000)

    def test_probes_use_local_health_not_upstream(self):
        for key, path in (
            ("startupProbe", "/livez"), ("livenessProbe", "/livez"),
            ("readinessProbe", "/readyz"),
        ):
            self.assertEqual({"path": path, "port": "http"}, self.gateway[key]["httpGet"])
            self.assertGreater(self.gateway[key]["periodSeconds"], 0)
            self.assertGreater(self.gateway[key]["failureThreshold"], 0)

    def test_minimum_security_and_bounded_resources(self):
        for deployment in (self.deployment, self.mock):
            pod = deployment["spec"]["template"]["spec"]
            self.assertIs(pod["automountServiceAccountToken"], False)
            for key in ("hostNetwork", "hostPID", "hostIPC"):
                self.assertFalse(pod.get(key, False))
            self.assertEqual(
                {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001,
                 "seccompProfile": {"type": "RuntimeDefault"}},
                pod["securityContext"],
            )
            for volume in pod.get("volumes", []):
                self.assertNotIn("hostPath", volume)
            for container in pod["containers"]:
                security = container["securityContext"]
                self.assertIs(security["allowPrivilegeEscalation"], False)
                self.assertIs(security["readOnlyRootFilesystem"], True)
                self.assertFalse(security.get("privileged", False))
                self.assertEqual(["ALL"], security["capabilities"]["drop"])
                for bound in ("requests", "limits"):
                    self.assertTrue(container["resources"][bound]["cpu"])
                    self.assertTrue(container["resources"][bound]["memory"])

    def test_https_variant_preserves_base_and_mounts_certificates(self):
        (tls_configmap,) = manifests("https/configmap.yaml")
        self.assertIs(tls_configmap["immutable"], True)
        self.assertNotEqual(tls_configmap["metadata"]["name"], self.configmap["metadata"]["name"])
        config = yaml.safe_load(tls_configmap["data"]["config.yaml"])
        tls = config["server"].pop("tls")
        self.assertEqual(self.config, config)
        (patch,) = manifests("https/deployment.patch.yaml")
        pod = patch["spec"]["template"]["spec"]
        self.assertEqual({"fsGroup": 10001}, pod["securityContext"])
        (gateway,) = pod["containers"]
        self.assertEqual("gateway", gateway["name"])
        self.assertNotIn("image", gateway)
        for name in ("startupProbe", "readinessProbe", "livenessProbe"):
            self.assertEqual({"httpGet": {"scheme": "HTTPS"}}, gateway[name])
        self.assertEqual([{"name": "tls", "mountPath": "/etc/pulsegate-tls", "readOnly": True}],
                         gateway["volumeMounts"])
        config_path = Path(self.gateway["volumeMounts"][0]["mountPath"])
        tls_path = Path(gateway["volumeMounts"][0]["mountPath"])
        self.assertNotEqual(config_path, tls_path)
        self.assertNotIn(config_path, tls_path.parents)
        self.assertNotIn(tls_path, config_path.parents)
        config_volume, tls_volume = pod["volumes"]
        self.assertEqual({"name": "config", "configMap": {"name": tls_configmap["metadata"]["name"]}},
                         config_volume)
        self.assertEqual("tls", tls_volume["name"])
        self.assertEqual("pulsegate-tls-v1", tls_volume["secret"]["secretName"])
        self.assertEqual(0o440, tls_volume["secret"]["defaultMode"])
        items = {item["key"]: "/etc/pulsegate-tls/" + item["path"]
                 for item in tls_volume["secret"]["items"]}
        self.assertEqual({"tls.crt": tls["certificate_chain_file"],
                          "tls.key": tls["private_key_file"]}, items)

    def test_demo_image_refs_are_explicit_and_local(self):
        for deployment, image in (
            (self.deployment, "pulsegate-gateway:p7-demo-v1"),
            (self.mock, "pulsegate-mock:p7-demo-v1"),
        ):
            (container,) = deployment["spec"]["template"]["spec"]["containers"]
            self.assertEqual(image, container["image"])
            self.assertEqual("Never", container["imagePullPolicy"])


if __name__ == "__main__":
    unittest.main()
