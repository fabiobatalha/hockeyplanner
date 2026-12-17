"""Persist worker heartbeats and expose their health for administration."""

from datetime import UTC, datetime
from time import time

from sqlalchemy import func, select

from .database import (
    ReviewIncident,
    ReviewJob,
    ReviewSchedule,
    WorkerHeartbeat,
    WorkerSchedule,
    conflict_insert,
)

SUBSCRIPTION_WORKER = "subscription-reminders"
REVIEW_WORKER = "drill-review"
PLATFORM_WORKERS = (SUBSCRIPTION_WORKER, REVIEW_WORKER)
HEARTBEAT_SECONDS = 60
STALE_SECONDS = 5 * HEARTBEAT_SECONDS


def iso_timestamp(value: int | None) -> str | None:
    return datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None


class WorkerHealth:
    """Store worker liveness and scheduling information."""

    def __init__(self, sessions) -> None:
        self.sessions = sessions

    def heartbeat(
        self, name: str, *, check_ok: bool | None = None, next_check: int | None = None
    ) -> None:
        """Update liveness and optionally record an execution result and next check."""
        now = int(time())
        fields = {"last_seen": now}
        if check_ok is not None:
            fields.update(last_check=now, check_ok=check_ok)
        with self.sessions.begin() as session:
            session.execute(
                conflict_insert(session, WorkerHeartbeat)
                .values(name=name, **fields)
                .on_conflict_do_update(index_elements=["name"], set_=fields)
            )
            if next_check is not None:
                schedule = {"next_check": next_check}
                if check_ok:
                    schedule["last_success"] = now
                session.execute(
                    conflict_insert(session, WorkerSchedule)
                    .values(name=name, **schedule)
                    .on_conflict_do_update(index_elements=["name"], set_=schedule)
                )

    def read(self) -> dict:
        """Derive worker health from heartbeat age and reported execution status."""
        with self.sessions() as session:
            rows = {
                row.name: row
                for row in session.scalars(
                    select(WorkerHeartbeat).where(WorkerHeartbeat.name.in_(PLATFORM_WORKERS))
                )
            }
            schedules = {
                row.name: row
                for row in session.scalars(
                    select(WorkerSchedule).where(WorkerSchedule.name.in_(PLATFORM_WORKERS))
                )
            }
            review = session.get(ReviewSchedule, 1)
            incident = session.get(ReviewIncident, 1)
            failed_jobs = ReviewJob.failures > 0
            pending = session.scalar(select(func.count()).select_from(ReviewJob).where(failed_jobs))
            last = session.scalar(
                select(ReviewJob).where(failed_jobs).order_by(ReviewJob.failed_at.desc()).limit(1)
            )
            retry = session.scalar(select(func.min(ReviewJob.due)).where(failed_jobs))
            now = int(time())
            workers = []
            for name in PLATFORM_WORKERS:
                row = rows.get(name)
                schedule = schedules.get(name)
                status = "offline"
                if row and now - row.last_seen < STALE_SECONDS:
                    status = (
                        "starting"
                        if row.check_ok is None
                        else "healthy"
                        if row.check_ok
                        else "degraded"
                    )
                next_check = schedule.next_check if schedule else None
                if name == REVIEW_WORKER and review:
                    next_check = (
                        review.next_run
                        if review.enabled and review.next_run and review.lease_until <= now
                        else None
                    )
                details = {}
                if name == REVIEW_WORKER and review:
                    if pending and status != "offline":
                        status = "degraded"
                    details = dict(
                        enabled=review.enabled,
                        failed_jobs=pending,
                        error=last.error if last else incident.error if incident else None,
                        attempts=last.failures if last else incident.attempts if incident else 0,
                        failed_at=iso_timestamp(
                            last.failed_at if last else incident.failed_at if incident else None
                        ),
                        retry_at=iso_timestamp(retry if review.enabled else None),
                    )
                workers.append(
                    {
                        **details,
                        "id": name,
                        "status": status,
                        "last_seen": iso_timestamp(row.last_seen if row else None),
                        "last_check": iso_timestamp(row.last_check if row else None),
                        "last_success": iso_timestamp(schedule.last_success if schedule else None),
                        "next_check": iso_timestamp(next_check if status != "offline" else None),
                    }
                )
        return {
            "status": "healthy"
            if all(item["status"] == "healthy" for item in workers)
            else "degraded",
            "workers": workers,
        }
