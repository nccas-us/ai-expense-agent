"""Receipt extraction worker: `python -m app.worker` (poll forever) or `--once` (drain due jobs,
then exit). Run as a separate process from the API; several workers may run concurrently."""

import argparse
import logging
import signal
import threading
from types import FrameType

from app.ai.extractor import ReceiptExtractor
from app.ai.providers.factory import build_receipt_extraction_provider
from app.config import Settings
from app.domain.receipts.extraction import DEFAULT_EXTRACTION_VALIDATION
from app.integrations.storage.local import LocalFileStorage
from app.persistence.db import create_db_engine, create_session_factory
from app.services.extraction import ExtractionJobPolicy, ReceiptExtractionJobRunner

logger = logging.getLogger("app.worker")


def build_runner(settings: Settings) -> ReceiptExtractionJobRunner:
    engine = create_db_engine(
        settings.database_url.get_secret_value(),
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
    )
    return ReceiptExtractionJobRunner(
        session_factory=create_session_factory(engine),
        storage=LocalFileStorage(settings.storage_local_root),
        extractor=ReceiptExtractor(build_receipt_extraction_provider(settings)),
        policy=ExtractionJobPolicy(
            max_attempts=settings.extraction_max_attempts,
            retry_base_seconds=settings.extraction_retry_base_seconds,
            lease_seconds=settings.extraction_lease_seconds,
            validation=DEFAULT_EXTRACTION_VALIDATION,
        ),
    )


def drain(runner: ReceiptExtractionJobRunner, stop: threading.Event) -> int:
    processed = 0
    while not stop.is_set() and runner.run_next() is not None:
        processed += 1
    return processed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker", description=__doc__)
    parser.add_argument("--once", action="store_true", help="process due jobs, then exit")
    args = parser.parse_args(argv)

    settings = Settings()
    logging.basicConfig(level=settings.log_level)
    runner = build_runner(settings)
    logger.info("Extraction worker started (provider: %s)", settings.ai_provider)

    stop = threading.Event()

    def _request_stop(signum: int, frame: FrameType | None) -> None:
        # Finish the current job, then exit; an interrupted job would wait out its lease.
        logger.info("Stop requested; finishing current job")
        stop.set()

    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)

    if args.once:
        logger.info("Processed %d job(s)", drain(runner, stop))
        return 0
    while not stop.is_set():
        try:
            drain(runner, stop)
        except Exception:
            # Database or storage outage: the claimed job (if any) stays RUNNING and is
            # reclaimed after its lease. Keep polling rather than crash-looping.
            logger.exception("Worker iteration failed")
        stop.wait(settings.worker_poll_interval_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
