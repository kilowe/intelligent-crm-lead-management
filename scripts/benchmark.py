"""Measures the running stack with fresh copies of the synthetic data set."""

import argparse
import json
import os
import statistics
import time
from pathlib import Path

from scripts import common
from scripts.seed_leads import expected_objects, generate

OUTPUT = Path("reports/benchmark.json")


def percentile(values: list[float], share: float) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * share))]


def one_run(api, tag: str) -> dict:
    records = generate(tag=tag)
    before = api.get("/metrics").raise_for_status().json()["sync"]
    started = time.perf_counter()
    answers = common.send_all(api, records)
    sent = time.perf_counter()
    after = common.wait_for_queue(api)["sync"]
    drained = time.perf_counter()

    labelled = [a for a in answers if "category" in a["record"]["expected"]]
    precision = {}
    for category in ("HOT", "WARM", "COLD"):
        given = [a for a in labelled if a["body"]["category"] == category]
        right = sum(a["record"]["expected"]["category"] == category for a in given)
        precision[category] = f"{right}/{len(given)}"
    duplicates = [a for a in answers if a["record"]["expected"]["outcome"] == "duplicate"]
    replays = [a for a in answers if a["record"]["expected"].get("replayed")]

    def grown(section: str) -> dict:
        return {k: v - before[section].get(k, 0) for k, v in after[section].items()}

    jobs = grown("jobs_by_state")
    eligible = jobs["synced"] + jobs["failed"]
    ms = [a["seconds"] * 1000 for a in answers]
    return {
        "submissions": len(answers),
        "as_annotated": sum(map(common.matches, answers)),
        "category_precision": precision,
        "duplicates_blocked": f"{sum(a['status'] == 409 for a in duplicates)}/{len(duplicates)}",
        "replays_recognised": f"{sum(a['status'] == 200 for a in replays)}/{len(replays)}",
        "crm_objects": common.mock_crm_objects(tag),
        "crm_objects_expected": expected_objects(records),
        "sync_rate": f"{jobs['synced']}/{eligible}",
        "failed_attempts": grown("failed_attempts_by_error"),
        "post_latency_ms": {
            "p50": round(statistics.median(ms)),
            "p95": round(percentile(ms, 0.95)),
            "max": round(max(ms)),
        },
        "seconds_sending": round(sent - started, 1),
        "seconds_until_queue_empty": round(drained - started, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if os.environ["CRM_BACKEND"] != "mock":
        raise SystemExit("The benchmark only runs against the mock CRM.")

    with common.client() as api:
        base = format(int(time.time()), "x")
        runs = [one_run(api, f"{base}{i}") for i in range(args.runs)]
    result = {
        "crm": "mock (local database, no network: says nothing about HubSpot latency)",
        "mock_fault_every": int(os.environ.get("MOCK_FAULT_EVERY", 0)),
        "concurrent_senders": common.SENDERS,
        "runs": runs,
    }
    OUTPUT.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
