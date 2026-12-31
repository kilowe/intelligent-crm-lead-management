"""Loads the synthetic data set, waits for the sync, plays a few human decisions, reports."""

from collections import Counter

from dashboard.build import build
from scripts import common
from scripts.seed_leads import expected_objects, generate

# Fictional follow-up, applied to the first deals in turn. It only fills the pipeline chart.
STORIES = [
    ["demo_scheduled"],
    ["demo_scheduled", "proposal"],
    ["demo_scheduled", "proposal", "won"],
    ["demo_scheduled", "lost"],
    [],
]


def show(title: str, rows: dict) -> None:
    print(f"\n{title}")
    for name, value in rows.items():
        print(f"  {name:<34} {value}")


def main() -> None:
    records = generate()
    with common.client() as api:
        if api.get(f"/leads/{records[0]['payload']['lead_id']}").status_code == 200:
            raise SystemExit("The demo data is already loaded. `make destroy` and `make demo` start afresh.")

        answers = common.send_all(api, records)
        wrong = [a for a in answers if not common.matches(a)]
        show("Answers from POST /leads", Counter(f"{a['status']} {a['body']['outcome']}" for a in answers))
        print(f"  as annotated: {len(answers) - len(wrong)} of {len(answers)}")
        for a in wrong:
            print("  MISMATCH", a["record"]["payload"]["lead_id"], a["record"]["case"], a["body"])

        metrics = common.wait_for_queue(api)
        show("Lead sync", metrics["sync"]["jobs_by_state"])
        show("Attempts that failed and were handled", metrics["sync"]["failed_attempts_by_error"])
        stored, expected = common.mock_crm_objects(""), expected_objects(records)
        show(
            "Objects in the mock CRM (expected)",
            {k: f"{stored.get(k, 0)} ({v})" for k, v in expected.items()},
        )

        waiting = [a["body"]["lead_id"] for a in answers if a["status"] == 202]
        for i, lead_id in enumerate(waiting[:6]):
            decision = "reject" if i % 3 == 2 else "approve"
            api.post(f"/leads/{lead_id}/review", json={"decision": decision}).raise_for_status()
        common.wait_for_queue(api)
        deals = [
            a["body"]["lead_id"] for a in answers if a["status"] == 201 and a["body"]["category"] != "COLD"
        ]
        for i, lead_id in enumerate(deals[:60]):
            for stage in STORIES[i % len(STORIES)]:
                api.post(f"/leads/{lead_id}/stage", json={"stage": stage}).raise_for_status()
        metrics = common.wait_for_queue(api)
        show("Simulated pipeline", metrics["simulated_pipeline"]["deals_by_stage"])
        build()

    if wrong or stored != expected or metrics["sync"]["jobs_by_state"]["failed"]:
        raise SystemExit("\nThe demo did not end as expected.")
    print("\nEverything ended as annotated. Open reports/dashboard.html")


if __name__ == "__main__":
    main()
