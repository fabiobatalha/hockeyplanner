"""Report database availability and recent email delivery outcomes."""

import logging
from time import perf_counter, time

from sqlalchemy import case, delete, func, select
from sqlalchemy.exc import SQLAlchemyError

from .database import EmailDeliveryEvent
from .email_confirmation import smtp_settings
from .email_tasks import EmailDeliveryError
from .worker_health import iso_timestamp

logger = logging.getLogger(__name__)
DAY_SECONDS = 86_400
EMAIL_HISTORY_SECONDS = 30 * DAY_SECONDS


class SystemHealth:
    """Probe the database and summarize recent email delivery events."""

    def __init__(self, sessions):
        self.sessions = sessions

    def record_email(self, succeeded: bool) -> None:
        """Record delivery outcomes without exposing message content."""
        now = int(time())
        try:
            with self.sessions.begin() as session:
                session.execute(
                    delete(EmailDeliveryEvent).where(
                        EmailDeliveryEvent.occurred_at < now - EMAIL_HISTORY_SECONDS,
                    )
                )
                session.add(EmailDeliveryEvent(occurred_at=now, succeeded=succeeded))
        except SQLAlchemyError as error:
            logger.warning("Could not record email health (%s).", type(error).__name__)

    def read(self) -> dict:
        started = perf_counter()
        try:
            with self.sessions() as session:
                session.execute(select(1)).scalar_one()
                database = {
                    "status": "healthy",
                    "latency_ms": round((perf_counter() - started) * 1000, 1),
                }
        except SQLAlchemyError:
            return {"database": {"status": "offline"}, "email": {"status": "unknown"}}

        try:
            with self.sessions() as session:
                cutoff = int(time()) - DAY_SECONDS
                succeeded, failed, failures = session.execute(
                    select(
                        func.max(
                            case(
                                (
                                    EmailDeliveryEvent.succeeded.is_(True),
                                    EmailDeliveryEvent.occurred_at,
                                )
                            )
                        ),
                        func.max(
                            case(
                                (
                                    EmailDeliveryEvent.succeeded.is_(False),
                                    EmailDeliveryEvent.occurred_at,
                                )
                            )
                        ),
                        func.count(
                            case(
                                (
                                    EmailDeliveryEvent.succeeded.is_(False)
                                    & (EmailDeliveryEvent.occurred_at >= cutoff),
                                    1,
                                )
                            )
                        ),
                    )
                ).one()
        except SQLAlchemyError:
            return {"database": database, "email": {"status": "unknown"}}

        try:
            smtp_settings()
        except EmailDeliveryError, ValueError, OSError:
            status = "offline"
        else:
            if failed is not None and (succeeded is None or failed >= succeeded):
                status = "degraded"
            else:
                status = "healthy" if succeeded is not None else "unknown"
        return {
            "database": database,
            "email": {
                "status": status,
                "last_success": iso_timestamp(succeeded),
                "last_failure": iso_timestamp(failed),
                "failures_24h": failures,
            },
        }
