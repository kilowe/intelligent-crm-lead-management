import json
from pathlib import Path

import pytest

from app.schemas import LeadIn
from app.services.scoring import HOT_THRESHOLD, WARM_THRESHOLD, categorise, qualify
from scripts.seed_leads import FIXTURE, dump, generate

CASES = json.loads((FIXTURE.parent / "scoring_cases.json").read_text(encoding="utf-8"))
REQUIRED = {
    "lead_id": "S-0001",
    "submitted_at": "2026-12-01T09:00:00Z",
    "last_name": "Costa",
    "email": "someone@oakmere.example.com",
    "consent_to_processing": True,
}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case"])
def test_hand_scored_cases(case):
    result = qualify(LeadIn(**REQUIRED, **case["lead"]))
    assert (result.score, result.category) == (case["score"], case["category"])


def test_thresholds():
    assert [categorise(s) for s in (0, WARM_THRESHOLD - 1)] == ["COLD", "COLD"]
    assert [categorise(s) for s in (WARM_THRESHOLD, HOT_THRESHOLD - 1)] == ["WARM", "WARM"]
    assert [categorise(s) for s in (HOT_THRESHOLD, 100)] == ["HOT", "HOT"]


def test_reasons_add_up_to_the_score():
    for case in CASES:
        result = qualify(LeadIn(**REQUIRED, **case["lead"]))
        assert sum(int(reason.split()[0]) for reason in result.reasons) == result.score


def test_personal_attributes_do_not_change_the_score():
    base = REQUIRED | CASES[0]["lead"]
    other = base | {"first_name": "Omar", "last_name": "Haddad", "country": "FR", "email": "x@y.example.org"}
    assert qualify(LeadIn(**base)) == qualify(LeadIn(**other))


def test_committed_data_set_is_what_the_generator_produces():
    assert Path(FIXTURE).read_text(encoding="utf-8") == dump(generate())
    assert len({r["payload"]["lead_id"] for r in generate()}) >= 150
