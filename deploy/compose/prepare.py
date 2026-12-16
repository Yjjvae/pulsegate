"""Generate a private release from the corresponding Git checkout and digest list."""
import json
import pathlib
import re
import subprocess
import sys

import yaml

root, refs, out = map(pathlib.Path, sys.argv[1:])
sha = subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()


def tracked(name):
    return subprocess.check_output(["git", "-C", root, "show", f"{sha}:{name}"])


gateway, mock = refs.read_text().splitlines()
for component, image in (("gateway", gateway), ("mock", mock)):
    if not re.fullmatch(r"127\.0\.0\.1:15000/pulsegate/" + component + r"@sha256:[a-f0-9]{64}", image):
        raise ValueError(f"Invalid {component} digest")

config = yaml.safe_load(tracked("compose.yaml"))
config["name"] = "pulsegate-ecs"
services = config["services"]
if set(services) != {"gateway", "upstream-a", "upstream-b"}:
    raise ValueError("Review changed service list before deployment")
for name, service in services.items():
    del service["build"]
    service.update(image=gateway if name == "gateway" else mock, pull_policy="never",
                   restart="unless-stopped", cap_drop=["ALL"],
                   logging={"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}})
services["gateway"]["ports"] = ["127.0.0.1:8080:8080"]
services["gateway"]["volumes"] = ["./gateway.yaml:/etc/pulsegate/config.yaml:ro"]
out.mkdir()
(out / "compose.yaml").write_text(json.dumps(config, indent=2) + "\n")
(out / "gateway.yaml").write_bytes(tracked("config/pulsegate.docker.yaml"))
(out / "source.sha").write_text(sha + "\n")
for name in ("check", "health"):
    (out / name).write_bytes(pathlib.Path(__file__).with_name(name).read_bytes())
