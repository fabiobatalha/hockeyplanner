"""Deliver verification emails and apply confirmed registrations or address changes."""

import hashlib
import hmac
import os
import secrets
import smtplib
import ssl
import time
from collections.abc import Callable
from email.message import EmailMessage

from flask_babel import gettext
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from .accounts import (
    Accounts,
    EmailTaken,
    IncorrectPassword,
    UsernameTaken,
    password_hash,
    token_hash,
)
from .database import (
    EmailConfirmation,
    FailedEmail,
    PasswordResetRequest,
    User,
    UserAccess,
    UserEmail,
)
from .email_layout import illustrated_email
from .email_tasks import EmailDeliveryError, EmailNotSubmitted, EmailTasks
from .i18n import email_text
from .models import ConfirmEmail, EmailUpdate, Registration
from .public_urls import public_base_url

CONFIRMATION_AGE = 30 * 60
SMTP_TIMEOUT_SECONDS = 30


class ConfirmationError(Exception):
    pass


def public_email_link(path: str) -> str:
    try:
        return public_base_url() + path
    except ValueError as error:
        raise EmailDeliveryError(
            gettext("Email delivery is not configured. Contact the site administrator.")
        ) from error


def smtp_confirmation(address: str, code: str, token: str, *, language: str = "en") -> None:
    link = public_email_link(f"confirm-email/{token}")
    subject = email_text(language, "Confirm your Hockey Planner email")
    code_line = email_text(
        language, "Your Hockey Planner confirmation code is %(code)s.", code=code
    )
    instructions = email_text(language, "Open %(link)s and enter the six-digit code.", link=link)
    notice = email_text(
        language,
        "The request expires in 30 minutes. If you did not request this, "
        "you can ignore this message.",
    )
    send_email(
        address,
        subject,
        f"{code_line}\n\n{instructions}\n{notice}\n",
        **illustrated_email(
            language,
            subject,
            (code_line, notice),
            link,
            email_text(language, "Confirm your email"),
            artwork="email-verification",
            alt=email_text(language, "A hockey player passes a sealed envelope to a goalie"),
        ),
    )


def smtp_settings() -> tuple[str, str, str, int]:
    host = os.getenv("HOCKEYPLANNER_SMTP_HOST")
    sender = os.getenv("HOCKEYPLANNER_SMTP_FROM")
    mode = os.getenv("HOCKEYPLANNER_SMTP_SECURITY", "starttls")
    try:
        port = int(os.getenv("HOCKEYPLANNER_SMTP_PORT", "465" if mode == "ssl" else "587"))
    except ValueError as error:
        raise EmailDeliveryError(
            gettext("Email delivery is not configured. Contact the site administrator.")
        ) from error
    if not host or not sender or mode not in ("starttls", "ssl") or not 1 <= port <= 65535:
        raise EmailDeliveryError(
            gettext("Email delivery is not configured. Contact the site administrator.")
        )
    return host, sender, mode, port


def send_email(
    address: str,
    subject: str,
    body: str,
    *,
    html: str | None = None,
    inline_jpeg: tuple[str, bytes] | None = None,
) -> None:
    """Send an SMTP message and distinguish rejection from uncertain submission."""
    try:
        host, sender, mode, port = smtp_settings()
    except EmailDeliveryError as error:
        raise EmailNotSubmitted(str(error)) from error
    sending = False
    try:
        message = EmailMessage()
        message["From"] = sender
        message["To"] = address
        message["Subject"] = subject
        message.set_content(body)
        if html is not None:
            message.add_alternative(html, subtype="html")
            if inline_jpeg is not None:
                cid, image = inline_jpeg
                message.get_payload()[-1].add_related(
                    image,
                    maintype="image",
                    subtype="jpeg",
                    cid=f"<{cid}>",
                    disposition="inline",
                )
        context = ssl.create_default_context()
        username = os.getenv("HOCKEYPLANNER_SMTP_USERNAME")
        password = os.getenv("HOCKEYPLANNER_SMTP_PASSWORD", "")
        for attempt in range(3):
            sending = False
            try:
                client = (
                    smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT_SECONDS, context=context)
                    if mode == "ssl"
                    else smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS)
                )
                with client:
                    if mode == "starttls":
                        client.starttls(context=context)
                    if username:
                        client.login(username, password)
                    sending = True
                    client.send_message(message)
                return
            except TimeoutError, smtplib.SMTPServerDisconnected:
                # A send attempt can have been accepted even if the reply was lost.
                if sending or attempt == 2:
                    raise
    except (OSError, ValueError, smtplib.SMTPException) as error:
        rejected = isinstance(
            error, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError)
        )
        failure = EmailDeliveryError if sending and not rejected else EmailNotSubmitted
        raise failure(gettext("Could not send the email. Try again later.")) from error


