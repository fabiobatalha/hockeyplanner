import logging
from datetime import timedelta
from html import escape
from time import monotonic, sleep
from urllib.parse import urljoin

from babel.dates import format_date
from sqlalchemy import and_, delete, select
from sqlalchemy.exc import SQLAlchemyError

from . import PROJECT_DIR
from .database import (
    MembershipExpiration, SubscriptionReminder, UserAccess, UserEmail, UserLocale, UserMembership,
    configured_database, conflict_insert, open_database, subscription_today,
)
from .email_confirmation import send_email, smtp_settings
from .email_tasks import EmailDeliveryError, EmailNotSubmitted
from .i18n import LANGUAGES, email_text
from .public_urls import public_base_url
from .worker_health import HEARTBEAT_SECONDS, SUBSCRIPTION_WORKER, WorkerHealth


logger = logging.getLogger(__name__)
REMINDER_DAYS = 30
POLL_SECONDS = 3600
ILLUSTRATION = PROJECT_DIR / "web" / "subscription-reminder.jpg"
ILLUSTRATION_CID = "subscription-reminder@hockeyplanner"


def send_due_reminders(sessions, send=send_email, heartbeat=None) -> bool:
    today = subscription_today()
    account_link = urljoin(public_base_url(), "account")
    with sessions() as session:
        due = session.execute(
            select(MembershipExpiration.user_id, MembershipExpiration.expires_on, UserEmail.address, UserLocale.language)
            .join(UserMembership, UserMembership.user_id == MembershipExpiration.user_id)
            .join(UserAccess, UserAccess.user_id == MembershipExpiration.user_id)
            .join(UserEmail, UserEmail.user_id == MembershipExpiration.user_id)
            .outerjoin(UserLocale, UserLocale.user_id == MembershipExpiration.user_id)
            .outerjoin(SubscriptionReminder, and_(
                SubscriptionReminder.user_id == MembershipExpiration.user_id,
                SubscriptionReminder.expires_on == MembershipExpiration.expires_on,
            ))
            .where(UserMembership.tier == "full", UserAccess.enabled.is_(True),
                   MembershipExpiration.expires_on.between(today, today + timedelta(days=REMINDER_DAYS)),
                   SubscriptionReminder.user_id.is_(None))
        ).all()
    if not due:
        return True
    image = ILLUSTRATION.read_bytes()
    ok = True
    for user_id, expires_on, address, language in due:
        if heartbeat:
            heartbeat()
        language = language if language in LANGUAGES else "en"
        subject = email_text(language, "Your Hockey Planner Full Access subscription expires soon")
        expiration_line = email_text(
            language, "Your Full Access subscription is active through %(date)s (UTC).",
            date=format_date(expires_on, format="long", locale=language.replace("-", "_")),
        )
        plan_line = email_text(
            language, "After that date, Free plan limits apply. Your saved drills and practice plans will remain in your account.",
        )
        link_line = email_text(language, "View your account: %(link)s", link=account_link)
        body = "\n\n".join((expiration_line, plan_line, link_line)) + "\n"
        alt = email_text(language, "A hockey coach surprised by an alarm clock on the ice")
        account_label = email_text(language, "View your account")
        html = f"""
        <html lang="{language}"><body style="margin:0;padding:24px 12px;background:#edf2f8;color:#152741;font-family:Arial,sans-serif">
        <div style="max-width:600px;margin:0 auto;background:#fff;border:1px solid #dce5f0;border-radius:12px;overflow:hidden">
          <img src="cid:{ILLUSTRATION_CID}" width="600" alt="{escape(alt)}" style="display:block;width:100%;height:auto;border:0">
          <div style="padding:24px;line-height:1.55">
            <h1 style="margin:0 0 16px;font-size:22px">{escape(subject)}</h1>
            <p>{escape(expiration_line)}</p><p>{escape(plan_line)}</p>
            <p style="margin:22px 0 0"><a href="{escape(account_link)}" style="display:inline-block;padding:10px 16px;background:#174fc9;color:#fff;border-radius:6px;text-decoration:none;font-weight:bold">{escape(account_label)}</a></p>
          </div>
        </div></body></html>
        """
        with sessions.begin() as session:
            claim = session.execute(conflict_insert(session, SubscriptionReminder).values(
                user_id=user_id, expires_on=expires_on,
            ).on_conflict_do_nothing())
            if not claim.rowcount:
                continue
        # Claim before SMTP so a restart or an ambiguous SMTP response cannot cause a duplicate.
        try:
            send(address, subject, body, html=html, inline_jpeg=(ILLUSTRATION_CID, image))
            logger.info("Subscription reminder accepted by SMTP.")
        except EmailDeliveryError as error:
            ok = False
            if isinstance(error, EmailNotSubmitted):
                with sessions.begin() as session:
                    session.execute(delete(SubscriptionReminder).where(
                        SubscriptionReminder.user_id == user_id, SubscriptionReminder.expires_on == expires_on,
                    ))
            logger.error("Subscription reminder delivery failed (%s).", type(error.__cause__ or error).__name__)
    return ok


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    database = configured_database()
    if database is None:
        raise SystemExit("The subscription worker requires a configured PostgreSQL database.")
    sessions = open_database(database)
    health = WorkerHealth(sessions)
    next_check = monotonic()
    logger.info("Subscription reminder worker started.")
    while True:
        try:
            health.heartbeat(SUBSCRIPTION_WORKER)
            if monotonic() >= next_check:
                try:
                    smtp_settings()
                    ok = send_due_reminders(sessions, heartbeat=lambda: health.heartbeat(SUBSCRIPTION_WORKER))
                except (EmailDeliveryError, OSError, SQLAlchemyError) as error:
                    ok = False
                    logger.error("Subscription reminder scan failed (%s).", type(error).__name__)
                health.heartbeat(SUBSCRIPTION_WORKER, check_ok=ok)
                next_check = monotonic() + POLL_SECONDS
        except SQLAlchemyError as error:
            logger.error("Subscription worker heartbeat failed (%s).", type(error).__name__)
        sleep(HEARTBEAT_SECONDS)


if __name__ == "__main__":
    main()
