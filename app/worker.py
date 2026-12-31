import argparse
import logging
import signal
import threading

from app.config import get_settings
from app.crm import build_client
from app.crm.base import CRMError, ErrorCategory
from app.db import get_engine
from app.services import sync

log = logging.getLogger("worker")

IDLE_SECONDS = 0.5
BLOCKED_SECONDS = 60.0


def run(stop: threading.Event) -> None:
    settings, engine = get_settings(), get_engine()
    crm = None
    while not stop.is_set():
        try:
            if crm is None:
                # Checked before any job is claimed: with a wrong account, token or stage
                # map the queue simply waits.
                candidate = build_client(settings)
                candidate.verify()
                crm = candidate
                log.info("ready account=%s", crm.account)
            claim = sync.claim_next(engine, settings)
            if claim is None:
                stop.wait(IDLE_SECONDS)
                continue
            outcome = sync.run_job(engine, crm, settings, claim)
        except CRMError as exc:
            log.error("crm not usable: %s", exc)
            stop.wait(BLOCKED_SECONDS)
            continue
        except Exception as exc:
            # Typically the database. The lease expires and the job is taken again.
            log.error("unexpected %s", type(exc).__name__)
            stop.wait(5)
            continue

        error = outcome.error
        log.info(
            "job=%s attempt=%s state=%s error=%s status=%s",
            claim.job_id,
            claim.attempt,
            outcome.state,
            error.category if error else "-",
            error.http_status if error else "-",
        )
        if outcome.blocks_worker:
            crm = None  # verify again before touching the next job
            stop.wait(BLOCKED_SECONDS)
        elif error and error.category is ErrorCategory.RATE_LIMIT:
            stop.wait(error.retry_after or 0)  # the limit is shared by all jobs


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--requeue-failed", action="store_true")
    args = parser.parse_args()
    # httpx logs request URLs, which can contain lead keys, so only our own logger is enabled.
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    log.setLevel(logging.INFO)

    if args.requeue_failed:
        print(f"requeued {sync.requeue_failed(get_engine())} job(s)")
        return
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    run(stop)


if __name__ == "__main__":
    main()
