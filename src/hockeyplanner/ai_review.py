"""Review only text currently available to the public or submitted to editorial staff."""

import json
from hashlib import sha256
from os import getenv
from pathlib import Path
from time import time
from urllib.request import Request, urlopen
from uuid import uuid4

from flask_babel import gettext
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .database import (
    ContentHold,
    DrillReview,
    DrillShareLink,
    LibraryRecord,
    ManualReview,
    PlanShareLink,
    PlatformDrillCopy,
    PlatformDrillSubmission,
    PublishedPlatformDrill,
    ReviewJob,
    ReviewSchedule,
    User,
    UserAccess,
    UserPublicIdentity,
    conflict_insert,
)
from .drill_generation import configured_key
from .drill_languages import upgrade_drill
from .library import Library, on_hold
from .sharing import resolved_plan
from .worker_health import iso_timestamp


class ReviewSettings(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    minutes: int = Field(ge=5, le=1440)
    enabled: bool


def schedule(session):
    session.execute(conflict_insert(session, ReviewSchedule).values(id=1).on_conflict_do_nothing())
    return session.get(ReviewSchedule, 1, with_for_update=True)


def configure(sessions, settings):
    with sessions.begin() as session:
        row = schedule(session)
        row.minutes = settings.minutes
        row.enabled = settings.enabled
        if not row.enabled:
            pending = session.get(ManualReview, 1)
            if pending:
                session.delete(pending)
            row.run_id = None
            row.lease_until = 0
        row.next_run = max(int(time()), (row.last_run or 0) + settings.minutes * 60)


def manual_review(sessions, *, start):
    with sessions.begin() as session:
        row = schedule(session) if start else session.get(ReviewSchedule, 1)
        if row and not row.enabled:
            return {"state": "paused"}
        if row and row.lease_until > time():
            return {"state": "running"}
        pending = session.get(ManualReview, 1)
        if start and not pending:
            session.add(ManualReview(id=1))
            return {"state": "queued"}
        if pending:
            return {"state": "queued"}
        return {
            "state": "done",
            "last": iso_timestamp(row.last_run) if row else None,
            "next": iso_timestamp(row.next_run) if row and row.next_run else None,
            "checked": row.checked if row else 0,
            "failed": row.failed if row else 0,
        }


def categories():
    return {
        "name": gettext("Personal name"),
        "personal": gettext("Personal information"),
        "sexual": gettext("Sexual content"),
        "abuse": gettext("Insults or humiliation"),
        "hate": gettext("Discrimination"),
        "threat": gettext("Threats or violence"),
        "other": gettext("Other sensitive content"),
    }


# Only controlled codes are persisted. Neither the original text nor free-form
# model output belongs in an alert.
ISSUES = {
    "name": ("name", "A first or last name could identify a player or coach."),
    "contact": ("personal", "Contact details could let someone reach a person directly."),
    "location": ("personal", "An address or school could reveal where a person lives or studies."),
    "health": ("personal", "The text may disclose private health information."),
    "credentials": ("personal", "The text may expose login details or an access code."),
    "personal": ("personal", "Personal details could identify someone, including a minor."),
    "sexual": ("sexual", "A sexual reference may be inappropriate for young players."),
    "abuse": ("abuse", "The wording could insult, shame or belittle a player."),
    "profanity": ("abuse", "The wording may contain profanity unsuitable for young players."),
    "hate": ("hate", "The wording may target someone based on a personal characteristic."),
    "threat": ("threat", "The text may describe threats, self-harm or graphic violence."),
    "spam": ("other", "The text may promote spam or direct readers to a harmful link."),
    "other": ("other", "Check whether this content is suitable for a public youth hockey library."),
}
FIELDS = {
    "fr.title": "French title",
    "fr.description": "French description",
    "en.title": "English title",
    "en.description": "English description",
}


def explanations(review):
    if not review.findings:
        return [gettext(ISSUES[tag][1]) for tag in review.tags.split(",")]
    return [
        gettext(FIELDS[field]) + " · " + gettext(ISSUES[issue][1])
        for field, issue in json.loads(review.findings)
    ]


def validated_findings(result, text):
    if (
        not isinstance(result, dict)
        or set(result) != {"findings"}
        or not isinstance(result["findings"], list)
    ):
        raise ValueError("Invalid classification")
    sources = json.loads(text)
    findings = set()
    for entry in result["findings"]:
        if not isinstance(entry, dict) or set(entry) != {"field", "issue"}:
            raise ValueError("Invalid finding")
        field, issue = entry["field"], entry["issue"]
        if (
            not isinstance(field, str)
            or field not in FIELDS
            or not isinstance(issue, str)
            or issue not in ISSUES
        ):
            raise ValueError("Invalid finding")
        language, key = field.split(".")
        if not sources.get(language, {}).get(key, "").strip():
            raise ValueError("Missing source field")
        findings.add((field, issue))
    return sorted(findings)


_REVIEW_PROMPT = Path(__file__).with_name("prompts") / "ai_drill_review_instruction.txt"
REVIEW_INSTRUCTIONS = " ".join(_REVIEW_PROMPT.read_text(encoding="utf-8").split())
if not REVIEW_INSTRUCTIONS:
    raise ValueError(f"Empty review instructions in {_REVIEW_PROMPT.name}.")


def classify(text):
    key = configured_key()
    if not key:
        raise RuntimeError("Missing provider configuration")
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["findings"],
        "properties": {
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["field", "issue"],
                    "properties": {
                        "field": {"type": "string", "enum": list(FIELDS)},
                        "issue": {"type": "string", "enum": list(ISSUES)},
                    },
                },
            }
        },
    }
    payload = {
        "model": getenv("HOCKEYPLANNER_OPENAI_MODEL", "").strip() or "gpt-4.1-mini",
        "store": False,
        "max_output_tokens": 1200,
        "instructions": REVIEW_INSTRUCTIONS,
        "input": text,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "drill_review",
                "strict": True,
                "schema": schema,
            }
        },
    }
    request = Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=35) as response:
        data = json.load(response)
    if not isinstance(data, dict) or data.get("status") != "completed":
        raise ValueError("Incomplete classification")
    output = "".join(
        part["text"]
        for msg in data["output"]
        if msg["type"] == "message"
        for part in msg["content"]
        if part["type"] == "output_text"
    )
    return validated_findings(json.loads(output), text)


