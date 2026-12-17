"""Send subscription expiration reminders and report worker health."""

import logging
from datetime import date, timedelta
from time import monotonic, sleep, time
from urllib.parse import urljoin

from babel.dates import format_date
from sqlalchemy import and_, delete, select
from sqlalchemy.exc import SQLAlchemyError

from .database import (
    MembershipExpiration,
    SubscriptionReminder,
    UserAccess,
    UserEmail,
    UserLocale,
    UserMembership,
    configured_database,
    conflict_insert,
    open_database,
    subscription_today,
)
from .email_confirmation import send_email, smtp_settings
from .email_layout import illustrated_email
from .email_tasks import EmailDeliveryError, EmailNotSubmitted
from .failed_email import FailedEmails
from .i18n import LANGUAGES, email_text
from .notifications import deliver, finish, reminder
from .public_urls import public_base_url
from .system_health import SystemHealth
from .worker_health import HEARTBEAT_SECONDS, SUBSCRIPTION_WORKER, WorkerHealth

logger = logging.getLogger(__name__)
REMINDER_DAYS = 30
POLL_SECONDS = 3600


def send_due_reminders(
    sessions, send=send_email, heartbeat=None, record_delivery=None, failures=None, retry=None
) -> bool:
    """Claim and send due reminders, retaining claims for uncertain SMTP outcomes."""
    today = subscription_today()
    account_link = urljoin(public_base_url(), "account")
    with sessions() as session:
        query = (
            select(
                MembershipExpiration.user_id,
                MembershipExpiration.expires_on,
                UserEmail.address,
                UserLocale.language,
            )
            .join(UserMembership, UserMembership.user_id == MembershipExpiration.user_id)
            .join(UserAccess, UserAccess.user_id == MembershipExpiration.user_id)
            .join(UserEmail, UserEmail.user_id == MembershipExpiration.user_id)
            .outerjoin(UserLocale, UserLocale.user_id == MembershipExpiration.user_id)
            .outerjoin(
                SubscriptionReminder,
                and_(
                    SubscriptionReminder.user_id == MembershipExpiration.user_id,
                    SubscriptionReminder.expires_on == MembershipExpiration.expires_on,
                ),
            )
            .where(
                UserMembership.tier == "full",
                UserAccess.enabled.is_(True),
                MembershipExpiration.expires_on.between(
                    today, today + timedelta(days=REMINDER_DAYS)
                ),
                SubscriptionReminder.user_id.is_(None),
            )
        )
        if retry is not None:
            user_id, expiration, address = retry
            query = query.where(
                MembershipExpiration.user_id == user_id,
                MembershipExpiration.expires_on == expiration,
                UserEmail.address == address,
            )
        due = session.execute(query).all()
    if retry is not None and not due:
        return False
    ok = True
    for user_id, expires_on, address, language in due:
        if heartbeat:
            heartbeat()
        language = language if language in LANGUAGES else "en"
        reference = f"{user_id}:{expires_on.isoformat()}"
        subject = email_text(language, "Your Hockey Planner Full Access subscription expires soon")
        expiration_line = email_text(
            language,
            "Your Full Access subscription is active through %(date)s (UTC).",
            date=format_date(expires_on, format="long", locale=language.replace("-", "_")),
        )
        plan_line = email_text(
            language,
            "After that date, Free plan limits apply. "
            "Your saved drills and practice plans will remain in your account.",
        )
        link_line = email_text(language, "View your account: %(link)s", link=account_link)
        body = "\n\n".join((expiration_line, plan_line, link_line)) + "\n"
        alt = email_text(language, "A hockey coach surprised by an alarm clock on the ice")
        account_label = email_text(language, "View your account")
        illustration = illustrated_email(
            language,
            subject,
            (expiration_line, plan_line),
            account_link,
            account_label,
            artwork="subscription-reminder",
            alt=alt,
        )
        with sessions.begin() as session:
            claim = session.execute(
                conflict_insert(session, SubscriptionReminder)
                .values(
                    user_id=user_id,
                    expires_on=expires_on,
                )
                .on_conflict_do_nothing()
            )
            if not claim.rowcount:
                if retry is not None:
                    return False
                continue
            nid = reminder(session, user_id, reference)
        # Claim before SMTP so a restart or an ambiguous SMTP response cannot cause a duplicate.
        try:
            send(address, subject, body, **illustration)
            logger.info("Subscription reminder accepted by SMTP.")
        except EmailDeliveryError as error:
            finish(sessions, nid, "failed" if isinstance(error, EmailNotSubmitted) else "unknown")
            ok = False
            if isinstance(error, EmailNotSubmitted):
                with sessions.begin() as session:
                    session.execute(
                        delete(SubscriptionReminder).where(
                            SubscriptionReminder.user_id == user_id,
                            SubscriptionReminder.expires_on == expires_on,
                        )
                    )
            logger.error(
                "Subscription reminder delivery failed (%s).",
                type(error.__cause__ or error).__name__,
            )
            if record_delivery:
                record_delivery(False)
            if retry is not None:
                raise
            if failures:
                failures.record("subscription", address, reference, language, None, error)
        else:
            finish(sessions, nid, "sent")
            if record_delivery:
                record_delivery(True)
            if failures:
                failures.resolve("subscription", reference)
    return ok


def retry_subscription(sessions, _email_id, reference, address, _language):
    """Retry a reminder only if the same subscription and address remain eligible."""
    user_id, expiration = reference.split(":", 1)
    return send_due_reminders(
        sessions, retry=(int(user_id), date.fromisoformat(expiration), address)
    )


def main() -> None:
    """Poll for due reminders and publish worker health information."""
    logging.basicConfig(level=logging.INFO)
    database = configured_database()
    if database is None:
        raise SystemExit("The subscription worker requires a configured PostgreSQL database.")
    sessions = open_database(database)
    health = WorkerHealth(sessions)
    system_health = SystemHealth(sessions)
    failures = FailedEmails(sessions)
    next_check = monotonic()
    logger.info("Subscription reminder worker started.")
    while True:
        try:
            health.heartbeat(SUBSCRIPTION_WORKER)
            deliver(
                sessions,
                send_email,
                lambda: health.heartbeat(SUBSCRIPTION_WORKER),
                system_health.record_email,
            )
            if monotonic() >= next_check:
                try:
                    smtp_settings()
                    ok = send_due_reminders(
                        sessions,
                        heartbeat=lambda: health.heartbeat(SUBSCRIPTION_WORKER),
                        record_delivery=system_health.record_email,
                        failures=failures,
                    )
                except (EmailDeliveryError, OSError, SQLAlchemyError) as error:
                    ok = False
                    logger.error("Subscription reminder scan failed (%s).", type(error).__name__)
                health.heartbeat(
                    SUBSCRIPTION_WORKER, check_ok=ok, next_check=int(time()) + POLL_SECONDS
                )
                next_check = monotonic() + POLL_SECONDS
        except SQLAlchemyError as error:
            logger.error("Subscription worker heartbeat failed (%s).", type(error).__name__)
        sleep(HEARTBEAT_SECONDS)


if __name__ == "__main__":
    main()
