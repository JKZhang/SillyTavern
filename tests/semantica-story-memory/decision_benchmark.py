"""Opt-in real-provider comparison on six non-sensitive fictional Chinese cases."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

import yaml

HERE = Path(__file__).resolve().parent
WORKER = HERE.parents[1] / "plugins/semantica-story-memory/decision.py"
FIXTURES = HERE / "decision_cases_zh.json"


def config(path, expected):
    try:
        file = Path(path).resolve(strict=True)
        with file.open(encoding="utf-8") as stream:
            contents = stream.read(16385)
        if len(contents) > 16384:
            raise ValueError
        settings = yaml.safe_load(contents)["decision_model"]
        if settings["provider"] != expected:
            raise ValueError
        return file
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, yaml.YAMLError):
        raise ValueError(f"Provide a readable YAML config for {expected} with the matching provider.") from None


def advise(path, evidence):
    try:
        result = subprocess.run(
            [sys.executable, str(WORKER)], input=json.dumps(evidence),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            env={**os.environ, "SEMANTICA_STORY_DECISION_CONFIG": str(path)}, timeout=10, check=True,
        )
        output = json.loads(result.stdout)
        if not isinstance(output, dict) or output.get("status") not in {"ok", "abstain", "unavailable"}:
            return {"status": "unavailable"}
        return output
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {"status": "unavailable"}


def benchmark(path, provider, fixtures, invoke=advise):
    rows = []
    for case in fixtures:
        started = time.monotonic()
        answer = invoke(path, case["evidence"])
        status = answer.get("status")
        cls = answer.get("classification")
        conflict = answer.get("conflict")
        if cls not in {"confirmed", "claim", "speculation"}:
            cls = None
        if conflict not in {"yes", "no", "uncertain"}:
            conflict = None
        rows.append({
            "fixture": case["id"], "expected_classification": case["classification"],
            "classification": cls, "expected_conflict": case["conflict"], "conflict": conflict,
            "status": status if status in {"ok", "abstain", "timeout", "unavailable"} else "unavailable",
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        })
    completed = [r for r in rows if r["status"] in {"ok", "abstain"}]
    classified = [r for r in completed if r["classification"] is not None]
    conflict_fixtures = [r for r in rows if r["expected_conflict"] is not None]
    conflict_completed = [r for r in completed if r["expected_conflict"] is not None]
    conflict_decided = [r for r in conflict_completed if r["conflict"] in {"yes", "no"}]
    return {
        "provider": provider, "fixture_count": len(rows), "completed": len(completed),
        "classification_answers": len(classified),
        "classification_misclassifications": sum(r["classification"] != r["expected_classification"] for r in classified),
        "false_confirmations": sum(r["classification"] == "confirmed" and r["expected_classification"] != "confirmed"
                                   for r in classified),
        "classification_abstentions": len(completed) - len(classified),
        "conflict_fixtures": len(conflict_fixtures), "conflict_answers": len(conflict_decided),
        "conflict_errors": sum(r["conflict"] != r["expected_conflict"] for r in conflict_decided),
        "conflict_abstentions": len(conflict_completed) - len(conflict_decided),
        "timeout": sum(r["status"] == "timeout" for r in rows),
        "unavailable": sum(r["status"] == "unavailable" for r in rows),
        "completed_p50_ms": round(statistics.median(r["elapsed_ms"] for r in completed), 1) if completed else None,
        "rows": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jev-config", required=True)
    parser.add_argument("--aix-config", required=True)
    parser.add_argument("--run-live", required=True, action="store_true",
                        help="authorize six real requests per provider (may incur charges)")
    args = parser.parse_args(argv)
    try:
        providers = [(provider, config(path, provider)) for provider, path in
                     (("jev", args.jev_config), ("aixdecision", args.aix_config))]
    except ValueError as exc:
        parser.error(str(exc))

    fixtures = json.loads(FIXTURES.read_text(encoding="utf-8"))
    runs = [benchmark(path, provider, fixtures) for provider, path in providers]
    print(json.dumps({
        "scope": "Six synthetic Chinese fixture cases per provider, not a quality claim.",
        "timing": "Completed end-to-end subprocess wall time, not provider inference time.",
        "timeouts": "timeout is the hard 10s child limit; provider errors and internal timeouts are unavailable.",
        "providers": runs,
    }, ensure_ascii=False, indent=2))
    return int(any(run["completed"] != run["fixture_count"] for run in runs))


if __name__ == "__main__":
    raise SystemExit(main())
