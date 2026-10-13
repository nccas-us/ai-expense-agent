"""Background worker: `python -m app.worker` (poll forever) or `--once` (drain due jobs, then
exit). Runs receipt extraction (ADR-010) and AI expense categorization (ADR-013) jobs, exports
approved claims (ADR-016) and delivers notifications from the outbox (ADR-015). Run as a
separate process from the API; several workers may run concurrently."""

import argparse
import logging
import signal
import threading
from collections.abc import Sequence
from types import FrameType
from typing import Protocol

from app.ai.categorizer import ExpenseCategorizer
from app.ai.extractor import ReceiptExtractor
from app.ai.providers.factory import build_ai_provider
from app.config import Settings
from app.domain.expenses.categories import DEFAULT_CATEGORIZATION
from app.domain.receipts.extraction import DEFAULT_EXTRACTION_VALIDATION
from app.integrations.accounting.factory import build_export_adapter
from app.integrations.notifications.log import LogNotifier
from app.integrations.storage.local import LocalFileStorage
from app.persistence.db import create_db_engine, create_session_factory
from app.services.categorization import CategorizationJobPolicy, ExpenseCategorizationJobRunner
from app.services.claim_exports import ExportJobPolicy, ExportJobRunner
from app.services.extraction import ExtractionJobPolicy, ReceiptExtractionJobRunner
from app.services.notifications import NotificationDispatcher

logger = logging.getLogger("app.worker")


class JobRunner(Protocol):
    def run_next(self) -> object | None: ...


def build_runners(settings: Settings) -> list[JobRunner]:
    engine = create_db_engine(
        settings.database_url.get_secret_value(),
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
    )
    session_factory = create_session_factory(engine)
    provider = build_ai_provider(settings)
    # Both job types share the AI job settings: same provider, same timeouts.
    extraction = ReceiptExtractionJobRunner(
        session_factory=session_factory,
        storage=LocalFileStorage(settings.storage_local_root),
        extractor=ReceiptExtractor(provider),
        policy=ExtractionJobPolicy(
            max_attempts=settings.extraction_max_attempts,
            retry_base_seconds=settings.extraction_retry_base_seconds,
            lease_seconds=settings.extraction_lease_seconds,
            validation=DEFAULT_EXTRACTION_VALIDATION,
        ),
    )
    categorization = ExpenseCategorizationJobRunner(
        session_factory=session_factory,
        categorizer=ExpenseCategorizer(provider),
        policy=CategorizationJobPolicy(
            max_attempts=settings.extraction_max_attempts,
            retry_base_seconds=settings.extraction_retry_base_seconds,
            lease_seconds=settings.extraction_lease_seconds,
            config=DEFAULT_CATEGORIZATION,
        ),
    )
    # The only notifier so far; a real channel (email, chat) replaces it in production.
    notifications = NotificationDispatcher(session_factory, LogNotifier())
    runners: list[JobRunner] = [extraction, categorization]
    if settings.export_adapter != "none":
        runners.append(
            ExportJobRunner(
                session_factory,
                build_export_adapter(settings.export_adapter),
                ExportJobPolicy(
                    max_attempts=settings.export_max_attempts,
                    retry_base_seconds=settings.export_retry_base_seconds,
                    lease_seconds=settings.export_lease_seconds,
                ),
            )
        )
    # Notifications last: earlier runners may enqueue them. Extraction first: it may enqueue
    # a categorization job.
    runners.append(notifications)
    return runners


def drain(runners: Sequence[JobRunner], stop: threading.Event) -> int:
    """Run due jobs of every type until none is due (or a stop is requested)."""
    processed = 0
    while not stop.is_set():
        progressed = False
        for runner in runners:
            if stop.is_set():
                break
            if runner.run_next() is not None:
                processed += 1
                progressed = True
        if not progressed:
            break
    return processed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker", description=__doc__)
    parser.add_argument("--once", action="store_true", help="process due jobs, then exit")
    args = parser.parse_args(argv)

    settings = Settings()
    logging.basicConfig(level=settings.log_level)
    runners = build_runners(settings)
    logger.info(
        "Worker started (provider: %s, export: %s)", settings.ai_provider, settings.export_adapter
    )

    stop = threading.Event()

    def _request_stop(signum: int, frame: FrameType | None) -> None:
        # Finish the current job, then exit; an interrupted job would wait out its lease.
        logger.info("Stop requested; finishing current job")
        stop.set()

    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)

    if args.once:
        logger.info("Processed %d job(s)", drain(runners, stop))
        return 0
    while not stop.is_set():
        try:
            drain(runners, stop)
        except Exception:
            # Database or storage outage: the claimed job (if any) stays RUNNING and is
            # reclaimed after its lease. Keep polling rather than crash-looping.
            logger.exception("Worker iteration failed")
        stop.wait(settings.worker_poll_interval_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
