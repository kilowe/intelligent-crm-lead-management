"""All figures shown by GET /metrics, the dashboard and the CSV files come from here."""

from sqlalchemy import text
from sqlalchemy.orm import Session

STAGES = ("new", "demo_scheduled", "proposal", "won", "lost")


def _counts(session: Session, sql: str, keys: tuple[str, ...] = ()) -> dict[str, int]:
    found = {row[0]: row[1] for row in session.execute(text(sql))}
    return {**dict.fromkeys(keys, 0), **found}


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def collect(session: Session) -> dict:
    outcomes = _counts(
        session,
        "SELECT outcome, count(*) FROM submission_log GROUP BY 1 ORDER BY 1",
        ("accepted", "review", "duplicate", "replay", "conflict", "invalid"),
    )
    statuses = _counts(
        session,
        "SELECT status, count(*) FROM leads GROUP BY 1 ORDER BY 1",
        ("accepted", "review", "rejected"),
    )
    categories = _counts(
        session,
        "SELECT category, count(*) FROM leads WHERE status = 'accepted' GROUP BY 1",
        ("HOT", "WARM", "COLD"),
    )
    sources = {
        row.source: {"HOT": row.hot, "WARM": row.warm, "COLD": row.cold}
        for row in session.execute(
            text("""
            SELECT source,
                   count(*) FILTER (WHERE category = 'HOT') AS hot,
                   count(*) FILTER (WHERE category = 'WARM') AS warm,
                   count(*) FILTER (WHERE category = 'COLD') AS cold
            FROM leads WHERE status = 'accepted' GROUP BY 1 ORDER BY 1""")
        )
    }
    sync = _counts(
        session,
        "SELECT state, count(*) FROM sync_jobs WHERE kind = 'lead' GROUP BY 1",
        ("pending", "synced", "retry", "failed", "review", "cancelled"),
    )
    stages = _counts(session, "SELECT stage, count(*) FROM leads WHERE stage IS NOT NULL GROUP BY 1", STAGES)
    timing = session.execute(
        text("""
        SELECT count(*) AS n, avg(s) AS mean,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY s) AS median,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY s) AS p95
        FROM (SELECT extract(epoch FROM j.finished_at - l.received_at) AS s
              FROM sync_jobs j JOIN leads l ON l.id = j.lead_pk
              WHERE j.kind = 'lead' AND j.state = 'synced' AND l.review_codes = '[]'::jsonb) t""")
    ).one()
    to_sync = sum(sync[s] for s in ("pending", "synced", "retry", "failed"))
    closed = stages["won"] + stages["lost"]
    return {
        "submissions": outcomes,
        "leads_by_status": statuses,
        "leads_by_category": categories,
        "leads_by_source": sources,
        "review_reasons": _counts(
            session,
            "SELECT c, count(*) FROM leads, jsonb_array_elements_text(review_codes) c GROUP BY 1 ORDER BY 1",
        ),
        "sync": {
            "jobs_by_state": sync,
            "sync_rate": _ratio(sync["synced"], to_sync),
            "failed_attempts_by_error": _counts(
                session,
                "SELECT error_category, count(*) FROM sync_log"
                " WHERE error_category IS NOT NULL GROUP BY 1 ORDER BY 1",
            ),
            # From receipt to CRM confirmation. Leads that waited for a person are left out.
            "seconds_to_sync": {
                "count": timing.n,
                "mean": None if timing.mean is None else round(float(timing.mean), 3),
                "median": None if timing.median is None else round(float(timing.median), 3),
                "p95": None if timing.p95 is None else round(float(timing.p95), 3),
            },
        },
        "simulated_pipeline": {
            "deals_by_stage": stages,
            # Fictional stage changes, not sales results. won / (won + lost).
            "simulated_win_rate": _ratio(stages["won"], closed),
        },
    }
