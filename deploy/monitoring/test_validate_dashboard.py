"""Pure checks for the deployment CI dashboard metric contract."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import yaml

from validate_dashboard import HERE, check_metrics, load_dashboard, metric_references, write_rules


class DashboardValidationTest(unittest.TestCase):
    def setUp(self):
        self.targets = load_dashboard(HERE)
        self.samples = "\n".join(
            f"{metric} 1" for metric in sorted(set().union(
                *(metrics for _, _, metrics in self.targets)) - {"up"})
        )

    def test_all_current_queries_are_checked(self):
        self.assertEqual(len(self.targets), 6)
        self.assertEqual(metric_references(
            'up{job="pulsegate"} or on(__name__,instance) pulsegate_ready'),
            {"up", "pulsegate_ready"})
        self.assertEqual(metric_references(
            "histogram_quantile(0.99, sum by (le) (rate(pulsegate_proxy_duration_seconds_bucket[1m])))"),
            {"pulsegate_proxy_duration_seconds_bucket"})

    def test_actual_sample_names_not_comment_declarations(self):
        self.assertEqual(len(check_metrics(self.targets, self.samples)), 6)
        missing = "pulsegate_upstream_pool_waiters"
        scrape = self.samples.replace(f"{missing} 1", f"# TYPE {missing} gauge")
        with self.assertRaisesRegex(ValueError, missing):
            check_metrics(self.targets, scrape)
        for invalid in (f"{missing}{{invalid", f"{missing}{{bad_label}} 1",
                        f'{missing}{{label="value"}} invalid_value'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, missing):
                check_metrics(self.targets, self.samples.replace(f"{missing} 1", invalid))
        with_labels = self.samples.replace(
            f"{missing} 1", f'{missing}{{upstream="a b",state="c"}} 1.0e+00')
        self.assertEqual(len(check_metrics(self.targets, with_labels)), 6)

    def test_unprefixed_typo_is_not_ignored(self):
        expression = "sum(rate(pulsegate_http_requests_total[1m])) or nonexistent_metric"
        self.assertEqual(metric_references(expression),
                         {"pulsegate_http_requests_total", "nonexistent_metric"})
        with self.assertRaisesRegex(ValueError, "nonexistent_metric"):
            check_metrics([("typo", expression, metric_references(expression))], self.samples)

    def test_dynamic_selectors_and_empty_inputs_fail(self):
        for expression in ("", "42", '{__name__=~"pulsegate_.*"}',
                           'pulsegate_ready{__name__="something"}'):
            with self.subTest(expression=expression):
                with self.assertRaises(ValueError):
                    metric_references(expression)
        with self.assertRaises(ValueError):
            check_metrics(self.targets, "# HELP pulsegate_ready ready")

    def test_all_targets_are_serialized_for_promtool(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            write_rules(self.targets, path)
            rules = json.loads(path.read_text())["groups"][0]["rules"]
        self.assertEqual([(rule["record"], rule["expr"]) for rule in rules],
                         [(name, expr) for name, expr, _ in self.targets])

    def test_wrong_job_or_datasource_is_rejected(self):
        for field in ("job", "additional_job", "datasource", "target_type", "url", "provider"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                for name in ("gateway.json", "datasource.yml", "dashboards.yml", "prometheus.yml"):
                    shutil.copyfile(HERE / name, work / name)
                path = work / "gateway.json"
                dashboard = json.loads(path.read_text())
                panel = dashboard["panels"][0]
                if field == "job":
                    panel["targets"][0]["expr"] = 'up{job="typo"} or pulsegate_ready'
                elif field == "additional_job":
                    panel["targets"][0]["expr"] += ' or up{job="typo"}'
                elif field == "datasource":
                    panel["datasource"]["uid"] = "typo"
                elif field == "target_type":
                    panel["targets"][0]["datasource"] = {"uid": "pulsegate", "type": "loki"}
                elif field == "url":
                    config = work / "datasource.yml"
                    data = yaml.safe_load(config.read_text())
                    data["datasources"][0]["url"] = "http://typo:9090"
                    config.write_text(yaml.safe_dump(data))
                else:
                    config = work / "dashboards.yml"
                    data = yaml.safe_load(config.read_text())
                    data["providers"][0]["options"]["path"] = "/wrong/path"
                    config.write_text(yaml.safe_dump(data))
                path.write_text(json.dumps(dashboard))
                with self.assertRaises(ValueError):
                    load_dashboard(work)


if __name__ == "__main__":
    unittest.main()
