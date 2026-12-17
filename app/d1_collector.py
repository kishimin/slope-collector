"""Daily Python collection backed by Cloudflare D1."""

from __future__ import annotations

import logging
import smtplib
import time

import httpx

from app.collector import AVAILABLE_SOURCE_KEYS
from app.config import load_settings
from app.models.control import ControlStorageError
from app.repositories.d1 import D1CollectionRepository, D1StorageError
from app.services.collection import CollectionMode, collect_all
from app.services.notifications import notify_failures

LOGGER = logging.getLogger(__name__)


def main() -> int:
    """Collect incrementally from the configured sources in order."""
    settings = load_settings()
    logging.basicConfig(level=settings.log_level)
    for logger_name in ("httpcore", "httpx"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    try:
        with httpx.Client(timeout=30) as client:
            repository = D1CollectionRepository(client)
            repository.verify_checkpoints()
            result = collect_all(
                settings=settings,
                source_keys=AVAILABLE_SOURCE_KEYS,
                mode=CollectionMode.DAILY,
                repository=repository,
                controls=repository,
                sleep=time.sleep,
            )
    except (D1StorageError, ControlStorageError) as error:
        LOGGER.error("D1 collection aborted: %s", type(error).__name__)  # noqa: TRY400 - Keep source and transport context out of logs.
        return 1

    try:
        notify_failures(settings, result)
    except OSError, smtplib.SMTPException:
        LOGGER.exception("collection failure notification could not be sent")
    LOGGER.info(
        "D1 collection completed saved=%d skipped=%d failed=%d pages=%d",
        result.saved_records,
        result.skipped_records,
        result.failed_records,
        result.visited_pages,
    )
    return 1 if result.failed_records else 0


if __name__ == "__main__":
    raise SystemExit(main())
