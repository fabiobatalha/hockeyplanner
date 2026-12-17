"""Expose the JSON API and enforce session and administrator access."""

import json
import re
import time
from threading import Lock
from urllib.parse import urlsplit

from flask import Blueprint, Response, abort, current_app, g, jsonify, make_response, request
from flask_babel import gettext
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from .accounts import (
    SESSION_AGE,
    AccountNotFound,
    Accounts,
    AdministrationDenied,
    EmailTaken,
    IncorrectPassword,
    UsernameTaken,
)
from .ai_review import ReviewSettings, manual_review
from .ai_review import configure as configure_review
from .database import Notification, subscription_today
from .drill_generation import (
    MAX_IMAGE_BYTES,
    DrillGenerationError,
    DrillGenerator,
    GenerationPaused,
    image_media_type,
)
from .email_confirmation import ConfirmationError, EmailConfirmations
from .email_tasks import EmailDeliveryError, EmailTasks
from .failed_email import FailedEmails
from .groups import Groups
from .i18n import language_tag
from .library import (
    MODELS,
    CapacityExceeded,
    Library,
    PlanChanged,
    PlatformDrillNotFound,
    StationOverlap,
    valid_id,
)
from .models import (
    PASSWORD_REQUIREMENTS,
    AccountDeletion,
    AccountUpdate,
    ConfirmEmail,
    DrillGenerationRequest,
    EmailUpdate,
    ForgotPassword,
    FreePlanLimitUpdate,
    GroupName,
    GroupPlanEdit,
    LibraryImport,
    Login,
    PasswordChange,
    PlanCopyRequest,
    PlanLinkClaim,
    PlanLinkPreview,
    PlanShareRequest,
    PlatformDrillEdit,
    PlatformDrillReview,
    PromotionCreate,
    PromotionPreview,
    PromotionSettings,
    PublishedDrillEdit,
    Registration,
    ResetPassword,
    SubscriptionExpiration,
    TierSelection,
)
from .moderation import Decision, Moderation, ReportInput
from .notifications import inbox
from .password_reset import InvalidPasswordReset, PasswordResets
from .promotions import Promotions, PromotionUnavailable
from .security_reports import Review, SecurityReports, Submission
from .sharing import ShareNotFound, Sharing
from .system_health import SystemHealth
from .turnstile import Turnstile
from .worker_health import WorkerHealth

SESSION_COOKIE = "hockeyplanner_session"


class LoginLimiter:
    """Track login attempts within the configured rate-limit window."""

    def __init__(self, limit=15, window=60) -> None:
        self.limit = limit
        self.window = window
        self.lock = Lock()
        self.attempts = {}

    def allow(self, address: str) -> bool:
        now = time.monotonic()
        with self.lock:
            self.attempts = {
                key: value for key, value in self.attempts.items() if value[0] > now - self.window
            }
            start, count, failures = self.attempts.get(address, (now, 0, 0))
            self.attempts[address] = (start, count + 1, failures)
            return count < self.limit

    def login_failures(self, address: str, *, record=False) -> int:
        with self.lock:
            start, count, failures = self.attempts.get(address, (time.monotonic(), 0, 0))
            if record:
                failures += 1
                self.attempts[address] = (start, count, failures)
            return failures


def session_token() -> str | None:
    token = request.cookies.get(SESSION_COOKIE, "")
    return token if re.fullmatch(r"[A-Za-z0-9_-]{43}", token) else None


