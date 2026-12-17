"""Private security report inbox and content-free email alerts."""

import logging
from datetime import UTC, datetime
from time import time
from typing import Literal, get_args
from uuid import UUID, uuid4

from flask_babel import gettext
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import func, select, update

from .database import SecurityReport, User, UserAccess, UserEmail, UserLocale
from .email_confirmation import send_email
from .email_tasks import EmailDeliveryError, EmailNotSubmitted
from .i18n import email_text

logger = logging.getLogger(__name__)
Category = Literal["access", "privacy", "other"]
Status = Literal["new", "review", "resolved", "dismissed"]
PAGE_SIZE = 15


def categories():
    return dict(
        zip(
            get_args(Category),
            (gettext("Account access"), gettext("Data exposure"), gettext("Other security issue")),
            strict=True,
        )
    )


def statuses():
    return dict(
        zip(
            get_args(Status),
            (
                gettext("New"),
                gettext("Under review"),
                gettext("Resolved"),
                gettext("Dismissed"),
            ),
            strict=True,
        )
    )


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    category: Category
    email: EmailStr | None = None
    description: str = Field(min_length=10, max_length=4000)
    steps: str = Field(default="", max_length=3000)

    @field_validator("description", "steps")
    @classmethod
    def reject_null(cls, value):
        if "\x00" in value:
            raise ValueError("Invalid text")
        return value


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Status
    notes: str = Field(max_length=4000, pattern=r"^[^\x00]*$")
    revision: int = Field(ge=1, le=2147483647)


def notify(address, language, url):
    send_email(address, email_text(language, "New security report"), url + "\n")
    return True


class SecurityReports:
    def __init__(self, sessions, tasks, public_root, failures):
        self.sessions = sessions
        self.tasks = tasks
        self.failures = failures
        self.url = public_root + "admin/security-reports"

    @staticmethod
    def _admin(session):
        return session.execute(
            select(UserEmail.address, UserLocale.language)
            .select_from(User)
            .join(UserEmail, UserEmail.user_id == User.id)
            .join(UserAccess, UserAccess.user_id == User.id)
            .outerjoin(UserLocale, UserLocale.user_id == User.id)
            .where(
                func.lower(User.username) == "admin",
                UserAccess.role == "poweruser",
                UserAccess.enabled,
            )
        ).first()

    def submit(self, data: Submission):
        report_id = uuid4()
        with self.sessions.begin() as session:
            session.add(SecurityReport(id=report_id, created=int(time()), **data.model_dump()))
            admin = self._admin(session)
        if admin:
            language = admin.language or "en"
            try:
                self.tasks.submit(self._deliver, admin.address, language, str(report_id))
            except EmailDeliveryError as error:
                self.failures.record(
                    "security_report",
                    admin.address,
                    str(report_id),
                    language,
                    None,
                    EmailNotSubmitted(str(error)),
                )
                logger.warning("Security report saved but notification could not be queued.")

    def _deliver(self, address, language, reference):
        try:
            return notify(address, language, self.url)
        except Exception as error:
            self.failures.record("security_report", address, reference, language, None, error)
            raise

    def retry_delivery(self, email_id, reference, address, language):
        with self.sessions() as session:
            admin = self._admin(session)
            if (
                not admin
                or admin.address != address
                or not session.get(SecurityReport, UUID(reference))
            ):
                return False
        return notify(address, language, self.url)

    def inbox(self, status, page):
        with self.sessions() as session:
            counts = dict(
                session.execute(
                    select(SecurityReport.status, func.count()).group_by(SecurityReport.status)
                ).all()
            )
            total = counts.get(status, 0) if status else sum(counts.values())
            pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(max(page, 1), pages)
            query = select(SecurityReport)
            if status:
                query = query.where(SecurityReport.status == status)
            reports = session.scalars(
                query.order_by(SecurityReport.created.desc(), SecurityReport.id.desc())
                .offset((page - 1) * PAGE_SIZE)
                .limit(PAGE_SIZE)
            ).all()
            rows = [
                (report, datetime.fromtimestamp(report.created, UTC).strftime("%Y-%m-%d %H:%M UTC"))
                for report in reports
            ]
        return dict(rows=rows, report_counts=counts, selected=status, number=page, pages=pages)

    def review(self, report_id, changes: Review):
        with self.sessions.begin() as session:
            result = session.execute(
                update(SecurityReport)
                .where(SecurityReport.id == report_id, SecurityReport.revision == changes.revision)
                .values(status=changes.status, notes=changes.notes, revision=changes.revision + 1)
            )
            return result.rowcount == 1
