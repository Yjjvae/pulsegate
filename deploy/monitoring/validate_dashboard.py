"""Validate the demo dashboard's metric contract without starting monitoring.

PromQL syntax is checked separately by promtool using the generated rules.
The intentionally conservative identifier extraction below supports the
dashboard's current selector/aggregation subset, not arbitrary PromQL.
"""
import argparse
import json
from pathlib import Path
import re

import yaml


HERE = Path(__file__).resolve().parent
IDENTIFIER = r"[A-Za-z_:][A-Za-z0-9_:]*"
IDENTIFIERS = re.compile(IDENTIFIER)
QUOTED = re.compile(r'"(?:\\.|[^"\\])*"')
GROUPING = re.compile(
    r"\b(?:by|without|on|ignoring|group_left|group_right)\s*\("
    r"\s*(?:[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*)?\s*\)"
)
RANGE = re.compile(r"\[(?:[0-9]+(?:ms|s|m|h|d|w|y))+\]")
NUMBER = re.compile(r"(?<![A-Za-z0-9_:])(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
FUNCTIONS = {"sum", "rate", "histogram_quantile"}
OPERATORS = {"or", "and", "unless"}
SAMPLE_VALUE = r"(?:[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[-+]?Inf|NaN)"
# Recognize classic text-format metric samples (not comments). This is a
# metric-name contract, not a full Prometheus exposition validator.
LABEL = r'[A-Za-z_][A-Za-z0-9_]*\s*=\s*"(?:[^"\\\r\n]|\\["\\n])*"'
LABELS = r"\{\s*(?:" + LABEL + r"(?:\s*,\s*" + LABEL + r")*\s*,?)?\s*\}"
SAMPLE = re.compile(
    r"^(" + IDENTIFIER + r")(?:" + LABELS + r")?"
    r"[ \t]+" + SAMPLE_VALUE + r"(?:[ \t]+-?[0-9]+)?[ \t]*$"
)
UP_SELECTOR = re.compile(r'(?<![A-Za-z0-9_:])up\s*\{\s*job\s*=\s*"pulsegate"\s*\}')
UP_TOKEN = re.compile(r"(?<![A-Za-z0-9_:])up(?![A-Za-z0-9_:])")


def metric_references(expression):
    """Extract explicit metric names; unsupported selector syntax fails closed."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("dashboard target has no expression")
    text = QUOTED.sub('""', expression)

    def remove_selector(match):
        if not re.search(IDENTIFIER + r"\s*$", text[:match.start()]):
            raise ValueError("dashboard selectors must use an explicit metric name")
        if re.search(r"\b__name__\b", match.group()):
            raise ValueError("dynamic metric-name selectors are not supported")
        return ""

    text = re.sub(r"\{[^{}]*\}", remove_selector, text)
    text = GROUPING.sub("", text)
    text = RANGE.sub("", text)
    if any(char in text for char in '{}[]"\''):
        raise ValueError("unsupported dashboard selector or string syntax")
    text = NUMBER.sub("", text)
    metrics = set()
    for match in IDENTIFIERS.finditer(text):
        name = match.group()
        tail = text[match.end():].lstrip()
        if name in OPERATORS or (name in FUNCTIONS and tail.startswith("(")):
            continue
        metrics.add(name)
    if not metrics:
        raise ValueError("dashboard expression must reference an explicit metric")
    return metrics


def load_dashboard(directory):
    directory = Path(directory)
    dashboard = json.loads((directory / "gateway.json").read_text())
    datasource = yaml.safe_load((directory / "datasource.yml").read_text())
    provisioning = yaml.safe_load((directory / "dashboards.yml").read_text())
    prometheus = yaml.safe_load((directory / "prometheus.yml").read_text())

    sources = [item for item in datasource["datasources"] if item.get("uid") == "pulsegate"]
    if (len(sources) != 1 or sources[0].get("type") != "prometheus"
            or sources[0].get("url") != "http://prometheus:9090"):
        raise ValueError("dashboard datasource uid/type/url does not match provisioning")
    if not any(item.get("type") == "file"
               and item.get("options", {}).get("path") == "/var/lib/grafana/dashboards"
               for item in provisioning["providers"]):
        raise ValueError("dashboard has no file provider for the mounted dashboard")
    jobs = [job for job in prometheus["scrape_configs"] if job.get("job_name") == "pulsegate"]
    if len(jobs) != 1 or not any(
        "gateway:8080" in group.get("targets", []) for group in jobs[0].get("static_configs", [])
    ):
        raise ValueError("expected pulsegate scrape job for the demo gateway")
    panels = dashboard["panels"]
    if dashboard.get("uid") != "pulsegate" or len(panels) != 6:
        raise ValueError("dashboard does not match the demo verification contract")

    targets = []
    panel_ids = set()
    for panel in panels:
        panel_id = panel["id"]
        if type(panel_id) is not int or panel_id <= 0 or panel_id in panel_ids:
            raise ValueError("invalid or duplicate dashboard panel id")
        panel_ids.add(panel_id)
        if (panel.get("datasource", {}).get("uid") != "pulsegate"
                or panel["datasource"].get("type") != "prometheus"):
            raise ValueError(f"panel {panel_id} datasource mismatch")
        if not panel["targets"]:
            raise ValueError(f"panel {panel_id} has no targets")
        refs = set()
        for target in panel["targets"]:
            ref = target["refId"]
            if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_]+", ref) or ref in refs:
                raise ValueError(f"panel {panel_id} has an invalid or duplicate target id")
            refs.add(ref)
            source = target.get("datasource", panel["datasource"])
            if source.get("uid") != "pulsegate" or source.get("type") != "prometheus":
                raise ValueError(f"panel {panel_id}/{ref} datasource mismatch")
            expr = target["expr"]
            metrics = metric_references(expr)
            # up is generated by Prometheus, not exposed by the gateway.
            # Validate the current explicit scrape-job selector, not a fictional
            # gateway sample named up.
            if "up" in metrics and UP_TOKEN.search(QUOTED.sub('""', UP_SELECTOR.sub("", expr))):
                raise ValueError(f"panel {panel_id}/{ref} has an unsupported up selector")
            targets.append((f"pulsegate_ci_panel_{panel_id}_{ref}", expr, metrics))
    return targets


def check_metrics(targets, exposition):
    samples = {
        match.group(1)
        for line in exposition.splitlines()
        if (match := SAMPLE.match(line))
    }
    if not samples:
        raise ValueError("gateway scrape has no metric samples")
    expected = set().union(*(metrics for _, _, metrics in targets)) - {"up"}
    missing = expected - samples
    if missing:
        raise ValueError("dashboard metrics missing from actual gateway scrape: " +
                         ", ".join(sorted(missing)))
    return sorted(expected)


def write_rules(targets, path):
    # JSON is a YAML-compatible serialization. promtool check rules validates
    # every target expression, including histogram and aggregation syntax.
    rules = {
        "groups": [{
            "name": "pulsegate_dashboard_ci",
            "rules": [{"record": name, "expr": expr} for name, expr, _ in targets],
        }],
    }
    Path(path).write_text(json.dumps(rules, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", type=Path, help="write rules for promtool check rules")
    parser.add_argument("--metrics", type=Path, help="actual gateway /metrics scrape")
    args = parser.parse_args()
    if args.rules is None and args.metrics is None:
        parser.error("provide --rules and/or --metrics")

    targets = load_dashboard(HERE)
    if args.rules is not None:
        write_rules(targets, args.rules)
        print(f"generated {len(targets)} dashboard rules for promtool")
    if args.metrics is not None:
        metrics = check_metrics(targets, args.metrics.read_text())
        print("actual gateway metric samples:", ", ".join(metrics))


if __name__ == "__main__":
    main()