def create_api(
    library: Library,
    accounts: Accounts,
    sharing: Sharing,
    confirmations: EmailConfirmations,
    resets: PasswordResets,
    worker_health: WorkerHealth,
    promotions: Promotions,
    system_health: SystemHealth,
    drill_generator: DrillGenerator,
    groups: Groups,
    failures: FailedEmails,
    email_tasks: EmailTasks,
    turnstile: Turnstile,
    reports: SecurityReports,
    moderation: Moderation,
) -> Blueprint:
    """Register JSON routes and their access, caching, and error handling policies."""
    api = Blueprint("planner_api", __name__, url_prefix="/api")
    limiter = LoginLimiter()
    report_limiter = LoginLimiter(limit=5, window=600)

    @api.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error=error.description), error.code

    @api.errorhandler(PromotionUnavailable)
    def unavailable_promotion(error):
        return jsonify(error=str(error)), 409

    @api.errorhandler(ValidationError)
    @api.errorhandler(ValueError)
    @api.errorhandler(RecursionError)
    def invalid_data(error):
        if isinstance(error, ValidationError) and any(
            item["type"] == "password_policy" for item in error.errors()
        ):
            return jsonify(error=gettext(PASSWORD_REQUIREMENTS)), 400
        return jsonify(error=gettext("Invalid data. Check your input and try again.")), 400

    @api.errorhandler(UsernameTaken)
    def duplicate_username(_error):
        return jsonify(error=gettext("This username is already taken.")), 409

    @api.errorhandler(AdministrationDenied)
    def administration_denied(error):
        return jsonify(error=str(error)), 403

    @api.errorhandler(AccountNotFound)
    def account_not_found(_error):
        return jsonify(error=gettext("User account not found.")), 404

    @api.errorhandler(EmailTaken)
    def duplicate_email(_error):
        return jsonify(error=gettext("That email address is already in use.")), 409

    @api.errorhandler(IncorrectPassword)
    def incorrect_password(_error):
        return jsonify(error=gettext("Incorrect current password.")), 403

    @api.errorhandler(EmailDeliveryError)
    def email_delivery_error(error):
        return jsonify(error=str(error)), 503

    @api.errorhandler(ConfirmationError)
    def invalid_confirmation(error):
        return jsonify(error=str(error)), 400

    @api.errorhandler(InvalidPasswordReset)
    def invalid_password_reset(error):
        return jsonify(error=str(error)), 400

    @api.errorhandler(CapacityExceeded)
    def capacity_exceeded(error):
        return jsonify(
            error=str(error),
            code="plan_limit",
            capacity={
                "collection": error.collection,
                "limit": error.limit,
                "used": error.used,
                "requested": error.requested,
            },
        ), 409

    @api.errorhandler(ShareNotFound)
    def share_not_found(error):
        return jsonify(error=str(error)), 404

    @api.errorhandler(PlanChanged)
    def plan_changed(error):
        return jsonify(error=str(error)), 409

    @api.errorhandler(StationOverlap)
    def station_overlap(error):
        return jsonify(error=str(error)), 400

    @api.route("/groups", methods=["GET", "POST"])
    def practice_groups():
        if request.method == "GET":
            return jsonify(groups=groups.list(g.user.id), invitations=groups.invitations(g.user.id))
        details = GroupName.model_validate(request.get_json())
        return jsonify(id=groups.create(g.user.id, details.name)), 201

    @api.route("/groups/<uuid:group_id>", methods=["GET", "PUT", "DELETE"])
    def practice_group(group_id):
        group_id = str(group_id)
        if request.method == "GET":
            return jsonify(groups.read(g.user.id, group_id))
        if request.method == "PUT":
            details = GroupName.model_validate(request.get_json())
            groups.rename(g.user.id, group_id, details.name)
        else:
            groups.delete(g.user.id, group_id)
        return "", 204

    @api.post("/groups/<uuid:group_id>/members")
    def add_group_member(group_id):
        details = PlanShareRequest.model_validate(request.get_json())
        groups.invite(g.user.id, str(group_id), details.username)
        return "", 204

    @api.route("/groups/<uuid:group_id>/invitation", methods=["POST", "DELETE"])
    def answer_group_invitation(group_id):
        groups.answer_invitation(g.user.id, str(group_id), accept=request.method == "POST")
        return "", 204

    @api.delete("/groups/<uuid:group_id>/members/<uuid:member_id>")
    def remove_group_member(group_id, member_id):
        groups.remove_member(g.user.id, str(group_id), accounts.internal_id(member_id))
        return "", 204

    @api.put("/groups/<uuid:group_id>/plans/<uuid:plan_id>")
    def share_group_plan(group_id, plan_id):
        groups.share(g.user.id, str(group_id), str(plan_id))
        return "", 204

    @api.route(
        "/groups/<uuid:group_id>/plans/<uuid:owner_id>/<uuid:plan_id>",
        methods=["GET", "PUT", "DELETE"],
    )
    def group_plan(group_id, owner_id, plan_id):
        owner = accounts.internal_id(owner_id)
        if request.method == "GET":
            return jsonify(groups.plan(g.user.id, str(group_id), owner, str(plan_id)))
        if request.method == "DELETE":
            groups.unshare(g.user.id, str(group_id), owner, str(plan_id))
            return "", 204
        details = GroupPlanEdit.model_validate(request.get_json())
        body = groups.update_plan(
            g.user.id,
            str(group_id),
            owner,
            str(plan_id),
            details.plan.model_copy(update={"revision": details.revision}),
        )
        return Response(body, mimetype="application/json")

    @api.errorhandler(PlatformDrillNotFound)
    def platform_drill_not_found(_error):
        return jsonify(error=gettext("This platform drill is no longer available.")), 404

    @api.errorhandler(SQLAlchemyError)
    def database_error(_error):
        return jsonify(error=gettext("The application database is unavailable.")), 503

    @api.before_request
    def authorize():
        origin = request.headers.get("Origin")
        if request.method in {"POST", "PUT", "DELETE"} and origin:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or parsed.netloc.lower() != request.host.lower()
            ):
                abort(403, gettext("This request must come from the planner."))
        if request.endpoint not in {
            "planner_api.login",
            "planner_api.register",
            "planner_api.report_security",
            "planner_api.report_content",
            "planner_api.logout",
            "planner_api.confirm_email",
            "planner_api.preview_plan_link",
            "planner_api.forgot_password",
            "planner_api.reset_password",
        }:
            g.user = accounts.get_user(session_token())
            if request.endpoint != "planner_api.account" and g.user is None:
                abort(401, gettext("Sign in to continue."))
            if (
                request.endpoint
                not in {
                    "planner_api.account",
                    "planner_api.update_email",
                    "planner_api.delete_account",
                }
                and not g.user.email
            ):
                abort(403, gettext("Add an email address to your account to continue."))
            if (
                request.endpoint
                not in {
                    "planner_api.account",
                    "planner_api.update_email",
                    "planner_api.select_tier",
                    "planner_api.preview_promotion",
                    "planner_api.delete_account",
                }
                and g.user.tier == "pending"
            ):
                abort(403, gettext("Choose an account plan to continue."))
            if request.endpoint == "planner_api.generate_drill_draft" or (
                request.endpoint == "planner_api.drill_generation_status"
                and request.method in {"GET", "HEAD"}
            ):
                if not g.user.can_generate_drills:
                    abort(403, gettext("AI tools require Full Access or a Power User account."))
            elif request.path.startswith("/api/admin/") and g.user.role != "poweruser":
                abort(403, gettext("Poweruser access is required."))

    @api.after_request
    def prevent_caching(response):
        response.cache_control.no_store = True
        return response

    def session_response(token: str | None, body: dict | None = None) -> Response:
        response = jsonify(body) if body is not None else make_response("", 204)
        options = {
            "path": "/",
            "httponly": True,
            "samesite": "Strict",
            "secure": current_app.config["SESSION_COOKIE_SECURE"] or request.is_secure,
        }
        if token:
            response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_AGE, **options)
        else:
            response.delete_cookie(SESSION_COOKIE, **options)
        return response

    def credential_payload(action=None):
        if not limiter.allow(request.remote_addr or ""):
            abort(429, gettext("Too many attempts. Try again in a minute."))
        request.max_content_length = 4096
        return verified_payload(action)

    def verified_payload(action):
        data = request.get_json()
        if action and turnstile.site_key:
            token = data.pop("turnstile_token", None) if isinstance(data, dict) else None
            if action != "login" or limiter.login_failures(request.remote_addr or "") >= 3:
                try:
                    verified = turnstile.verify(token, action)
                except ConnectionError:
                    abort(503, gettext("Verification unavailable. Please try again later."))
                if not verified:
                    abort(403, gettext("Complete the security check and try again."))
        return data

    @api.post("/content-reports")
    def report_content():
        if not report_limiter.allow(request.remote_addr or ""):
            abort(429, gettext("Too many reports. Please try again in ten minutes."))
        request.max_content_length = 16384
        data = ReportInput.model_validate(verified_payload("content_report"))
        moderation.report(data, accounts.get_user(session_token()))
        return "", 204

    @api.route("/admin/moderation/review-now", methods=["GET", "POST"])
    def review_now():
        if not g.user.lifetime_access:
            abort(403)
        start = request.method == "POST"
        result = manual_review(moderation.sessions, start=start)
        if start and result["state"] == "paused":
            abort(409, gettext("Resume AI review first."))
        return jsonify(result), 202 if start else 200

    @api.put("/admin/moderation/schedule")
    def review_schedule():
        if not g.user.lifetime_access:
            abort(403)
        request.max_content_length = 1024
        configure_review(moderation.sessions, ReviewSettings.model_validate(request.get_json()))
        return "", 204

    @api.post("/admin/moderation")
    def moderate_content():
        if not g.user.lifetime_access:
            abort(403)
        request.max_content_length = 16384
        result = moderation.act(g.user, Decision.model_validate(request.get_json()))
        if result is not None:
            return jsonify(result)
        return "", 204

    @api.get("/notifications")
    def notifications():
        return jsonify(inbox(moderation.sessions, g.user.id, request.args))

    @api.get("/admin/notifications")
    def notification_tracking():
        if not g.user.lifetime_access:
            abort(403)
        return jsonify(inbox(moderation.sessions, g.user.id, request.args, admin=True))

    @api.post("/admin/notifications/<int:nid>/retry")
    def retry_notification(nid):
        if not g.user.lifetime_access:
            abort(403)
        with moderation.sessions.begin() as session:
            result = session.execute(
                update(Notification)
                .where(
                    Notification.id == nid,
                    Notification.mail == "failed",
                    Notification.event != "expiry",
                )
                .values(mail="queued", scheduled=int(time.time()))
            )
            if not result.rowcount:
                abort(409)
        return "", 204

    @api.post("/notifications/read")
    @api.post("/notifications/<int:nid>/read")
    def mark_notifications(nid=None):
        query = update(Notification).where(
            Notification.user_id == g.user.id, Notification.read_at.is_(None)
        )
        if nid is not None:
            query = query.where(Notification.id == nid)
        with moderation.sessions.begin() as session:
            session.execute(query.values(read_at=int(time.time())))
        return "", 204

    @api.post("/notices/<int:event_id>/acknowledge")
    def acknowledge_notice(event_id):
        moderation.acknowledge(g.user.public_id, event_id)
        return "", 204

    @api.post("/security-reports")
    def report_security():
        if not report_limiter.allow(request.remote_addr or ""):
            abort(429, gettext("Too many reports. Please try again in ten minutes."))
        request.max_content_length = 49152
        reports.submit(Submission.model_validate(verified_payload("security_report")))
        return "", 204

    @api.put("/admin/security-reports/<uuid:report_id>")
    def review_security(report_id):
        if not g.user.lifetime_access:
            abort(403)
        request.max_content_length = 32768
        changes = Review.model_validate(request.get_json())
        if not reports.review(report_id, changes):
            abort(409, gettext("This report has changed. Reload the page before saving."))
        return "", 204

    @api.get("/account")
    def account():
        return jsonify(user=g.user.public_payload() if g.user else None)

    @api.delete("/account")
    def delete_account():
        details = AccountDeletion.model_validate(credential_payload())
        accounts.delete_own_account(g.user.id, details.password)
        return session_response(None)

    @api.put("/account/email")
    def update_email():
        changes = EmailUpdate.model_validate(credential_payload())
        confirmations.start_change(g.user.id, changes, language_tag())
        return "", 202

    @api.put("/account/password")
    def change_password():
        changes = PasswordChange.model_validate(credential_payload())
        return session_response(accounts.change_password(g.user.id, changes))

    @api.put("/account/tier")
    def select_tier():
        request.max_content_length = 4096
        choice = TierSelection.model_validate(request.get_json())
        if choice.tier == "full":
            if choice.promo_code is None:
                abort(400, gettext("Enter a promotion code to select Full Access."))
            promotions.redeem(g.user.id, choice.promo_code)
            return "", 204
        if g.user.role == "poweruser":
            abort(403, gettext("Manage poweruser subscriptions in Administration."))
        if not accounts.select_free_tier(g.user.id, allow_downgrade=choice.confirm_downgrade):
            abort(409, gettext("Confirm that you want to switch from Full Access to Free."))
        return "", 204

    @api.post("/account/promotion/preview")
    def preview_promotion():
        request.max_content_length = 4096
        try:
            code = PromotionPreview.model_validate(request.get_json()).code
        except ValidationError:
            raise PromotionUnavailable(
                gettext("This promotion code is invalid or no longer available for your account.")
            ) from None
        return jsonify(duration_days=promotions.preview(g.user.id, code))

    @api.post("/register")
    def register():
        try:
            details = Registration.model_validate(credential_payload("register"))
        except ValidationError as error:
            if any(item["type"] == "password_policy" for item in error.errors()):
                raise
            abort(
                400,
                gettext(
                    "Use a username of 3–32 letters, numbers, dots, underscores or hyphens "
                    "and a valid email address. "
                )
                + gettext(PASSWORD_REQUIREMENTS),
            )
        confirmations.start_registration(details, language_tag())
        return "", 202

    @api.post("/confirm-email")
    def confirm_email():
        details = ConfirmEmail.model_validate(credential_payload())
        new_user, return_to = confirmations.confirm(details)
        if new_user is None:
            return jsonify(registered=False)
        token = accounts.start_session(new_user, session_token())
        user = accounts.get_user(token)
        return session_response(
            token,
            {"registered": True, "return_to": return_to, "tier": user.tier if user else "pending"},
        )

    @api.post("/forgot-password")
    def forgot_password():
        details = ForgotPassword.model_validate(credential_payload("forgot_password"))
        resets.request(details.email, language_tag())
        return "", 202

    @api.post("/reset-password")
    def reset_password():
        details = ResetPassword.model_validate(credential_payload())
        resets.reset(details)
        return session_response(None)

    @api.post("/login")
    def login():
        try:
            user = accounts.authenticate(Login.model_validate(credential_payload("login")))
        except ValidationError:
            user = None
        token = (
            accounts.start_session(user.id, session_token(), user.password_hash) if user else None
        )
        if token is None:
            if (
                turnstile.site_key
                and limiter.login_failures(request.remote_addr or "", record=True) >= 3
            ):
                return jsonify(
                    error=gettext("Incorrect username, email, or password."), code="turnstile"
                ), 401
            abort(401, gettext("Incorrect username, email, or password."))
        return session_response(token)

    @api.post("/logout")
    def logout():
        accounts.end_session(session_token())
        return session_response(None)

    @api.get("/admin/users")
    def list_users():
        library_counts = library.counts_by_owner()
        group_counts = groups.counts_by_participant()
        users = []
        for user in accounts.list_users():
            if user.username.casefold() == "admin":
                continue
            counts = library_counts.get(user.id, {})
            users.append(
                {
                    **admin_account_payload(user),
                    "counts": {
                        "drills": counts.get("drills", 0),
                        "plans": counts.get("plans", 0),
                        "groups": group_counts.get(user.id, 0),
                    },
                }
            )
        return jsonify(users=users)

    def admin_account_payload(user):
        days = (
            (user.expires_on - subscription_today()).days if user.expires_on is not None else None
        )
        return {**user.public_payload(), "days_until_expiration": days}

    @api.get("/admin/workers/health")
    def platform_workers_health():
        return jsonify(worker_health.read())

    @api.get("/admin/system/health")
    def platform_system_health():
        health = system_health.read()
        health["drill_generation"] = (
            drill_generator.status()
            if health["database"]["status"] == "healthy"
            else {"state": "unknown"}
        )
        return jsonify(health)

    @api.get("/admin/email-failures")
    def failed_emails():
        return jsonify(emails=failures.list(include_security=g.user.lifetime_access))

    @api.post("/admin/email-failures/<uuid:email_id>/retry")
    def retry_failed_email(email_id):
        from .subscription_worker import retry_subscription

        handlers = {
            "confirmation": confirmations.retry_delivery,
            "password_reset": resets.retry_delivery,
            "subscription": lambda *args: retry_subscription(failures.sessions, *args),
        }
        if g.user.lifetime_access:
            handlers["security_report"] = reports.retry_delivery
        failures.retry(str(email_id), email_tasks, handlers)
        return "", 202

    @api.route("/admin/drills/generation-status", methods=["GET", "DELETE"])
    def drill_generation_status():
        if request.method == "DELETE":
            if not g.user.lifetime_access:
                abort(403, gettext("Administrator access is required."))
            drill_generator.reset_quota()
        return jsonify(drill_generator.status())

    @api.post("/admin/drills/generate")
    def generate_drill_draft():
        image = None
        if request.mimetype == "multipart/form-data":
            request.max_content_length = MAX_IMAGE_BYTES + 256 * 1024
            fields = request.form.to_dict()
            if "draft" in fields:
                fields["draft"] = json.loads(fields["draft"])
            details = DrillGenerationRequest.model_validate(fields)
            upload = request.files.get("image")
            if upload:
                data = upload.read(MAX_IMAGE_BYTES + 1)
                if len(data) > MAX_IMAGE_BYTES:
                    abort(413, gettext("The reference image must be 8 MB or smaller."))
                media_type = image_media_type(data)
                if media_type is None:
                    abort(400, gettext("Choose a PNG, JPEG or WebP reference image."))
                image = (media_type, data)
        else:
            request.max_content_length = 256 * 1024
            details = DrillGenerationRequest.model_validate(request.get_json())
        if (
            details.scope != "translate"
            and details.draft is not None
            and not details.prompt
            and (image is None or details.scope == "description")
        ):
            abort(400, gettext("Describe what you want to change."))
        if image and details.scope == "translate":
            abort(400)
        if image is None and details.draft is None and len(details.prompt) < 8:
            abort(
                400, gettext("Upload an image or describe the drill in at least eight characters.")
            )
        try:
            draft = drill_generator.generate(
                details, details.language or language_tag(), sharing.public_platform_drills, image
            )
        except GenerationPaused as error:
            if error.reason == "rate_limit":
                seconds = drill_generator.status().get("retry_after", 1)
                return (
                    jsonify(
                        error=gettext("AI generation has reached a temporary rate limit."),
                        code="rate_limit",
                        retry_after=seconds,
                    ),
                    429,
                    {"Retry-After": str(seconds)},
                )
            if error.reason == "quota":
                return jsonify(
                    error=gettext(
                        "AI generation is paused. Check your OpenAI credits or spending limit."
                    ),
                    code="quota",
                ), 503
            if error.reason == "busy":
                abort(503, gettext("A drill is already being generated. Try again shortly."))
            abort(503, gettext("AI drill generation is not configured."))
        except DrillGenerationError:
            abort(502, gettext("Could not generate the drill. Try again."))
        return jsonify(drill=draft)

    @api.route("/admin/promotions", methods=["GET", "POST"])
    def promotion_codes():
        if request.method == "GET":
            return jsonify(promotions=promotions.list())
        request.max_content_length = 4096
        return jsonify(
            code=promotions.create(PromotionCreate.model_validate(request.get_json()))
        ), 201

    @api.route("/admin/promotions/<code>", methods=["PUT", "DELETE"])
    def update_promotion(code):
        if request.method == "DELETE":
            promotions.delete(code)
            return "", 204
        request.max_content_length = 4096
        promotions.update(code, PromotionSettings.model_validate(request.get_json()))
        return "", 204

    @api.put("/admin/plan-limits")
    def update_plan_limits():
        request.max_content_length = 4096
        library.set_free_limits(FreePlanLimitUpdate.model_validate(request.get_json()))
        return "", 204

    @api.put("/admin/subscription-expiration")
    def update_own_subscription_expiration():
        request.max_content_length = 4096
        changes = SubscriptionExpiration.model_validate(request.get_json())
        accounts.set_own_subscription_expiration(g.user.id, changes.expires_on)
        return "", 204

    @api.put("/admin/users/<uuid:user_id>")
    def update_user(user_id):
        request.max_content_length = 4096
        changes = AccountUpdate.model_validate(request.get_json())
        updated = accounts.update_user(g.user.id, accounts.internal_id(user_id), changes)
        return jsonify(user=admin_account_payload(updated))

    @api.delete("/admin/users/<uuid:user_id>")
    def delete_user(user_id):
        accounts.delete_user(g.user.id, accounts.internal_id(user_id))
        return "", 204

    @api.get("/library")
    def read_library():
        return jsonify(library.read(g.user.id))

    @api.post("/library/import")
    def import_library():
        library.import_legacy(g.user.id, LibraryImport.model_validate(request.get_json()))
        return "", 204

    @api.route("/drills/<uuid:drill_id>/shares", methods=["GET", "POST"])
    def drill_shares(drill_id):
        if request.method == "POST":
            request.max_content_length = 4096
            details = PlanShareRequest.model_validate(request.get_json())
            sharing.share(g.user.id, str(drill_id), details.username, kind="drills")
            return "", 204
        return jsonify(recipients=sharing.recipients(g.user.id, str(drill_id), kind="drills"))

    @api.delete("/drills/<uuid:drill_id>/shares/<uuid:recipient_id>")
    def revoke_drill_share(drill_id, recipient_id):
        sharing.revoke(g.user.id, str(drill_id), accounts.internal_id(recipient_id), kind="drills")
        return "", 204

    @api.get("/shared-drills")
    def shared_drills():
        return jsonify(drills=sharing.incoming(g.user.id, kind="drills"))

    @api.delete("/shared-drills/<uuid:owner_id>/<uuid:drill_id>")
    def leave_shared_drill(owner_id, drill_id):
        sharing.revoke(accounts.internal_id(owner_id), str(drill_id), g.user.id, kind="drills")
        return "", 204

    @api.get("/plans/<uuid:plan_id>/shares")
    def plan_recipients(plan_id):
        return jsonify(recipients=sharing.recipients(g.user.id, str(plan_id)))

    @api.post("/plans/<uuid:plan_id>/shares")
    def share_plan(plan_id):
        request.max_content_length = 4096
        details = PlanShareRequest.model_validate(request.get_json())
        sharing.share(g.user.id, str(plan_id), details.username)
        return "", 204

    @api.delete("/plans/<uuid:plan_id>/shares/<uuid:recipient_id>")
    def revoke_plan_share(plan_id, recipient_id):
        sharing.revoke(g.user.id, str(plan_id), accounts.internal_id(recipient_id))
        return "", 204

    @api.get("/plans/<uuid:plan_id>/link")
    def read_plan_link(plan_id):
        return jsonify(token=sharing.get_link(g.user.id, str(plan_id)))

    @api.put("/plans/<uuid:plan_id>/link")
    def create_plan_link(plan_id):
        return jsonify(token=sharing.create_link(g.user.id, str(plan_id)))

    @api.delete("/plans/<uuid:plan_id>/link")
    def disable_plan_link(plan_id):
        sharing.disable_link(g.user.id, str(plan_id))
        return "", 204

    @api.route("/drills/<uuid:drill_id>/link", methods=["GET", "PUT", "DELETE"])
    def drill_link(drill_id):
        owner_id = g.user.id
        drill_id = str(drill_id)
        if request.method == "DELETE":
            sharing.disable_drill_link(owner_id, drill_id)
            return "", 204
        if request.method == "PUT":
            return jsonify(token=sharing.create_drill_link(owner_id, drill_id))
        return jsonify(token=sharing.get_drill_link(owner_id, drill_id))

    @api.route("/drills/<uuid:drill_id>/platform", methods=["GET", "POST"])
    def platform_drill_submission(drill_id):
        if request.method == "GET":
            return jsonify(status=library.platform_status(g.user.id, str(drill_id)))
        return jsonify(status=library.submit_platform_drill(g.user.id, str(drill_id)))

    @api.post("/admin/platform-drills/<uuid:owner_id>/<uuid:drill_id>/review")
    def review_platform_drill(owner_id, drill_id):
        request.max_content_length = 4096
        review = PlatformDrillReview.model_validate(request.get_json())
        library.review_platform_submission(
            accounts.internal_id(owner_id), str(drill_id), review.revision, review.approve
        )
        return "", 204

    @api.put("/admin/platform-drills/<uuid:owner_id>/<uuid:drill_id>")
    def edit_platform_drill(owner_id, drill_id):
        edit = PlatformDrillEdit.model_validate(request.get_json())
        revision = library.update_platform_submission(
            accounts.internal_id(owner_id),
            str(drill_id),
            edit.revision,
            edit.drill,
        )
        return jsonify(revision=revision)

    @api.put("/admin/published-drills/<uuid:owner_id>/<uuid:drill_id>")
    def edit_published_drill(owner_id, drill_id):
        if not g.user.lifetime_access:
            abort(403, gettext("Administrator access is required."))
        edit = PublishedDrillEdit.model_validate(request.get_json())
        revision = library.update_published_drill(
            owner_id, str(drill_id), edit.revision, edit.drill
        )
        return jsonify(revision=revision)

    @api.get("/platform-drills/<uuid:owner_id>/<uuid:drill_id>/link")
    def platform_drill_link(owner_id, drill_id):
        return jsonify(token=library.platform_link(owner_id, str(drill_id)))

    @api.delete("/admin/platform-drills/<uuid:owner_id>/<uuid:drill_id>")
    def remove_published_platform_drill(owner_id, drill_id):
        library.remove_published_platform_drill(owner_id, str(drill_id))
        return "", 204

    @api.post("/platform-drills/<uuid:owner_id>/<uuid:drill_id>/copy")
    def copy_platform_drill(owner_id, drill_id):
        request.max_content_length = 4096
        details = PlanCopyRequest.model_validate(request.get_json())
        return jsonify(
            id=library.copy_platform_drill(g.user.id, owner_id, str(drill_id), str(details.id))
        ), 201

    @api.post("/shared-plans/preview")
    def preview_plan_link():
        request.max_content_length = 4096
        preview = PlanLinkPreview.model_validate(request.get_json())
        return jsonify(
            sharing.preview_link(
                preview.token,
                str(preview.drill_id) if preview.drill_id else None,
                include_plan=preview.include_plan,
            )
        )

    @api.post("/shared-plans/claim")
    def claim_plan_link():
        request.max_content_length = 4096
        claim = PlanLinkClaim.model_validate(request.get_json())
        sharing.claim_link(g.user.id, claim.token)
        return "", 204

    @api.get("/shared-plans")
    def shared_plans():
        return jsonify(plans=sharing.incoming(g.user.id))

    @api.get("/shared-plans/<uuid:owner_id>/<uuid:plan_id>/link")
    def read_received_plan_link(owner_id, plan_id):
        return jsonify(
            token=sharing.received_link(g.user.id, accounts.internal_id(owner_id), str(plan_id))
        )

    @api.delete("/shared-plans/<uuid:owner_id>/<uuid:plan_id>")
    def leave_shared_plan(owner_id, plan_id):
        sharing.revoke(accounts.internal_id(owner_id), str(plan_id), g.user.id)
        return "", 204

    @api.post("/shared-plans/<uuid:owner_id>/<uuid:plan_id>/copy")
    def copy_shared_plan(owner_id, plan_id):
        request.max_content_length = 4096
        details = PlanCopyRequest.model_validate(request.get_json())
        return jsonify(
            plan_id=sharing.copy(
                g.user.id, accounts.internal_id(owner_id), str(plan_id), str(details.id)
            )
        ), 201

    @api.route("/<collection>/<record_id>", methods=["PUT", "DELETE"])
    def write_library(collection: str, record_id: str):
        model = MODELS.get(collection)
        if model is None or not valid_id(record_id):
            abort(404, gettext("Unknown record."))
        payload = model.model_validate(request.get_json()) if request.method == "PUT" else None
        body = library.write(g.user.id, collection, record_id, payload)
        if collection == "plans" and body is not None:
            return Response(body, mimetype="application/json")
        return "", 204

    return api
