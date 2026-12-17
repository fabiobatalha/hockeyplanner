"""Record delivery failures and coordinate eligible retries."""

import logging
from time import time
from uuid import uuid4

from flask_babel import gettext
from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError

from .database import FailedEmail
from .email_tasks import EmailDeliveryError, EmailNotSubmitted
from .worker_health import iso_timestamp

logger = logging.getLogger(__name__)


class FailedEmails:
    """Track failures without storing email bodies or plaintext credentials."""

    def __init__(self, sessions):
        self.sessions = sessions

    def record(self, kind, address, reference, language, expires, error):
        """Record a failure and distinguish confirmed rejection from uncertain delivery."""
        try:
            with self.sessions.begin() as session:
                session.execute(
                    delete(FailedEmail).where(
                        FailedEmail.kind == kind,
                        FailedEmail.reference == reference,
                        FailedEmail.state != "retrying",
                    )
                )
                session.add(
                    FailedEmail(
                        id=str(uuid4()),
                        kind=kind,
                        address=address,
                        reference=reference,
                        language=language,
                        occurred_at=int(time()),
                        expires=expires,
                        error=type(error.__cause__ or error).__name__,
                        state="failed" if isinstance(error, EmailNotSubmitted) else "uncertain",
                    )
                )
        except SQLAlchemyError as error:
            logger.warning("Could not record failed email (%s).", type(error).__name__)

    def resolve(self, kind, reference):
        try:
            with self.sessions.begin() as session:
                session.execute(
                    delete(FailedEmail).where(
                        FailedEmail.kind == kind,
                        FailedEmail.reference == reference,
                        FailedEmail.state != "retrying",
                    )
                )
        except SQLAlchemyError as error:
            logger.warning("Could not clear failed email (%s).", type(error).__name__)

    def list(self, *, include_security=False):
        """Return recent failures, pruning old entries and marking interrupted retries uncertain."""
        now = int(time())
        with self.sessions.begin() as session:
            session.execute(delete(FailedEmail).where(FailedEmail.occurred_at < now - 30 * 86400))
            session.execute(
                update(FailedEmail)
                .where(
                    FailedEmail.state == "retrying",
                    FailedEmail.retry_started <= now - 600,
                )
                .values(state="uncertain", retry_started=None)
            )
            query = select(FailedEmail)
            if not include_security:
                query = query.where(FailedEmail.kind != "security_report")
            rows = session.scalars(query.order_by(FailedEmail.occurred_at.desc()).limit(100))
            return [
                {
                    "id": row.id,
                    "kind": row.kind,
                    "address": row.address,
                    "error": row.error,
                    "occurred_at": iso_timestamp(row.occurred_at),
                    "state": "expired"
                    if row.expires is not None and row.expires <= now
                    else row.state,
                }
                for row in rows
            ]

    def retry(self, email_id, tasks, handlers):
        """Atomically claim an eligible failure before scheduling a new delivery attempt."""
        now = int(time())
        with self.sessions.begin() as session:
            result = session.execute(
                update(FailedEmail)
                .where(
                    FailedEmail.id == email_id,
                    FailedEmail.kind.in_(handlers.keys()),
                    FailedEmail.state == "failed",
                    (FailedEmail.expires.is_(None) | (FailedEmail.expires > now)),
                )
                .values(state="retrying", retry_started=now)
            )
            if not result.rowcount:
                raise EmailDeliveryError(gettext("This email can no longer be retried."))
            row = session.get(FailedEmail, email_id)
            handler = handlers[row.kind]
            args = (row.id, row.reference, row.address, row.language)
        try:
            tasks.submit(self._attempt, handler, args)
        except EmailDeliveryError:
            with self.sessions.begin() as session:
                session.execute(
                    update(FailedEmail)
                    .where(FailedEmail.id == email_id)
                    .values(state="failed", retry_started=None)
                )
            raise

    def _attempt(self, handler, args):
        try:
            delivered = handler(*args)
        except Exception as error:
            with self.sessions.begin() as session:
                session.execute(
                    update(FailedEmail)
                    .where(FailedEmail.id == args[0])
                    .values(
                        state="failed" if isinstance(error, EmailNotSubmitted) else "uncertain",
                        occurred_at=int(time()),
                        error=type(error.__cause__ or error).__name__,
                        retry_started=None,
                    )
                )
            raise
        with self.sessions.begin() as session:
            if delivered:
                session.execute(delete(FailedEmail).where(FailedEmail.id == args[0]))
            else:
                session.execute(
                    update(FailedEmail)
                    .where(FailedEmail.id == args[0])
                    .values(
                        state="expired",
                        retry_started=None,
                    )
                )
        return delivered
