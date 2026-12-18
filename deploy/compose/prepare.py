"""Generate a private release from the corresponding Git checkout and loaded Docker images."""
import json
import pathlib
import subprocess
import sys

import yaml

root, out = map(pathlib.Path, sys.argv[1:])
sha = subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()


def tracked(name):
    return subprocess.check_output(["git", "-C", root, "show", f"{sha}:{name}"])


config = yaml.safe_load(tracked("compose.yaml"))
config["name"] = "pulsegate-ecs"
services = config["services"]
if set(services) != {"gateway", "upstream-a", "upstream-b"}:
    raise ValueError("Review changed service list before deployment")
for name, service in services.items():
    del service["build"]
    component = "gateway" if name == "gateway" else "mock"
    service.update(image=f"pulsegate-ecs/{component}:{sha[:7]}", pull_policy="never",
                   restart="unless-stopped", cap_drop=["ALL"],
                   logging={"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}})
services["gateway"]["ports"] = ["127.0.0.1:8080:8080"]
services["gateway"]["volumes"] = ["./gateway.yaml:/etc/pulsegate/config.yaml:ro"]
images = sorted({service["image"] for service in services.values()})
ids = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", *images])
out.mkdir()
(out / "images.ids").write_bytes(ids)
(out / "compose.yaml").write_text(json.dumps(config, indent=2) + "\n")
(out / "gateway.yaml").write_bytes(tracked("config/pulsegate.docker.yaml"))
(out / "source.sha").write_text(sha + "\n")
for name in ("check", "health"):
    (out / name).write_bytes(pathlib.Path(__file__).with_name(name).read_bytes())
files = ["compose.yaml", "gateway.yaml", "images.ids", "source.sha", "check", "health"]
(out / "SHA256SUMS").write_bytes(subprocess.check_output(["sha256sum", *files], cwd=out))