def code_hash(code: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", code.encode("ascii"), salt, 100_000)


class EmailConfirmations:
    """Track expiring verification codes and apply changes after confirmation."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        send: Callable[[str, str, str], None],
        tasks: EmailTasks,
        failures=None,
    ) -> None:
        self.sessions = sessions
        self.send = send
        self.tasks = tasks
        self.failures = failures

    @staticmethod
    def remove_expired(session: Session) -> None:
        session.execute(
            delete(EmailConfirmation).where(EmailConfirmation.expires <= int(time.time()))
        )

    def cleanup(self) -> None:
        with self.sessions.begin() as session:
            self.remove_expired(session)

    @staticmethod
    def request(
        email: str, *, password_digest: bytes, **fields
    ) -> tuple[EmailConfirmation, str, str]:
        """Create a pending record and the plaintext token and code needed for delivery."""
        token = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1_000_000):06d}"
        salt = secrets.token_bytes(16)
        pending = EmailConfirmation(
            token_hash=token_hash(token),
            email=email,
            code_salt=salt,
            code_digest=code_hash(code, salt),
            expires=int(time.time()) + CONFIRMATION_AGE,
            attempts_left=5,
            password_digest=password_digest,
            return_to="",
            **fields,
        )
        return pending, token, code

    def _discard(self, digest: bytes) -> None:
        with self.sessions.begin() as session:
            session.execute(delete(EmailConfirmation).where(EmailConfirmation.token_hash == digest))

    def _deliver(
        self, digest: bytes, address: str, token: str, code: str, language: str, *, retry=False
    ) -> bool:
        with self.sessions() as session:
            pending = session.get(EmailConfirmation, digest)
            if pending is None or pending.expires <= int(time.time()):
                return False
            expires = pending.expires
        try:
            if self.send is smtp_confirmation:
                smtp_confirmation(address, code, token, language=language)
            else:
                self.send(address, code, token)
            return True
        except Exception as error:
            if self.failures and not retry:
                self.failures.record(
                    "confirmation", address, digest.hex(), language, expires, error
                )
            raise

    def retry_delivery(self, email_id, reference, address, language):
        """Rotate verification credentials and resend an unexpired request."""
        token = secrets.token_urlsafe(32)
        digest = token_hash(token)
        code = f"{secrets.randbelow(1_000_000):06d}"
        salt = secrets.token_bytes(16)
        with self.sessions.begin() as session:
            pending = session.get(EmailConfirmation, bytes.fromhex(reference), with_for_update=True)
            if pending is None or pending.expires <= int(time.time()) or pending.email != address:
                return False
            pending.token_hash = digest
            pending.code_salt = salt
            pending.code_digest = code_hash(code, salt)
            session.execute(
                update(FailedEmail).where(FailedEmail.id == email_id).values(reference=digest.hex())
            )
        return self._deliver(digest, address, token, code, language, retry=True)

    def _queue(self, pending: EmailConfirmation, token: str, code: str, language: str) -> None:
        try:
            self.tasks.submit(
                self._deliver, pending.token_hash, pending.email, token, code, language
            )
        except EmailDeliveryError:
            self._discard(pending.token_hash)
            raise

    def _check_delivery_settings(self) -> None:
        if self.send is smtp_confirmation:
            smtp_settings()
            public_email_link("")

    def start_registration(self, details: Registration, language: str = "en") -> None:
        """Queue verification for a registration before creating its account."""
        salt = secrets.token_bytes(16)
        pending, token, code = self.request(
            details.email,
            username=details.username,
            password_salt=salt,
            password_digest=password_hash(details.password, salt),
        )
        pending.return_to = details.return_to
        with self.sessions.begin() as session:
            self.remove_expired(session)
            if (
                session.scalar(
                    select(User.id).where(func.lower(User.username) == details.username.lower())
                )
                is not None
            ):
                raise UsernameTaken
            if (
                session.scalar(
                    select(UserEmail.user_id).where(
                        UserEmail.lookup_key == details.email.casefold()
                    )
                )
                is not None
            ):
                raise EmailTaken
            self._check_delivery_settings()
            session.add(pending)
        self._queue(pending, token, code, language)

    def start_change(self, user_id: int, changes: EmailUpdate, language: str = "en") -> None:
        """Queue verification for a new address while keeping the current one active."""
        with self.sessions.begin() as session:
            self.remove_expired(session)
            user = session.get(User, user_id)
            if not user or not hmac.compare_digest(
                password_hash(changes.password, user.salt), user.password_hash
            ):
                raise IncorrectPassword
            existing = session.scalar(
                select(UserEmail.user_id).where(UserEmail.lookup_key == changes.email.casefold())
            )
            if existing is not None and existing != user_id:
                raise EmailTaken
            self._check_delivery_settings()
            pending, token, code = self.request(
                changes.email, user_id=user_id, password_digest=user.password_hash
            )
            session.execute(delete(EmailConfirmation).where(EmailConfirmation.user_id == user_id))
            session.add(pending)
        self._queue(pending, token, code, language)

    def confirm(self, confirmation: ConfirmEmail) -> tuple[int | None, str]:
        """Consume a valid challenge and return the account ID only for a new registration."""
        failure = gettext(
            "This confirmation request is expired or no longer available. Start a new request."
        )
        with self.sessions.begin() as session:
            self.remove_expired(session)
            pending = session.get(
                EmailConfirmation, token_hash(confirmation.token), with_for_update=True
            )
            if pending is not None:
                if not hmac.compare_digest(
                    pending.code_digest, code_hash(confirmation.code, pending.code_salt)
                ):
                    pending.attempts_left -= 1
                    if pending.attempts_left:
                        failure = gettext("Incorrect code. Check the six digits in your email.")
                    else:
                        session.delete(pending)
                elif pending.user_id is None:
                    new_user = Accounts.create_user(
                        session,
                        pending.username,
                        pending.password_salt,
                        pending.password_digest,
                        email=pending.email,
                        tier="pending",
                    )
                    session.delete(pending)
                    return new_user, pending.return_to
                else:
                    user = session.get(User, pending.user_id)
                    access = session.get(UserAccess, pending.user_id)
                    if (
                        user
                        and (access is None or access.enabled)
                        and hmac.compare_digest(user.password_hash, pending.password_digest)
                    ):
                        Accounts.save_email(session, user.id, pending.email)
                        session.execute(
                            delete(PasswordResetRequest).where(
                                PasswordResetRequest.user_id == user.id
                            )
                        )
                        session.delete(pending)
                        return None, ""
                    session.delete(pending)
        raise ConfirmationError(failure)
