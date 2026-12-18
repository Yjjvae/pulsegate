"""Smoke test the read-only dashboard against a running demo."""
import json
import time
from urllib.parse import urlencode
from urllib.request import urlopen


def get(path):
    with urlopen("http://127.0.0.1:3300/api/" + path, timeout=5) as response:
        return json.load(response)


def check():
    page = get("dashboards/uid/pulsegate")
    if page["meta"]["canEdit"]:
        raise RuntimeError("expected read-only access")
    panels = page["dashboard"]["panels"]
    if len(panels) != 6:
        raise RuntimeError("incomplete dashboard")
    for panel in panels:
        query = urlencode({"query": panel["targets"][0]["expr"]})
        result = get("datasources/proxy/uid/pulsegate/api/v1/query?" + query)["data"]["result"]
        if not result:
            raise RuntimeError("waiting for samples: " + panel["title"])
        if panel["id"] == 1:
            values = {row["metric"]["__name__"]: row["value"][1] for row in result}
            if values.get("up") != "1" or values.get("pulsegate_ready") != "1":
                raise RuntimeError(str(values))
        print(panel["title"], [row["value"][1] for row in result])


if __name__ == "__main__":
    deadline = time.monotonic() + 90
    while True:
        try:
            with urlopen("http://127.0.0.1:8080/api/hello", timeout=5) as response:
                if response.status != 200 or response.read() != b"hello from mock upstream\n":
                    raise ValueError("unexpected gateway response")
            check()
            break
        except (OSError, RuntimeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
