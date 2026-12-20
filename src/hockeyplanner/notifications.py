"""Transactional inbox and SMTP outbox. Only the recipient can read message bodies."""

from time import time

from flask_babel import gettext
from sqlalchemy import func, select, update

from .database import GroupInvitation, Notification, User, UserAccess, UserEmail, UserLocale
from .email_layout import illustrated_email
from .email_tasks import EmailNotSubmitted
from .i18n import LANGUAGES, email_text
from .public_urls import public_base_url

EVENTS = {
    "message": ("moderation", "Message from the administrator"),
    "warn": ("moderation", "Changes requested"),
    "hold": ("moderation", "Content placed in quarantine"),
    "revoke": ("moderation", "Public link revoked"),
    "unpublish": ("moderation", "Drill removed from the platform"),
    "unshare": ("moderation", "Sharing revoked"),
    "restore": ("moderation", "Quarantine lifted"),
    "approved": ("publication", "Drill published"),
    "declined": ("publication", "Publication declined"),
    "drills": ("sharing", "A drill was shared with you"),
    "plans": ("sharing", "A practice plan was shared with you"),
    "invite": ("groups", "Group invitation"),
    "expiry": ("subscription", "Full Access expires soon"),
}
CONTENT_EVENTS = tuple(
    k for k, (category, _) in EVENTS.items() if category in ("moderation", "publication")
)
IMPORTANT = ("message", "warn", "hold", "revoke", "unpublish", "unshare", "expiry")
N = Notification


def notify(session, uid, event, target, message="", reference=None, *, context=""):
    now = int(time())
    mail = event in IMPORTANT or event in ("invite", "restore")
    if event == "invite":
        # Repeated invitations must not flood the recipient's mailbox.
        mail = not session.scalar(
            select(N.id)
            .where(N.user_id == uid, N.event == "invite", N.mail != "none", N.created > now - 300)
            .limit(1)
        )
    row = N(
        user_id=uid,
        event=event,
        target=target,
        message=message,
        context=context,
        created=now,
        mail="queued" if mail else "none",
        scheduled=now if mail else None,
        reference=reference,
    )
    session.add(row)
    return row


def reminder(session, uid, reference):
    row = session.scalar(select(N).where(N.user_id == uid, N.reference == reference))
    if not row:
        row = notify(session, uid, "expiry", "account", reference.split(":")[-1], reference)
    row.mail = "sending"
    row.attempts = (row.attempts or 0) + 1
    row.scheduled = int(time()) + 600
    session.flush()
    return row.id


def finish(sessions, nid, state):
    with sessions.begin() as session:
        row = session.get(N, nid, with_for_update=True)
        if not row:
            return
        row.mail = state
        row.scheduled = None
        if state == "sent":
            row.sent_at = int(time())
        elif state == "failed" and row.event != "expiry" and row.attempts <= 3:
            row.mail = "queued"
            row.scheduled = int(time()) + (60, 300, 900)[row.attempts - 1]


def deliver(sessions, send, heartbeat=None, record=None):
    with sessions.begin() as session:
        session.execute(
            update(N)
            .where(N.mail == "sending", N.scheduled < int(time()))
            .values(mail="unknown", scheduled=None)
        )
    for _ in range(20):
        with sessions.begin() as session:
            due = (
                select(N.id)
                .where(N.mail == "queued", N.scheduled <= int(time()), N.event != "expiry")
                .order_by(N.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            nid = session.scalar(due)
            if nid is None:
                return
            claimed = session.execute(
                update(N)
                .where(N.id == nid, N.mail == "queued")
                .values(mail="sending", scheduled=int(time()) + 600, attempts=N.attempts + 1)
            )
            if not claimed.rowcount:
                continue
            row = session.get(N, nid)
            address = session.get(UserEmail, row.user_id)
            access = session.get(UserAccess, row.user_id)
            expired_invite = (
                row.event == "invite"
                and row.context
                and not session.get(GroupInvitation, (row.context, row.user_id))
            )
            if not address or (access and not access.enabled) or expired_invite:
                row.mail = "skipped"
                row.scheduled = None
                continue
            recipient = address.address
            pref = session.get(UserLocale, row.user_id)
            lang = pref.language if pref and pref.language in LANGUAGES else "en"
            subject = "Hockey Planner · " + email_text(lang, EVENTS[row.event][1])
        if heartbeat:
            heartbeat()
        try:
            link = public_base_url() + "notifications"
            paragraphs = []
            if row.event not in ("warn", "invite") and row.message:
                paragraphs.append(row.message)
            paragraphs.append(email_text(lang, "Sign in to view the details of this notification."))
            send(
                recipient,
                subject,
                "\n\n".join([subject, *paragraphs, link]) + "\n",
                **illustrated_email(
                    lang,
                    subject,
                    paragraphs,
                    link,
                    email_text(lang, "View notifications"),
                    artwork="email-verification",
                    alt=email_text(lang, "A hockey player passes a sealed envelope to a goalie"),
                ),
            )
        except EmailNotSubmitted:
            state = "failed"
        except Exception:
            # SMTP may have accepted the message. Never retry an uncertain delivery.
            state = "unknown"
        else:
            state = "sent"
        finish(sessions, nid, state)
        if record:
            record(state == "sent")


def serialize(row, username=None):
    category, title = EVENTS[row.event]
    data = dict(
        id=row.id,
        title=gettext(title),
        category=category,
        created=row.created,
        read=row.read_at,
        important=row.event in IMPORTANT,
    )
    if username is None:
        data.update(message=row.message, target=row.target)
        if category == "moderation" and row.context:
            data["title"] += " · " + row.context
    else:
        data.update(
            username=username,
            mail=row.mail,
            attempts=row.attempts,
            canRetry=row.mail == "failed" and row.event != "expiry",
            sent=row.sent_at,
            retry=row.scheduled if row.mail == "queued" else None,
        )
    return data


def banner(session, uid):
    row = session.scalar(
        select(N)
        .where(N.user_id == uid, N.read_at.is_(None), N.event.in_(IMPORTANT))
        .order_by(N.id.desc())
        .limit(1)
    )
    return serialize(row) if row else None


def inbox(sessions, uid, args, admin=False, editorial=False):
    with sessions() as session:
        q = select(N, User.username).join(User)
        result = {}
        if not admin:
            q = q.where(N.user_id == uid)
            result.update(
                unread=session.scalar(
                    select(func.count()).select_from(N).where(N.user_id == uid, N.read_at.is_(None))
                ),
                banner=banner(session, uid),
            )
        else:
            if editorial:
                q = q.where(N.event.in_(CONTENT_EVENTS))
            if args.get("mail"):
                q = q.where(N.mail == args["mail"])
            if args.get("user"):
                q = q.where(User.username.icontains(args["user"][:100], autoescape=True))
        if args.get("category"):
            q = q.where(N.event.in_([k for k, v in EVENTS.items() if v[0] == args["category"]]))
        if args.get("status"):
            q = q.where(
                N.read_at.is_(None) if args["status"] == "unread" else N.read_at.is_not(None)
            )
        size = 5 if args.get("recent") else 20
        page = max(1, min(100000, args.get("page", 1, type=int)))
        rows = session.execute(
            q.order_by(N.id.desc()).offset((page - 1) * size).limit(size + 1)
        ).all()
        return dict(
            **result,
            more=len(rows) > size,
            items=[serialize(n, name if admin else None) for n, name in rows[:size]],
        )
