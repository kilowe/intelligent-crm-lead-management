"""Shared by the demo and the benchmark. Talks to the running API like any other client."""

import os
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from sqlalchemy import text

from app.db import get_engine

SENDERS = 8


def client() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ.get("API_URL", "http://127.0.0.1:8000"),
        headers={"X-API-Key": os.environ["OPERATOR_API_KEY"]},
        timeout=30,
    )


def send_all(api: httpx.Client, records: list[dict]) -> list[dict]:
    """Sends wave after wave, each one concurrently: a resend must follow its original."""

    def send(record: dict) -> dict:
        started = time.perf_counter()
        response = api.post("/leads", json=record["payload"])
        elapsed = time.perf_counter() - started
        return {"record": record, "status": response.status_code, "body": response.json(), "seconds": elapsed}

    answers = []
    with ThreadPoolExecutor(SENDERS) as pool:
        for wave in sorted({r["wave"] for r in records}):
            answers += pool.map(send, [r for r in records if r["wave"] == wave])
    return answers


def matches(answer: dict) -> bool:
    """Compares only what the annotation states."""
    return all(answer["body"].get(key) == value for key, value in answer["record"]["expected"].items())


def wait_for_queue(api: httpx.Client, timeout: float = 300) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with get_engine().connect() as connection:
            waiting = connection.scalar(
                text("SELECT count(*) FROM sync_jobs WHERE state IN ('pending', 'retry')")
            )
        if not waiting:
            return api.get("/metrics").raise_for_status().json()
        time.sleep(0.5)
    raise SystemExit("the queue did not empty in time, see `make logs`")


def mock_crm_objects(tag: str) -> dict[str, int]:
    """Counts what is stored on the CRM side, not what the local links claim."""
    pattern = f"%-{tag}%" if tag else "%"
    with get_engine().connect() as connection:
        rows = connection.execute(
            text(
                "SELECT object_type, count(*) FROM mock_crm_objects WHERE unique_key LIKE :pattern GROUP BY 1"
            ),
            {"pattern": pattern},
        )
        return {row[0]: row[1] for row in rows}
