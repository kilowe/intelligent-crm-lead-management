"""Writes reports/dashboard.html and two CSV files from the figures behind GET /metrics.

Static on purpose: no server, no account, nothing to install. The CSV files hold totals
only, no names or addresses, and load into Power BI as they are.
"""

import csv
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import get_settings
from app.crm import account_key
from app.db import get_engine
from app.services.reporting import collect

TEMPLATE = Path(__file__).with_name("template.html")
CATEGORIES = ("HOT", "WARM", "COLD")


def readable(name: str) -> str:
    return name if name in CATEGORIES else name.replace("_", " ").capitalize()


def tile(label: str, value: object, note: str = "") -> str:
    return (
        f'<div class="tile"><span>{escape(label)}</span><strong>{escape(str(value))}</strong>'
        f"<small>{escape(note)}</small></div>"
    )


def bars(rows: dict[str, dict[str, int]]) -> str:
    """Horizontal bars; several values in one row become a stack. The number is the row total."""
    longest = max((sum(parts.values()) for parts in rows.values()), default=0) or 1
    out = []
    for name, parts in rows.items():
        segments = "".join(
            f'<i class="{key.lower()}" style="flex-grow:{value}"'
            f' title="{escape(readable(name))}, {escape(readable(key))}: {value}"></i>'
            for key, value in parts.items()
            if value
        )
        total = sum(parts.values())
        out.append(
            f'<div class="row"><span class="name">{escape(readable(name))}</span>'
            f'<span class="track"><span class="bar" style="width:{total / longest:.1%}">{segments}</span>'
            f"<b>{total}</b></span></div>"
        )
    return "\n".join(out)


def table(rows: dict[str, dict[str, int]]) -> str:
    columns = list(next(iter(rows.values()), {}))
    head = "".join(f"<th>{escape(readable(c))}</th>" for c in columns)
    body = "".join(
        f"<tr><th>{escape(readable(name))}</th>{''.join(f'<td>{parts[c]}</td>' for c in columns)}</tr>"
        for name, parts in rows.items()
    )
    return f"<details><summary>Show as table</summary><table><tr><td></td>{head}</tr>{body}</table></details>"


def chart(title: str, note: str, rows: dict[str, dict[str, int]], legend: bool = False) -> str:
    keys = "".join(f'<span><i class="{c.lower()}"></i>{c}</span>' for c in CATEGORIES)
    if not rows:
        content = "<p>Nothing recorded.</p>"
    else:
        content = (f'<div class="legend">{keys}</div>' if legend else "") + bars(rows) + table(rows)
    return f"<section><h2>{escape(title)}</h2><p>{escape(note)}</p>{content}</section>"


def single(counts: dict[str, int]) -> dict[str, dict[str, int]]:
    return {name: {"count": value} for name, value in counts.items()}


def percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} s"


def render(metrics: dict, account: str, generated: str) -> str:
    sync, submissions = metrics["sync"], metrics["submissions"]
    timing, jobs = sync["seconds_to_sync"], sync["jobs_by_state"]
    pipeline = metrics["simulated_pipeline"]
    tiles = [
        tile("Submissions received", sum(submissions.values()), "every request, valid or not"),
        tile("Leads accepted", metrics["leads_by_status"]["accepted"], "cleared for the CRM"),
        tile("Duplicates blocked", submissions["duplicate"], f"plus {submissions['replay']} exact resends"),
        tile("Sync rate", percent(sync["sync_rate"]), f"{jobs['synced']} synced, {jobs['failed']} failed"),
        tile("Median time to sync", seconds(timing["median"]), f"mean {seconds(timing['mean'])}"),
        tile("Simulated win rate", percent(pipeline["simulated_win_rate"]), "fictional won / closed deals"),
    ]
    charts = [
        chart(
            "Accepted leads by source",
            "Split by qualification.",
            metrics["leads_by_source"],
            legend=True,
        ),
        chart(
            "Accepted leads by qualification",
            "HOT from 70 points, WARM from 40.",
            {
                name: {c: value if c == name else 0 for c in CATEGORIES}
                for name, value in metrics["leads_by_category"].items()
            },
        ),
        chart("What happened to each submission", "One bar per outcome.", single(submissions)),
        chart(
            "Why leads went to review", "A lead can have several reasons.", single(metrics["review_reasons"])
        ),
        chart("CRM jobs by state", "Review and cancelled jobs never reach the CRM.", single(jobs)),
        chart(
            "Failed attempts by error",
            "Attempts, not leads: most succeed on a later try.",
            single(sync["failed_attempts_by_error"]),
        ),
        chart(
            "Deals by stage (simulated)",
            "Stage changes are scripted by the demo. They are not sales results.",
            single(pipeline["deals_by_stage"]),
        ),
    ]
    page = TEMPLATE.read_text(encoding="utf-8")
    for key, value in {
        "crm": "mock CRM on this machine" if account == "mock" else "HubSpot test account",
        "generated": generated,
        "tiles": "\n".join(tiles),
        "charts": "\n".join(charts),
    }.items():
        page = page.replace("{{" + key + "}}", value)
    return page


def flatten(metrics: dict, path: tuple[str, ...] = ()) -> list[tuple[str, str, object]]:
    rows = []
    for key, value in metrics.items():
        if isinstance(value, dict):
            rows += flatten(value, (*path, key))
        else:
            rows.append((".".join(path), key, "" if value is None else value))
    return rows


def write_csv(path: Path, header: list[str], rows: list) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def build(folder: Path = Path("reports")) -> None:
    with Session(get_engine()) as session:
        metrics = collect(session)
    account = account_key(get_settings())
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    (folder / "dashboard.html").write_text(render(metrics, account, generated), encoding="utf-8")
    write_csv(folder / "metrics.csv", ["section", "item", "value"], flatten(metrics))
    write_csv(
        folder / "leads_by_source.csv",
        ["source", "category", "accepted_leads"],
        [(s, c, n) for s, parts in metrics["leads_by_source"].items() for c, n in parts.items()],
    )
    print("\nwrote dashboard.html, metrics.csv and leads_by_source.csv to reports/")


if __name__ == "__main__":
    build()
