"""Run email delivery tasks outside the HTTP request."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore

from flask_babel import gettext

logger = logging.getLogger(__name__)


class EmailDeliveryError(Exception):
    pass


class EmailNotSubmitted(EmailDeliveryError):
    """SMTP failed before the message was submitted."""


class EmailTasks:
    """Manage bounded background delivery and report send outcomes."""

    def __init__(
        self,
        workers: int = 2,
        capacity: int = 16,
        record_delivery: Callable[[bool], None] | None = None,
    ) -> None:
        self.executor = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="hockeyplanner-email"
        )
        self.slots = BoundedSemaphore(capacity)
        self.record_delivery = record_delivery

    def submit(self, task: Callable, *args) -> None:
        if not self.slots.acquire(blocking=False):
            raise EmailDeliveryError(gettext("Email delivery is busy. Try again later."))
        try:
            self.executor.submit(self._run, task, args)
        except RuntimeError as error:
            self.slots.release()
            raise EmailDeliveryError(
                gettext("Email delivery is unavailable. Try again later.")
            ) from error

    def _run(self, task: Callable, args: tuple) -> None:
        try:
            delivered = task(*args)
        except Exception as error:
            if self.record_delivery:
                self.record_delivery(False)
            cause = error.__cause__ or error
            logger.error("Email task %s failed (%s).", task.__qualname__, type(cause).__name__)
        else:
            if self.record_delivery and delivered is True:
                self.record_delivery(True)
        finally:
            self.slots.release()
