"""Chinese labeled contract cases; no provider models or real credentials."""
import importlib.util
import json
from pathlib import Path
import tempfile
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import TestCase, main
from unittest.mock import patch

import requests

from decision_benchmark import benchmark, main as benchmark_main
from semantica.context import decision_model_client
from semantica.context.decision_model_client import DecisionModelError

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("story_decision", ROOT / "plugins/semantica-story-memory/decision.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
FIXTURES = json.loads(Path(__file__).with_name("decision_cases_zh.json").read_text(encoding="utf-8"))
CASES = [(case["evidence"], case["classification"], case["conflict"]) for case in FIXTURES]


def ranked(options, target, aix, name, confident=True):
    probability = (0.94 if confident else 0.55)
    probabilities = {choice: probability if choice == target else (1 - probability) / (len(options) - 1)
                     for choice in options}
    result = {"type": "choice", "choice": target, "confidence": probability}
    if aix:
        result.update(name=name, probabilities=[{"value": k, "probability": v} for k, v in probabilities.items()])
    else:
        result["probabilities"] = probabilities
    return result


def answers(wire, aix):
    state = wire["input"][0]["content"][0]["data"] if aix else wire["state"]
    data, classification, conflict = next(row for row in CASES if row[0] == state)
    labels = {"classification": (MODULE.LABELS, classification)}
    if conflict:
        labels["conflict"] = MODULE.CONFLICT, conflict
    options = {name: ranked(*args, aix, name) for name, args in labels.items()}
    return {"model": wire["model"], "answers": list(options.values()) if aix else options}


class DecisionAdvisory(TestCase):
    def check_cases(self, config, provider, model):
        for payload, classification, conflict in CASES:
            with self.subTest(provider=provider, quote=payload["quote"]):
                expected = {"status": "abstain" if classification == "uncertain" else "ok", "provider": provider, "model": model}
                if classification != "uncertain":
                    expected["classification"] = classification
                if conflict:
                    expected["conflict"] = conflict
                self.assertEqual(MODULE.advisory(payload, config), expected)

    def test_model_disabled_and_evidence_minimization(self):
        self.assertEqual(MODULE.advisory(CASES[0][0], None), {"status": "off"})
        for field in ("scope", "chat_history", "endpoint", "api_key"):
            self.assertIn("error", MODULE.advisory({**CASES[0][0], field: "not allowed"}, None))
        self.assertIn("error", MODULE.advisory({**CASES[0][0], "quote": "x" * 601}, None))

    def test_jev_native_contract_mock_transport(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "semantica.yaml"
            calls = []

            def mock(method, url, **kwargs):
                self.assertEqual((method, url), ("POST", "https://api.typesafe.ai/v1/systemone"))
                self.assertEqual(kwargs["headers"], {"Authorization": "Bearer fake-test-key"})
                self.assertEqual(kwargs["max_redirects"], 0)
                calls.append(kwargs["json"])
                response = requests.Response()
                response.status_code = 200
                response._content = json.dumps(answers(kwargs["json"], False)).encode()
                return response

            with patch.dict("os.environ", STORY_TEST_JEV_KEY="fake-test-key"), patch.object(
                decision_model_client, "request_with_ssrf_guard", side_effect=mock
            ):
                for setting, model in (("", "jev-1.14.0"), ("    model: jev-1.16.0\n", "jev-1.16.0")):
                    config.write_text("decision_model:\n  provider: jev\n  timeout_seconds: 2\n"
                                      "  jev:\n    api_key_env: STORY_TEST_JEV_KEY\n" + setting)
                    calls.clear()
                    self.check_cases(str(config), "jev", model)
                    report = benchmark(str(config), "jev", FIXTURES,
                                       invoke=lambda path, evidence: MODULE.advisory(evidence, path), requested_model=model)
                    self.assertEqual([wire["model"] for wire in calls], [model] * (2 * len(CASES)))
                    self.assertEqual(report["observed_models"], [model])
                    self.assert_contract_metrics(report)

    def test_aix_native_contract_real_loopback(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, self.headers.get("Authorization"), body))
                raw = json.dumps(answers(body, True)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                config = Path(directory) / "semantica.yaml"
                config.write_text("decision_model:\n  provider: aixdecision\n  timeout_seconds: 2\n  aixdecision:\n"
                                  f"    endpoint: http://127.0.0.1:{server.server_port}/v1/decisions\n")
                self.check_cases(str(config), "aixdecision", "aiXdecision-261115")
                report = benchmark(str(config), "aixdecision", FIXTURES, invoke=lambda path, evidence: MODULE.advisory(evidence, path))
                self.assert_contract_metrics(report)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(len(calls), 2 * len(CASES))
        self.assertTrue(all(path == "/v1/decisions" and auth is None for path, auth, _ in calls))

    def assert_contract_metrics(self, report):
        self.assertEqual(report["fixture_count"], 6)
        self.assertEqual(report["classification_answers"], 5)
        self.assertEqual(report["classification_misclassifications"], 0)
        self.assertEqual(report["false_confirmations"], 0)
        self.assertEqual(report["classification_abstentions"], 1)
        self.assertEqual(report["conflict_answers"], 2)
        self.assertEqual(report["conflict_errors"], 0)
        self.assertEqual(report["timeout"], 0)
        self.assertEqual(report["unavailable"], 0)
        self.assertIsNotNone(report["completed_p50_ms"])

    def test_benchmark_can_run_jev_alone_and_reports_exact_version(self):
        from io import StringIO

        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "jev.yaml"
            config.write_text("decision_model:\n  provider: jev\n  jev:\n    model: jev-1.16.0\n")
            output = StringIO()
            with patch("sys.stdout", output), patch("decision_benchmark.subprocess.run") as run:
                run.return_value.stdout = json.dumps({"status": "abstain", "model": "jev-1.16.0"})
                self.assertEqual(benchmark_main(["--jev-config", str(config), "--run-live"]), 0)
                self.assertEqual(run.call_count, len(CASES))
            provider, = json.loads(output.getvalue())["providers"]
            self.assertEqual(provider["requested_model"], "jev-1.16.0")
            self.assertEqual(provider["observed_models"], ["jev-1.16.0"])
            self.assertEqual(provider["classification_abstentions"], len(CASES))

    def test_benchmark_counts_wrong_version_as_unavailable(self):
        report = benchmark("not-used", "jev", FIXTURES, requested_model="jev-1.16.0",
                           invoke=lambda *_: {"status": "ok", "model": "jev-1.14.0", "classification": "confirmed"})
        self.assertEqual(report["completed"], 0)
        self.assertEqual(report["observed_models"], [])
        self.assertEqual(report["unavailable"], len(CASES))

    def test_failure_and_weak_judgment(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "semantica.yaml"
            config.write_text("decision_model:\n  provider: aixdecision\n")
            with patch.object(decision_model_client.DecisionModelClient, "judge", side_effect=DecisionModelError("secret")):
                self.assertEqual(MODULE.advisory(CASES[0][0], str(config)), {"status": "unavailable"})

            weak = decision_model_client.DecisionAnswer("choice", choice="confirmed", confidence=0.55,
                                                        probabilities={"confirmed": 0.55})
            with patch.object(decision_model_client.DecisionModelClient, "judge", return_value=
                              decision_model_client.DecisionJudgment("aixdecision", "fixture", {"classification": weak})):
                self.assertEqual(MODULE.advisory(CASES[0][0], str(config)), {"status": "abstain", "provider": "aixdecision", "model": "fixture"})


if __name__ == "__main__":
    main()