def sources(session):
    """List identifiers only. Recheck visibility before reading any text."""
    for kind, model, column in (
        ("submission", PlatformDrillSubmission, PlatformDrillSubmission.drill_id),
        ("drills", DrillShareLink, DrillShareLink.drill_id),
        ("plans", PlanShareLink, PlanShareLink.plan_id),
    ):
        for owner, item in session.execute(
            select(UserPublicIdentity.public_id, column).join_from(
                model, UserPublicIdentity, UserPublicIdentity.user_id == model.owner_id
            )
        ):
            yield kind, owner, item
    for owner, item in session.execute(
        select(PublishedPlatformDrill.owner_public_id, PublishedPlatformDrill.drill_id)
    ):
        yield "platform", owner, item


def visible_drills(session, key):
    kind, owner, item = key
    if session.get(ContentHold, key):
        return {}
    if kind == "platform":
        obj = session.get(PublishedPlatformDrill, (owner, item))
    else:
        uid = session.scalar(
            select(UserPublicIdentity.user_id).where(UserPublicIdentity.public_id == owner)
        )
        if uid is None:
            return {}
        if kind == "submission":
            if not session.get(PlatformDrillSubmission, (uid, item)):
                return {}
            obj = session.get(PlatformDrillCopy, (uid, item))
        else:
            link = DrillShareLink if kind == "drills" else PlanShareLink
            if not session.get(link, (uid, item)):
                return {}
            obj = session.scalar(
                select(LibraryRecord).where(
                    LibraryRecord.owner_id == uid,
                    LibraryRecord.collection == kind,
                    LibraryRecord.id == item,
                    LibraryRecord.body.is_not(None),
                )
            )
            if obj and kind == "plans":
                return {drill["id"]: drill for drill in resolved_plan(session, obj)["activities"]}
    return {item: json.loads(obj.body)} if obj else {}


def review_text(drill):
    translations = upgrade_drill(drill)["translations"]
    return json.dumps(
        {
            lang: {field: version.get(field, "") for field in ("title", "description")}
            for lang, version in translations.items()
            if lang in ("fr", "en")
        },
        sort_keys=True,
        ensure_ascii=False,
    )


def fingerprint(text):
    return sha256(text.encode()).hexdigest()


def current_drill(session, review):
    drill = visible_drills(session, (review.kind, review.owner, review.item)).get(review.drill)
    if drill and fingerprint(review_text(drill)) == review.fingerprint:
        return drill
    return None


def active_flags(session):
    query = (
        select(DrillReview)
        .where(DrillReview.tags != "", DrillReview.dismissed.is_(False))
        .order_by(DrillReview.created.desc())
    )
    for row in session.scalars(query):
        drill = current_drill(session, row)
        if drill:
            yield row, drill


def check_one(sessions, key, drill_id, analyze, cache, run_id):
    """Commit an approval only for an unchanged, still pending original submission."""
    job_key = (*key, drill_id)
    with sessions() as session:
        drill = visible_drills(session, key).get(drill_id)
        if not drill:
            return False
        text = review_text(drill)
        digest = fingerprint(text)
        old = session.get(DrillReview, (*key, drill_id))
        if old and old.fingerprint == digest:
            return False
    # Never hold a database transaction open while calling the provider.
    if digest not in cache:
        cache[digest] = analyze(text)
    with sessions.begin() as session:
        kind, owner, item = key
        if kind == "submission":
            uid = session.scalar(
                select(UserPublicIdentity.user_id).where(UserPublicIdentity.public_id == owner)
            )
            if not uid or not session.get(User, uid, with_for_update=True):
                return False
        settings = session.get(ReviewSchedule, 1, with_for_update=True)
        if settings.run_id != run_id or not settings.enabled:
            return False
        job = session.get(ReviewJob, job_key, with_for_update=True)
        if not job:
            return False
        current = visible_drills(session, key).get(drill_id)
        if not current or fingerprint(review_text(current)) != digest:
            return False
        result = cache[digest]
        if not isinstance(result, list):
            raise ValueError("Invalid classification")
        if all(isinstance(tag, str) and tag in categories() for tag in result):
            tags = result
            findings = None
        else:
            findings = json.dumps(result)
            tags = sorted({ISSUES[issue][0] for _, issue in result})
        if job.automatic and kind == "submission" and not tags:
            copy = session.get(PlatformDrillCopy, (uid, item))
            access = session.get(UserAccess, uid)
            if (
                copy.revision == 1
                and (access is None or access.enabled)
                and not on_hold(session, uid, "drills", copy.source_id)
            ):
                Library.finish_submission(session, copy, True)
                kind = "platform"
        session.merge(
            DrillReview(
                kind=kind,
                owner=key[1],
                item=key[2],
                drill=drill_id,
                version=uuid4(),
                fingerprint=digest,
                tags=",".join(tags),
                findings=findings,
                created=int(time()),
                dismissed=False,
            )
        )
    return True
