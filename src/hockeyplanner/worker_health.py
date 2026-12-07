"""Persist worker heartbeats and expose their health for administration."""

from datetime import UTC, datetime
from time import time

from sqlalchemy import select

from .database import WorkerHeartbeat, WorkerSchedule, conflict_insert

SUBSCRIPTION_WORKER = "subscription-reminders"
PLATFORM_WORKERS = (SUBSCRIPTION_WORKER,)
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
                workers.append(
                    {
                        "id": name,
                        "status": status,
                        "last_seen": iso_timestamp(row.last_seen if row else None),
                        "last_check": iso_timestamp(row.last_check if row else None),
                        "last_success": iso_timestamp(schedule.last_success if schedule else None),
                        "next_check": iso_timestamp(
                            schedule.next_check if schedule and status != "offline" else None
                        ),
                    }
                )
        return {
            "status": "healthy"
            if all(item["status"] == "healthy" for item in workers)
            else "degraded",
            "workers": workers,
        }
