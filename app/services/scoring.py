"""Transparent lead scoring: fixed points per answer, no model, no inferred attributes.

The rules are assumptions made for this demo, not weights learned from sales data.
Name, country value and email are never scored; for country only "was it filled in" counts.
"""

from dataclasses import dataclass

from app.schemas import LeadIn

HOT_THRESHOLD = 70
WARM_THRESHOLD = 40

DEMO_POINTS = 30
PRODUCT_POINTS = {"analytics": 20, "automation": 20, "integrations": 10, "other": 0}
TEAM_POINTS = ((200, 25), (50, 20), (10, 10), (1, 3))
SOURCE_POINTS = {"referral": 10, "website": 8, "webinar": 5, "event": 5, "newsletter": 2}
COMPLETENESS_FIELDS = ("first_name", "company_name", "country", "team_size", "message")
COMPLETENESS_POINTS = 2
INTENT_POINTS = 5
INTENT_WORDS = {"pricing", "quote", "trial", "budget", "deadline", "migrate", "migration", "rollout"}


@dataclass(frozen=True)
class Qualification:
    score: int
    category: str
    reasons: list[str]


def categorise(score: int) -> str:
    if score >= HOT_THRESHOLD:
        return "HOT"
    return "WARM" if score >= WARM_THRESHOLD else "COLD"


def words(text: str | None) -> set[str]:
    return {w.strip(".,;:!?()\"'").lower() for w in (text or "").split()}


def qualify(lead: LeadIn) -> Qualification:
    parts: list[tuple[int, str]] = []
    if lead.requested_demo:
        parts.append((DEMO_POINTS, "asked for a demo"))
    parts.append((PRODUCT_POINTS[lead.product_interest], f"interest in {lead.product_interest}"))
    if lead.team_size is not None:
        points = next(p for minimum, p in TEAM_POINTS if lead.team_size >= minimum)
        parts.append((points, f"team of {lead.team_size}"))
    parts.append((SOURCE_POINTS[lead.source], f"came from {lead.source}"))
    filled = sum(getattr(lead, name) is not None for name in COMPLETENESS_FIELDS)
    parts.append(
        (filled * COMPLETENESS_POINTS, f"{filled} of {len(COMPLETENESS_FIELDS)} optional details given")
    )
    if words(lead.message) & INTENT_WORDS:
        parts.append((INTENT_POINTS, "message mentions a purchase topic"))

    score = sum(points for points, _ in parts)
    return Qualification(score, categorise(score), [f"+{points} {text}" for points, text in parts if points])
