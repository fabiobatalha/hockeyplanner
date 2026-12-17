"""Run AI reviews independently of web requests and subscription emails."""

import logging
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from time import sleep, time
from urllib.error import HTTPError
from uuid import uuid4

from sqlalchemy import func, select, update

from .ai_review import (
    check_one,
    classify,
    fingerprint,
    review_text,
    schedule,
    sources,
    visible_drills,
)
from .database import (
    DrillReview,
    ManualReview,
    ReviewIncident,
    ReviewJob,
    ReviewSchedule,
    configured_database,
    conflict_insert,
    open_database,
)
from .worker_health import REVIEW_WORKER, WorkerHealth

logger = logging.getLogger(__name__)
LEASE = 180


RETRY_SECONDS = (30, 120, 600)


def error_code(exc):
    if isinstance(exc, HTTPError):
        return f"http_{exc.code}"
    if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
        return "timeout"
    if isinstance(exc, (OSError, HTTPException)):
        return "network"
    if isinstance(exc, RuntimeError):
        return "configuration"
    return "invalid_response"


def record_failure(sessions, job_key, exc, run_id):
    now = int(time())
    code = error_code(exc)
    with sessions.begin() as session:
        settings = session.get(ReviewSchedule, 1, with_for_update=True)
        job = session.get(ReviewJob, job_key, with_for_update=True)
        if not job or run_id != settings.run_id:
            return
        job.failures += 1
        job.error = code
        job.failed_at = now
        delay = (
            RETRY_SECONDS[job.failures - 1]
            if job.failures <= len(RETRY_SECONDS)
            else settings.minutes * 60
        )
        if isinstance(exc, HTTPError):
            hint = (exc.headers or {}).get("Retry-After", "")
            if hint.isdigit() and len(hint) <= 6:
                delay = max(delay, int(hint))
            elif hint:
                try:
                    delay = max(delay, int(parsedate_to_datetime(hint).timestamp()) - now)
                except ValueError, TypeError, OverflowError:
                    pass
        job.due = now + delay
        session.merge(ReviewIncident(id=1, error=code, failed_at=now, attempts=job.failures))
        logger.warning("AI review failed (%s), retry in %d seconds.", code, delay)


def enqueue_changes(sessions, renew):
    with sessions() as session:
        keys = list(sources(session))
        previous = {
            (r.kind, r.owner, r.item, r.drill): r.fingerprint
            for r in session.scalars(select(DrillReview))
        }
    for key in keys:
        if not renew():
            return False
        with sessions.begin() as session:
            for drill_id, drill in visible_drills(session, key).items():
                if previous.pop((*key, drill_id), None) != fingerprint(review_text(drill)):
                    session.execute(
                        conflict_insert(session, ReviewJob)
                        .values(kind=key[0], owner=key[1], item=key[2], drill=drill_id)
                        .on_conflict_do_nothing()
                    )
    with sessions.begin() as session:
        for key in previous:
            review = session.get(DrillReview, key)
            if review and key[3] not in visible_drills(session, key[:3]):
                session.delete(review)
    return True


def run_due(sessions, analyze=classify):
    now = int(time())
    health = WorkerHealth(sessions)
    with sessions.begin() as session:
        settings = session.get(ReviewSchedule, 1, with_for_update=True) or schedule(session)
        if not settings.enabled or settings.lease_until > now:
            return False
        periodic = settings.next_run <= now
        manual = session.get(ManualReview, 1) is not None
        if (
            not periodic
            and not manual
            and not session.scalar(select(ReviewJob.kind).where(ReviewJob.due <= now).limit(1))
        ):
            return False
        run_id = settings.run_id = uuid4()
        settings.lease_until = now + LEASE

    def renew():
        with sessions.begin() as session:
            row = session.get(ReviewSchedule, 1, with_for_update=True)
            if row.run_id != run_id or not row.enabled:
                return False
            row.lease_until = int(time()) + LEASE
        health.heartbeat(REVIEW_WORKER)
        return True

    if (periodic or manual) and not enqueue_changes(sessions, renew):
        return False
    checked = 0
    cache = {}
    while renew():
        with sessions() as session:
            job = session.scalar(
                select(ReviewJob)
                .where(ReviewJob.due <= int(time()))
                .order_by(ReviewJob.automatic.desc(), ReviewJob.due, ReviewJob.item)
                .limit(1)
            )
            if not job:
                break
            key = (job.kind, job.owner, job.item, job.drill)
        try:
            checked += check_one(sessions, key[:3], key[3], analyze, cache, run_id)
        except (OSError, HTTPException, ValueError, KeyError, TypeError, RuntimeError) as exc:
            record_failure(sessions, key, exc, run_id)
            if getattr(exc, "code", None) in (401, 403, 429) or isinstance(exc, RuntimeError):
                # Back off the rest of this batch on provider-wide failures.
                with sessions.begin() as session:
                    failed_job = session.get(ReviewJob, key)
                    if failed_job:
                        session.execute(
                            update(ReviewJob).where(ReviewJob.due <= now).values(due=failed_job.due)
                        )
                break
            continue
        with sessions.begin() as session:
            row = session.get(ReviewSchedule, 1, with_for_update=True)
            if row.run_id != run_id:
                return False
            done = session.get(ReviewJob, key)
            if done:
                session.delete(done)

    with sessions.begin() as session:
        row = session.get(ReviewSchedule, 1, with_for_update=True)
        if row.run_id != run_id:
            return False
        row.run_id = None
        row.lease_until = 0
        if manual:
            session.delete(session.get(ManualReview, 1))
        row.last_run = int(time())
        row.checked = checked
        row.failed = failed = session.scalar(
            select(func.count()).select_from(ReviewJob).where(ReviewJob.failures > 0)
        )
        if periodic:
            row.next_run = max(row.last_run, now + row.minutes * 60)
        next_run = row.next_run
    health.heartbeat(REVIEW_WORKER, check_ok=not failed, next_check=next_run)
    logger.info("AI review completed. Checked %d, outstanding failures %d.", checked, failed)
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    target = configured_database()
    if not target:
        raise SystemExit("PostgreSQL required")
    sessions = open_database(target)
    logger.info("AI drill review worker started.")
    heartbeat = 0
    while True:
        try:
            if time() >= heartbeat:
                WorkerHealth(sessions).heartbeat(REVIEW_WORKER)
                heartbeat = time() + 60
            run_due(sessions)
        except Exception as exc:
            logger.error("AI review interrupted (%s).", type(exc).__name__)
            try:
                WorkerHealth(sessions).heartbeat(REVIEW_WORKER, check_ok=False)
            except Exception:
                logger.error("Worker heartbeat unavailable.")
        sleep(3)


if __name__ == "__main__":
    main()
