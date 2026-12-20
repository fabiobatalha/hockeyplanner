import json
import os
import re
import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import UUID, uuid4

from hockeyplanner import Accounts, create_app, open_database
from hockeyplanner.database import LibraryRecord, PlatformDrill, UserPublicIdentity
from hockeyplanner.email_tasks import EmailTasks
from hockeyplanner.library import Library
from hockeyplanner.models import Credentials

PASSWORD = "Strong!Password"


class ApplicationTestCase(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch.dict(os.environ, {"HOCKEYPLANNER_PUBLIC_URL": "https://hockeyplanner.ca"})
        )
        self.database = Path(directory) / "planner.sqlite3"
        self.sessions = open_database(self.database)
        self.addCleanup(self.sessions.kw["bind"].dispose)
        self.email_tasks = EmailTasks()
        self.addCleanup(self.email_tasks.executor.shutdown)

    def create_app(self, **options):
        with (
            patch("hockeyplanner.open_database", return_value=self.sessions),
            patch("hockeyplanner.EmailTasks", return_value=self.email_tasks),
        ):
            app = create_app(self.database, **options)
        app.testing = True
        return app

    def account(self, username):
        return Accounts(self.sessions).create(
            Credentials(username=username, password=PASSWORD),
            email=f"{username}@example.com",
        )

    def sign_in(self, client, identifier):
        response = client.post("/api/login", json={"identifier": identifier, "password": PASSWORD})
        self.assert_status(response, 204)

    def assert_status(self, response, expected):
        self.assertEqual(response.status_code, expected, response.get_data(as_text=True))


class PageAndAccountTests(ApplicationTestCase):
    def test_ai_bilingual_descriptions_and_translation(self):
        from io import BytesIO

        from hockeyplanner.drill_generation import INSTRUCTIONS

        self.account("admin")
        client = self.create_app().test_client()
        self.sign_in(client, "admin")
        path = "/api/admin/drills/generate"
        source = {
            "title": "Sortie",
            "description": "**Étape 1**\n\nPasser.",
            "layout": "half",
            "items": [{"type": "cone", "x": 30, "y": 40}],
        }
        english = {"title": "Breakout", "description": "**Step 1**\n\nPass."}
        french = {k: source[k] for k in ("title", "description")}

        def response(data):
            part = {"type": "output_text", "text": json.dumps(data)}
            message = {"type": "message", "content": [part]}
            return BytesIO(json.dumps({"status": "completed", "output": [message]}).encode())

        with (
            patch.dict(os.environ, {"HOCKEYPLANNER_OPENAI_API_KEY": "test-key"}),
            patch("hockeyplanner.drill_generation.urlopen") as provider,
        ):
            for code, target, current, translated in (
                ("fr", "en", source, english),
                ("en", "fr", source | english, french),
            ):
                provider.return_value = response(translated)
                body = {"scope": "translate", "language": code, "draft": current}
                result = client.post(path, json=body)
                self.assert_status(result, 200)
                sent = json.loads(json.loads(provider.call_args.args[0].data)["input"])
                self.assertEqual(
                    set(sent), {"source_language", "target_language", "title", "description"}
                )
                self.assertEqual(sent["target_language"], target)
                self.assertEqual(sent["description"], current["description"])
                self.assertEqual(
                    result.json["drill"],
                    current | {"translation": translated | {"language": target}},
                )
            for scope, output in (
                ("description", {"description": "Passer vite."}),
                ("all", source),
            ):
                provider.return_value = response(output | {"translation": english})
                body = {
                    "prompt": "Décrire les passes",
                    "language": "fr",
                    "bilingual": True,
                    "scope": scope,
                    "draft": source,
                }
                result = client.post(path, json=body)
                self.assert_status(result, 200)
                self.assertEqual(result.json["drill"]["translation"], english | {"language": "en"})
                self.assertEqual(result.json["drill"]["items"], source["items"])
                self.assertEqual(result.json["drill"]["description"], output["description"])
                request_data = json.loads(provider.call_args.args[0].data)
                self.assertIn(INSTRUCTIONS["Descriptions"], request_data["instructions"])
                schema = request_data["text"]["format"]["schema"]
                self.assertIn("translation", schema["required"])
            provider.return_value = response({"description": " ", "title": "Breakout"})
            body = {"scope": "translate", "language": "fr", "draft": source}
            self.assert_status(client.post(path, json=body), 502)
            provider.reset_mock()
            body["draft"] = source | {"description": "  "}
            self.assert_status(client.post(path, json=body), 400)
            provider.assert_not_called()
            self.assertEqual(client.get("/api/library").json["drills"], [])

    def test_full_access_includes_ai_without_admin_permissions(self):
        from datetime import timedelta

        from hockeyplanner.database import subscription_today

        self.account("admin")
        self.account("coach")
        app = self.create_app()
        admin, coach = app.test_client(), app.test_client()
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        account = "/api/admin/users/" + coach.get("/api/account").json["user"]["id"]
        generate = "/api/admin/drills/generate"
        status = "/api/admin/drills/generation-status"
        prompt = {"prompt": "Half-ice practice drill"}
        free, full = coach.get("/membership").text.split(
            'class="card membership-option membership-full"'
        )
        self.assertNotIn("Generate drill diagrams", free)
        self.assertIn("Generate drill diagrams", full)
        self.assertIn("Translate drill descriptions", full)
        french = coach.get("/membership", headers={"Accept-Language": "fr-CA"})
        self.assertIn("Générer des schémas", french.text)
        self.assertIn("Traduire les descriptions", french.text)
        with (
            patch.dict(os.environ, {"HOCKEYPLANNER_OPENAI_API_KEY": "test-key"}),
            patch(
                "hockeyplanner.drill_generation.generate_drill",
                return_value={"title": "Passing", "description": "", "items": []},
            ) as ai,
        ):
            for days in (0, -1):
                expiration = subscription_today() + timedelta(days=days)
                changes = {
                    "role": "user",
                    "enabled": True,
                    "tier": "full",
                    "expires_on": expiration.isoformat(),
                }
                self.assert_status(admin.put(account, json=changes), 200)
                expected = 200 if days == 0 else 403
                self.assert_status(coach.get(status), expected)
                self.assert_status(coach.post(generate, json=prompt), expected)
                self.assertEqual(b'id="ai-drill-prompt"' in coach.get("/editor").data, days == 0)
                self.assert_status(coach.delete(status), 403)
                self.assert_status(coach.get("/api/admin/users"), 403)
            ai.assert_called_once()

    def test_ai_drill_generation_allows_editorial_and_returns_an_unsaved_draft(self):
        from base64 import b64decode
        from io import BytesIO

        self.account("admin")
        self.account("coach")
        app = self.create_app()
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        coach_id = coach.get("/api/account").json["user"]["id"]
        path = "/api/admin/drills/generate"
        prompt = {"prompt": "U11 left goal and curved passing drill"}
        self.assert_status(guest.post(path, json=prompt), 401)
        self.assert_status(coach.post(path, json=prompt), 403)
        self.assertNotIn(b'id="open-ai-drill"', coach.get("/editor").data)
        status = "/api/admin/drills/generation-status"
        self.assert_status(coach.get(status), 403)
        self.assert_status(
            admin.put(f"/api/admin/users/{coach_id}", json={"role": "editorial", "enabled": True}),
            200,
        )
        self.assertIn(b'id="open-ai-drill"', coach.get("/editor").data)
        self.assertIn(b'id="open-ai-drill"', admin.get("/editor").data)
        with patch.dict(os.environ, {"HOCKEYPLANNER_OPENAI_API_KEY": ""}):
            self.assert_status(admin.post(path, json=prompt), 503)

        for title, public in (("Public passing example", True), ("Private passing notes", False)):
            drill_id = str(uuid4())
            drill_path = f"/api/drills/{drill_id}"
            self.assert_status(
                admin.put(
                    drill_path,
                    json={
                        "id": drill_id,
                        "title": title,
                        "description": "## Setup",
                        "layout": "half",
                        "items": [],
                    },
                ),
                204,
            )
            if public:
                self.assert_status(admin.post(drill_path + "/platform"), 200)
                (submission,) = Library(self.sessions).platform_submissions()
                review = (
                    f"/api/admin/platform-drills/{submission['ownerId']}/"
                    f"{submission['drill']['id']}/review"
                )
                self.assert_status(
                    admin.post(review, json={"revision": submission["revision"], "approve": True}),
                    204,
                )

        draft = {
            "title": "Passing warmup",
            "description": "## Setup\n\nPlace one cone near the net.",
            "layout": "half",
            "min_level": 11,
            "max_level": 11,
            "items": [
                {"type": "goal", "x": 93, "y": 230, "rotation": -90, "bendX": None},
                {
                    "type": "pass",
                    "x": 210,
                    "y": 190,
                    "endX": 160,
                    "endY": 260,
                    "path": [{"x": 210, "y": 190}, {"x": 195, "y": 235}, {"x": 160, "y": 260}],
                },
            ],
        }

        def provider_result():
            return BytesIO(
                json.dumps(
                    {
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(draft)}],
                            }
                        ],
                    }
                ).encode()
            )

        with (
            patch.dict(os.environ, {"HOCKEYPLANNER_OPENAI_API_KEY": "test-key"}),
            patch(
                "hockeyplanner.drill_generation.urlopen",
                side_effect=lambda *a, **kw: provider_result(),
            ) as provider,
        ):
            self.assertIn(b'id="ai-drill-prompt"', admin.get("/editor").data)
            self.assertIn(b'id="ai-drill-prompt"', coach.get("/editor").data)
            self.assertEqual(coach.get(status).json["state"], "available")
            result = coach.post(path, json=prompt)
            self.assert_status(result, 200)
            generated = result.json["drill"]
            self.assertEqual(generated["description"], draft["description"])
            self.assertEqual(generated["items"][0]["rotation"], -90)
            self.assertEqual(generated["items"][1]["path"], draft["items"][1]["path"])
            self.assertNotIn("id", generated)
            self.assertNotIn("bendX", generated["items"][0])
            request_data = json.loads(provider.call_args.args[0].data)
            self.assertTrue(request_data["text"]["format"]["strict"])
            self.assertFalse(request_data["store"])
            examples = json.loads(request_data["input"])["public_examples"]
            self.assertEqual([example["title"] for example in examples], ["Public passing example"])
            self.assertEqual(len(admin.get("/api/library").json["drills"]), 2)

            png = (
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42"
                "mP8/x8AAwMCAO+aN3sAAAAASUVORK5CYII="
            )
            result = admin.post(path, data={"image": (BytesIO(b64decode(png)), "diagram.png")})
            self.assert_status(result, 200)
            request_data = json.loads(provider.call_args.args[0].data)
            text, image = request_data["input"][0]["content"]
            self.assertEqual(json.loads(text["text"])["request"], "")
            self.assertEqual(
                image,
                {
                    "type": "input_image",
                    "detail": "high",
                    "image_url": f"data:image/png;base64,{png}",
                },
            )
            result = admin.post(
                path,
                data={
                    "image": (BytesIO(b64decode(png)), "diagram.png"),
                    "prompt": "Add passing cues",
                },
            )
            self.assert_status(result, 200)
            text = json.loads(provider.call_args.args[0].data)["input"][0]["content"][0]["text"]
            self.assertEqual(json.loads(text)["request"], "Add passing cues")
            self.assert_status(
                admin.post(path, data={"image": (BytesIO(b"wrong"), "diagram.png")}), 400
            )
            self.assert_status(admin.post(path, json={"prompt": "short"}), 400)
            self.assertEqual(provider.call_count, 3)
            edited = {
                **generated,
                "description": "My revised setup",
                "items": [
                    {**generated["items"][0], "rotation": -75},
                    generated["items"][1],
                ],
            }
            result = admin.post(path, json={"draft": edited, "prompt": "Add a coaching cue."})
            self.assert_status(result, 200)
            sent = json.loads(json.loads(provider.call_args.args[0].data)["input"])
            self.assertEqual(sent["current_draft"], edited)

            updated_description = "My revised setup\n\n## Key points\n\nKeep your head up."
            provider.side_effect = None
            provider.return_value = BytesIO(
                json.dumps(
                    {
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": json.dumps(
                                            {
                                                "description": updated_description,
                                            }
                                        ),
                                    }
                                ],
                            }
                        ],
                    }
                ).encode()
            )
            result = admin.post(
                path,
                data={
                    "image": (BytesIO(b64decode(png)), "diagram.png"),
                    "prompt": "Add a coaching cue.",
                    "draft": json.dumps(edited),
                    "scope": "description",
                },
            )
            self.assert_status(result, 200)
            self.assertEqual(result.json["drill"], {**edited, "description": updated_description})
            request_data = json.loads(provider.call_args.args[0].data)
            self.assertEqual(request_data["text"]["format"]["schema"]["required"], ["description"])
            self.assertEqual(
                json.loads(request_data["input"][0]["content"][0]["text"])["current_draft"], edited
            )
            provider.side_effect = lambda *args, **kwargs: provider_result()
            draft["items"][0]["x"] = 999
            self.assert_status(admin.post(path, json=prompt), 502)

    def test_ai_generation_pauses_for_provider_rate_limits_and_quota(self):
        from email.message import Message
        from io import BytesIO
        from urllib.error import HTTPError

        self.account("admin")
        self.account("coach")
        app = self.create_app()
        admin, coach = app.test_client(), app.test_client()
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        path = "/api/admin/drills/generate"
        status = "/api/admin/drills/generation-status"
        prompt = {"prompt": "Half-ice passing drill"}

        def provider_error(code, retry_after=None):
            headers = Message()
            if retry_after is not None:
                headers["Retry-After"] = retry_after
            return HTTPError(
                "https://api.openai.com/v1/responses",
                429,
                "Too Many Requests",
                headers,
                BytesIO(json.dumps({"error": {"code": code}}).encode()),
            )

        with (
            patch.dict(os.environ, {"HOCKEYPLANNER_OPENAI_API_KEY": "test-key"}),
            patch("hockeyplanner.drill_generation.urlopen") as provider,
            patch("hockeyplanner.drill_generation.time", return_value=1000) as now,
        ):
            provider.side_effect = provider_error("rate_limit_exceeded", "20")
            result = admin.post(path, json=prompt)
            self.assert_status(result, 429)
            self.assertEqual(result.headers["Retry-After"], "20")
            self.assertEqual(admin.get(status).json, {"state": "rate_limit", "retry_after": 20})
            self.assertEqual(admin.delete(status).json["state"], "rate_limit")
            self.assert_status(admin.post(path, json=prompt), 429)
            self.assertEqual(provider.call_count, 1)

            now.return_value = 1020
            self.assertEqual(admin.get(status).json["state"], "available")
            provider.side_effect = provider_error("credit_balance_exhausted", "5")
            result = admin.post(path, json=prompt)
            self.assert_status(result, 503)
            self.assertEqual(result.json["code"], "quota")
            now.return_value = 1100
            self.assertEqual(
                admin.get("/api/admin/system/health").json["drill_generation"]["state"], "quota"
            )
            coach_id = coach.get("/api/account").json["user"]["id"]
            self.assert_status(
                admin.put(
                    f"/api/admin/users/{coach_id}", json={"role": "editorial", "enabled": True}
                ),
                200,
            )
            self.assert_status(coach.get("/api/admin/system/health"), 403)
            self.assert_status(coach.get("/admin/integrations"), 403)
            self.assert_status(coach.get("/admin/system"), 403)
            self.assertIn(b'id="ai-health-resume"', admin.get("/admin/integrations").data)
            self.assertEqual(admin.post(path, json=prompt).json["code"], "quota")
            self.assertEqual(provider.call_count, 2)
            self.assertEqual(coach.get(status).json["state"], "quota")
            self.assert_status(coach.delete(status), 403)
            self.assertEqual(admin.delete(status).json["state"], "available")

    def test_practice_stations_can_touch_but_cannot_overlap(self):
        self.account("coach")
        client = self.create_app().test_client()
        self.sign_in(client, "coach")
        station = {"type": "station", "x": 50, "y": 60, "width": 100, "height": 100, "hue": 10}
        drill = {
            "id": str(uuid4()),
            "title": "Stations",
            "description": "",
            "items": [station, station | {"x": 150, "hue": 140}],
        }
        path = f"/api/drills/{drill['id']}"
        self.assert_status(client.put(path, json=drill), 204)
        overlap = drill | {"items": [station, station | {"x": 149, "hue": 140}]}
        self.assert_status(client.put(path, json=overlap), 400)
        self.assertEqual(client.get("/api/library").json["drills"][0]["items"], drill["items"])

    def test_security_alert_retry_is_private_and_does_not_repeat_uncertain_delivery(self):
        from hockeyplanner.email_tasks import EmailDeliveryError, EmailNotSubmitted

        self.account("admin")
        self.account("coach")
        app = self.create_app()
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        coach_id = coach.get("/api/account").json["user"]["id"]
        self.assert_status(
            admin.put(f"/api/admin/users/{coach_id}", json={"role": "editorial", "enabled": True}),
            200,
        )
        path = "/api/admin/email-failures"
        data = {"category": "privacy", "description": "Private report details"}
        with (
            patch.object(
                self.email_tasks.executor, "submit", side_effect=lambda task, *args: task(*args)
            ),
            patch(
                "hockeyplanner.security_reports.send_email",
                side_effect=[EmailNotSubmitted("failed"), None, EmailDeliveryError("uncertain")],
            ) as send,
        ):
            self.assert_status(guest.post("/api/security-reports", json=data), 204)
            (entry,) = admin.get(path).json["emails"]
            self.assertEqual(entry["kind"], "security_report")
            self.assertEqual(entry["state"], "failed")
            self.assert_status(coach.get(path), 403)
            retry = f"{path}/{entry['id']}/retry"
            self.assertNotEqual(coach.post(retry).status_code, 202)
            self.assertEqual(send.call_count, 1)
            self.assert_status(admin.post(retry), 202)
            self.assertEqual(admin.get(path).json["emails"], [])
            self.assertEqual(
                send.call_args.args[2].strip(), "https://hockeyplanner.ca/admin/security-reports"
            )
            self.assert_status(guest.post("/api/security-reports", json=data), 204)
            (entry,) = admin.get(path).json["emails"]
            self.assertEqual(entry["state"], "uncertain")
            self.assertNotEqual(admin.post(f"{path}/{entry['id']}/retry").status_code, 202)
            self.assertEqual(send.call_count, 3)
            self.assertNotIn(data["description"], str(send.call_args_list))

    def test_smtp_waits_thirty_seconds_and_retries_only_before_submission(self):
        from hockeyplanner.email_confirmation import send_email
        from hockeyplanner.email_tasks import EmailDeliveryError, EmailNotSubmitted

        with (
            patch(
                "hockeyplanner.email_confirmation.smtp_settings",
                return_value=("smtp.example.com", "admin@example.com", "starttls", 587),
            ),
            patch("hockeyplanner.email_confirmation.smtplib.SMTP") as smtp,
        ):
            smtp.side_effect = TimeoutError
            with self.assertRaises(EmailNotSubmitted):
                send_email("admin@example.com", "Notice", "Test")
            self.assertEqual(smtp.call_count, 3)
            for call in smtp.call_args_list:
                self.assertEqual(call.kwargs["timeout"], 30)
            smtp.reset_mock(side_effect=True)
            smtp.return_value.send_message.side_effect = TimeoutError
            with self.assertRaises(EmailDeliveryError) as failure:
                send_email("admin@example.com", "Notice", "Test")
            self.assertNotIsInstance(failure.exception, EmailNotSubmitted)
            self.assertEqual(smtp.call_count, 1)

    def test_admin_can_retry_definitively_failed_confirmation_without_storing_the_link(self):
        from hockeyplanner.email_tasks import EmailNotSubmitted

        self.account("admin")
        self.account("coach")
        sent = []

        def deliver(address, code, token):
            sent.append((address, code, token))
            if len(sent) == 1:
                raise EmailNotSubmitted("SMTP unavailable")

        app = self.create_app(send_confirmation=deliver)
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        path = "/api/admin/email-failures"
        with patch.object(
            self.email_tasks.executor, "submit", side_effect=lambda task, *args: task(*args)
        ):
            self.assert_status(
                guest.post(
                    "/api/register",
                    json={
                        "username": "newcoach",
                        "email": "newcoach@example.com",
                        "password": PASSWORD,
                    },
                ),
                202,
            )
            self.assert_status(coach.get(path), 403)
            (entry,) = admin.get(path).json["emails"]
            self.assertEqual(entry["state"], "failed")
            self.assertEqual(entry["address"], "newcoach@example.com")
            self.assertNotIn(sent[0][2], str(entry))
            retry = f"{path}/{entry['id']}/retry"
            self.assert_status(coach.post(retry), 403)
            self.assert_status(admin.post(retry), 202)
            self.assertEqual(admin.get(path).json["emails"], [])
            self.assertNotEqual(sent[0][2], sent[1][2])
            self.assert_status(
                guest.post("/api/confirm-email", json={"token": sent[1][2], "code": sent[1][1]}),
                200,
            )

    def test_group_members_collaborate_on_the_same_plan_and_outsiders_cannot(self):
        for username in ("admin", "owner", "member", "outsider"):
            self.account(username)
        app = self.create_app()
        owner, member, outsider, guest = (app.test_client() for _ in range(4))
        for client, username in ((owner, "owner"), (member, "member"), (outsider, "outsider")):
            self.sign_in(client, username)
        owner_id = owner.get("/api/account").json["user"]["id"]
        member_id = member.get("/api/account").json["user"]["id"]
        self.assert_status(guest.get("/api/groups"), 401)
        self.assert_status(owner.get("/groups"), 200)
        created = owner.post("/api/groups", json={"name": "Coaches"})
        self.assert_status(created, 201)
        group = f"/api/groups/{created.json['id']}"
        self.assert_status(owner.post(group + "/members", json={"username": "MEMBER"}), 204)
        self.assert_status(member.get(group), 404)
        self.assertEqual(member.get("/api/groups").json["groups"], [])
        self.assertIn(b'id="group-count">0</span>', member.get("/groups").data)
        self.assertEqual(member.get("/api/groups").json["invitations"][0]["name"], "Coaches")
        self.assertEqual(owner.get(group).json["pending"][0]["username"], "member")
        self.assert_status(outsider.post(group + "/invitation"), 404)
        self.assert_status(member.delete(group + "/invitation"), 204)
        self.assertEqual(owner.get(group).json["pending"], [])
        self.assert_status(owner.post(group + "/members", json={"username": "member"}), 204)
        self.assert_status(member.post(group + "/invitation"), 204)
        self.assertIn(b'id="group-count">1</span>', member.get("/groups").data)
        self.assertIn(b'id="group-count">1</span>', owner.get("/plans").data)
        self.assertEqual(member.get("/api/groups").json["invitations"], [])
        self.assert_status(member.get(group), 200)
        self.assert_status(outsider.get(group), 404)
        self.assert_status(member.post(group + "/members", json={"username": "outsider"}), 404)
        self.assert_status(member.delete(group), 404)

        plan = {
            "id": str(uuid4()),
            "name": "Tuesday",
            "activities": [
                {
                    "id": str(uuid4()),
                    "title": "Warmup",
                    "description": "",
                    "items": [],
                    "duration_minutes": 4,
                },
            ],
        }
        personal = f"/api/plans/{plan['id']}"
        self.assert_status(owner.put(personal, json=plan), 200)
        self.assert_status(member.put(group + "/plans/" + plan["id"]), 404)
        self.assert_status(owner.put(group + "/plans/" + plan["id"]), 204)
        shared = f"{group}/plans/{owner_id}/{plan['id']}"
        self.assert_status(outsider.get(shared), 404)
        opened = member.get(shared).json
        self.assertIsNone(opened["share_token"])
        self.assert_status(member.put(personal + "/link"), 404)
        link = owner.put(personal + "/link")
        self.assert_status(link, 200)
        self.assertEqual(member.get(shared).json["share_token"], link.json["token"])
        self.assert_status(outsider.get(shared), 404)
        edits = {"revision": opened["revision"], "plan": {**plan, "name": "Thursday"}}
        self.assert_status(outsider.put(shared, json=edits), 404)
        self.assert_status(member.put(shared, json=edits), 200)
        self.assertEqual(owner.get("/api/library").json["plans"][0]["name"], "Thursday")
        self.assertEqual(member.get("/api/library").json["plans"], [])
        drill = plan["activities"][0]
        self.assert_status(owner.put(f"/api/drills/{drill['id']}", json=drill), 204)
        self.assert_status(member.get("/api/admin/users"), 403)
        admin = app.test_client()
        self.sign_in(admin, "admin")
        users = admin.get("/api/admin/users")
        self.assert_status(users, 200)
        counts = {user["username"]: user["counts"] for user in users.json["users"]}
        self.assertEqual(
            counts,
            {
                "admin": {"drills": 0, "plans": 0, "groups": 0},
                "owner": {"drills": 1, "plans": 1, "groups": 1},
                "member": {"drills": 0, "plans": 0, "groups": 1},
                "outsider": {"drills": 0, "plans": 0, "groups": 0},
            },
        )
        self.assert_status(owner.put(personal, json=plan | {"revision": opened["revision"]}), 409)
        self.assert_status(member.put(shared, json=edits), 409)

        self.assert_status(member.delete(shared), 204)
        self.assert_status(member.get(shared), 404)
        self.assertEqual(owner.get("/api/library").json["plans"][0]["name"], "Thursday")
        self.assert_status(owner.put(group + "/plans/" + plan["id"]), 204)
        self.assert_status(owner.delete(group + "/members/" + member_id), 204)
        self.assert_status(member.get(shared), 404)
        self.assert_status(owner.delete(personal), 204)
        self.assertEqual(owner.get(group).json["plans"], [])
        self.assert_status(owner.delete(group), 204)
        self.assertEqual(owner.get("/api/groups").json["groups"], [])

    def test_promotion_codes_enforce_expiration_capacity_and_unique_use(self):
        from datetime import timedelta

        from hockeyplanner.database import subscription_today

        app = self.create_app()
        self.account("admin")
        Accounts(self.sessions).create(
            Credentials(username="coach", password=PASSWORD),
            email="coach@example.com",
            tier="pending",
        )
        self.account("other")
        admin, coach, other = (app.test_client() for _ in range(3))
        for client, username in ((admin, "admin"), (coach, "coach"), (other, "other")):
            self.sign_in(client, username)
        today = subscription_today()
        path = "/api/admin/promotions"
        settings = {"redeem_until": today.isoformat(), "duration_days": 60, "max_uses": 1}
        self.assert_status(other.post(path, json=settings), 403)
        self.assert_status(admin.get("/admin/promotions"), 200)
        self.assert_status(other.get("/admin/promotions"), 403)
        created = admin.post(path, json=settings)
        self.assert_status(created, 201)
        code = created.json["code"]
        self.assertRegex(code, r"^HP-[A-F0-9]{16}$")
        preview_path = "/api/account/promotion/preview"
        activation = {"tier": "full", "promo_code": code.lower()}
        self.assertIn(b'id="promotion-code"', coach.get("/membership").data)
        self.assertEqual(
            coach.post(preview_path, json={"code": code.lower()}).json, {"duration_days": 60}
        )
        self.assertEqual(admin.get(path).json["promotions"][0]["uses"], 0)
        self.assert_status(coach.put("/api/account/tier", json=activation), 204)
        profile = coach.get("/api/account").json["user"]
        self.assertEqual(profile["tier"], "full")
        self.assertEqual(profile["expires_on"], (today + timedelta(days=59)).isoformat())
        self.assertNotIn(b'id="promotion-code"', coach.get("/membership").data)
        self.assertFalse(admin.get(path).json["promotions"][0]["active"])
        self.assert_status(other.put("/api/account/tier", json=activation), 409)

        custom = admin.post(path, json=settings | {"max_uses": None, "code": " rink-2026 "})
        self.assert_status(custom, 201)
        another = custom.json["code"]
        self.assertEqual(another, "RINK-2026")
        self.assert_status(admin.post(path, json=settings | {"code": "rink-2026"}), 409)
        self.assert_status(admin.post(path, json=settings | {"code": "bad!"}), 400)
        self.assertEqual(
            other.post(preview_path, json={"code": "rink-2026"}).json, {"duration_days": 60}
        )
        self.assert_status(
            coach.put("/api/account/tier", json=activation | {"promo_code": another}), 409
        )
        self.assert_status(
            admin.put(path + "/" + code.lower(), json=settings | {"max_uses": None}), 204
        )
        self.assert_status(
            coach.put("/api/account/tier", json={"tier": "free", "confirm_downgrade": True}), 204
        )
        self.assert_status(coach.put("/api/account/tier", json=activation), 409)
        for change in (
            {"enabled": False},
            {"enabled": True, "redeem_until": (today - timedelta(days=1)).isoformat()},
        ):
            self.assert_status(admin.put(path + "/" + another, json=settings | change), 204)
            self.assert_status(
                other.put("/api/account/tier", json=activation | {"promo_code": another}), 409
            )
        tally = {promo["code"]: promo["uses"] for promo in admin.get(path).json["promotions"]}
        self.assertEqual(tally, {code: 1})
        self.assert_status(other.delete(path + "/" + code), 403)
        self.assert_status(admin.delete(path + "/" + code.lower()), 204)
        self.assertEqual(admin.get(path).json["promotions"], [])
        self.assert_status(other.post(preview_path, json={"code": code}), 409)
        self.assert_status(other.put("/api/account/tier", json=activation), 409)
        self.assert_status(admin.put(path + "/" + code, json=settings), 409)
        self.assert_status(admin.post(path, json=settings | {"code": code}), 409)

        live_code = admin.post(path, json=settings).json["code"]
        self.assert_status(
            other.put("/api/account/tier", json=activation | {"promo_code": live_code}), 204
        )
        before = other.get("/api/account").json["user"]
        self.assert_status(admin.delete(path + "/" + live_code), 204)
        after = other.get("/api/account").json["user"]
        self.assertEqual(after["tier"], "full")
        self.assertEqual(after["expires_on"], before["expires_on"])

    def test_platform_worker_health_reports_heartbeat_and_requires_admin(self):
        from hockeyplanner.worker_health import (
            STALE_SECONDS,
            SUBSCRIPTION_WORKER,
            WorkerHealth,
        )

        app = self.create_app()
        self.account("admin")
        self.account("coach")
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        path = "/api/admin/workers/health"
        self.assert_status(guest.get(path), 401)
        self.assert_status(coach.get(path), 403)
        self.assert_status(guest.get("/admin/workers"), 401)
        self.assert_status(coach.get("/admin/workers"), 403)
        users_page = admin.get("/admin/users")
        workers_page = admin.get("/admin/workers")
        self.assertIn(b'id="admin-users"', users_page.data)
        self.assertNotIn(b'id="worker-health-list"', users_page.data)
        self.assertIn(b'id="worker-health-list"', workers_page.data)
        self.assertNotIn(b'id="admin-users"', workers_page.data)
        health = WorkerHealth(self.sessions)
        self.assertEqual(admin.get(path).json["workers"][0]["status"], "offline")
        with patch("hockeyplanner.worker_health.time", return_value=1_000):
            health.heartbeat(SUBSCRIPTION_WORKER)
            self.assertEqual(admin.get(path).json["workers"][0]["status"], "starting")
            health.heartbeat(SUBSCRIPTION_WORKER, check_ok=False)
            self.assertEqual(admin.get(path).json["workers"][0]["status"], "degraded")
            health.heartbeat(SUBSCRIPTION_WORKER, check_ok=True, next_check=4_600)
            worker = admin.get(path).json["workers"][0]
            self.assertEqual(worker["status"], "healthy")
            self.assertEqual(worker["last_seen"], worker["last_check"])
            self.assertEqual(worker["last_success"], worker["last_check"])
            self.assertIsNotNone(worker["next_check"])
        with patch("hockeyplanner.worker_health.time", return_value=1_000 + STALE_SECONDS):
            self.assertEqual(admin.get(path).json["workers"][0]["status"], "offline")
            self.assertIsNone(admin.get(path).json["workers"][0]["next_check"])

    def test_system_health_reports_database_and_recent_smtp_outcomes(self):
        from hockeyplanner.system_health import DAY_SECONDS, SystemHealth

        app = self.create_app()
        self.account("admin")
        self.account("coach")
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        path = "/api/admin/system/health"
        self.assert_status(guest.get(path), 401)
        self.assert_status(coach.get(path), 403)
        self.assert_status(coach.get("/admin/system"), 403)
        self.assertIn(b'id="database-status"', admin.get("/admin/system").data)
        health = SystemHealth(self.sessions)
        now = 2 * DAY_SECONDS
        with patch("hockeyplanner.system_health.time", return_value=now - DAY_SECONDS - 1):
            health.record_email(False)
        with (
            patch("hockeyplanner.system_health.time", return_value=now),
            patch("hockeyplanner.system_health.smtp_settings"),
        ):
            health.record_email(False)
            result = admin.get(path).json
            self.assertEqual(result["database"]["status"], "healthy")
            self.assertGreaterEqual(result["database"]["latency_ms"], 0)
            self.assertEqual(result["email"]["status"], "degraded")
            self.assertEqual(result["email"]["failures_24h"], 1)
            self.assertIsNone(result["email"]["last_success"])
        with (
            patch("hockeyplanner.system_health.time", return_value=now + 1),
            patch("hockeyplanner.system_health.smtp_settings"),
        ):
            health.record_email(True)
            result = admin.get(path).json
            self.assertEqual(result["email"]["status"], "healthy")
            self.assertIsNotNone(result["email"]["last_success"])

    def test_subscription_worker_sends_once_per_expiration(self):
        from datetime import timedelta

        from hockeyplanner.database import subscription_today
        from hockeyplanner.email_tasks import EmailDeliveryError, EmailNotSubmitted
        from hockeyplanner.subscription_worker import send_due_reminders

        app = self.create_app()
        self.account("admin")
        coach_id = self.account("coach")
        Accounts(self.sessions).set_locale(coach_id, "fr-CA")
        admin = app.test_client()
        self.sign_in(admin, "admin")
        coach = next(
            user
            for user in admin.get("/api/admin/users").json["users"]
            if user["username"] == "coach"
        )
        path = f"/api/admin/users/{coach['id']}"
        today = subscription_today()
        deliveries = []

        def collect(*parts, **options):
            deliveries.append((parts, options))

        for days, expected in ((31, 0), (30, 1), (30, 1), (28, 2), (-1, 2)):
            self.assert_status(
                admin.put(
                    path,
                    json={
                        "role": "user",
                        "enabled": True,
                        "tier": "full",
                        "expires_on": (today + timedelta(days=days)).isoformat(),
                    },
                ),
                200,
            )
            send_due_reminders(self.sessions, collect)
            send_due_reminders(self.sessions, collect)
            self.assertEqual(len(deliveries), expected)
        (address, subject, body), options = deliveries[0]
        self.assertEqual(address, "coach@example.com")
        self.assertIn("expire bientôt", subject)
        self.assertIn("https://hockeyplanner.ca/account", body)
        cid, image = options["inline_jpeg"]
        self.assertIn(f'src="cid:{cid}"', options["html"])
        self.assertTrue(image.startswith(b"\xff\xd8"))
        for days, failure, expected in ((5, EmailNotSubmitted, 3), (4, EmailDeliveryError, 3)):
            self.assert_status(
                admin.put(
                    path,
                    json={
                        "role": "user",
                        "enabled": True,
                        "tier": "full",
                        "expires_on": (today + timedelta(days=days)).isoformat(),
                    },
                ),
                200,
            )

            def fail(*args, **kwargs):
                raise failure("Test SMTP failure")

            self.assertFalse(send_due_reminders(self.sessions, fail))
            send_due_reminders(self.sessions, collect)
            self.assertEqual(len(deliveries), expected)

    def test_full_access_expiration_can_be_set_and_renewed_by_admin(self):
        from datetime import timedelta

        from hockeyplanner.database import subscription_today

        app = self.create_app()
        self.account("admin")
        self.account("coach")
        admin, coach = app.test_client(), app.test_client()
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        admin_profile = admin.get("/api/account").json["user"]
        self.assertTrue(admin_profile["lifetime_access"])
        self.assertIsNone(admin_profile["expires_on"])
        self.assertEqual(admin_profile["tier"], "full")
        self.assertIn(b"Lifetime", admin.get("/account").data)
        coach_id = coach.get("/api/account").json["user"]["id"]
        path = f"/api/admin/users/{coach_id}"
        today = subscription_today()
        changes = {"role": "user", "enabled": True, "tier": "full"}
        for expiration, active_tier in (
            (today, "full"),
            (today - timedelta(days=1), "free"),
            (today + timedelta(days=30), "full"),
        ):
            with self.subTest(expiration=expiration):
                date_text = expiration.isoformat()
                response = admin.put(path, json=changes | {"expires_on": date_text})
                self.assert_status(response, 200)
                self.assertEqual(response.json["user"]["expires_on"], date_text)
                self.assertEqual(
                    response.json["user"]["days_until_expiration"], (expiration - today).days
                )
                entry = next(
                    user
                    for user in admin.get("/api/admin/users").json["users"]
                    if user["id"] == coach_id
                )
                self.assertEqual(entry["days_until_expiration"], (expiration - today).days)
                self.assertEqual(coach.get("/api/account").json["user"]["tier"], active_tier)
                profile_page = coach.get("/account").data
                if expiration == today:
                    self.assertIn(b"Expires today", profile_page)
                if expiration > today:
                    self.assertIn(b"30 days remaining", profile_page)
        renewal = {"expires_on": (today + timedelta(days=30)).isoformat()}
        self.assert_status(coach.put("/api/admin/subscription-expiration", json=renewal), 404)
        self.assert_status(admin.put("/api/admin/subscription-expiration", json=renewal), 404)
        self.assert_status(admin.put(path, json={"role": "editorial", "enabled": True}), 200)
        self.assert_status(coach.put("/api/admin/subscription-expiration", json=renewal), 404)

    def test_role_migration_and_editorial_boundary(self):
        from hockeyplanner.database import UserAccess, open_database
        from hockeyplanner.notifications import notify

        root = self.account("admin")
        editor = self.account("editor")
        ordinary = self.account("member")
        with self.sessions.begin() as session:
            for uid in [root, editor]:
                session.get(UserAccess, uid).role = "poweruser"
            notify(session, ordinary, "hold", "drills")
            notify(session, ordinary, "invite", "groups")
            notify(session, ordinary, "expiry", "account")
        open_database(self.database)
        app = self.create_app()
        admin, staff, member = (app.test_client() for _ in range(3))
        for client, username, role in [
            (admin, "admin", "admin"),
            (staff, "editor", "editorial"),
            (member, "member", "user"),
        ]:
            self.sign_in(client, username)
            profile = client.get("/api/account").json["user"]
            self.assertEqual(profile["role"], role)
            self.assertEqual(profile["lifetime_access"], role != "user")
        self.assertEqual(staff.get("/admin").location, "/admin/platform-drills")
        for section in ("moderation", "notifications", "platform-drills"):
            page = staff.get("/admin/" + section)
            self.assert_status(page, 200)
            self.assertNotIn('href="/admin/users"', page.text)
            self.assertNotIn('href="/admin/security-reports"', page.text)
            self.assertNotIn("admin-system.js", page.text)
            if section == "moderation":
                self.assertIn('id="review-now"', page.text)
                self.assertNotIn('name="frequency"', page.text)
            self.assert_status(member.get("/admin/" + section), 403)
        for section in (
            "users",
            "promotions",
            "limits",
            "system",
            "integrations",
            "workers",
            "security-reports",
        ):
            self.assert_status(staff.get("/admin/" + section), 403)
        for endpoint in (
            "users",
            "promotions",
            "email-failures",
            "workers/health",
            "system/health",
        ):
            self.assert_status(staff.get("/api/admin/" + endpoint), 403)
        for endpoint in ("plan-limits", "moderation/schedule", "security-reports/" + str(uuid4())):
            self.assert_status(staff.put("/api/admin/" + endpoint, json={}), 403)
        self.assert_status(staff.get("/api/admin/moderation/review-now"), 200)
        self.assert_status(staff.post("/api/admin/moderation", json={}), 400)
        drill_id = str(uuid4())
        drill_path = "/api/drills/" + drill_id
        self.assert_status(
            member.put(drill_path, json={"id": drill_id, "title": "Passes", "items": []}), 204
        )
        member.put(drill_path + "/link")
        links = staff.get("/admin/moderation?tab=links")
        self.assertNotIn("Manage account", links.text)
        fingerprint = re.search('data-fingerprint="([a-f0-9]+)"', links.text)[1]
        action = dict(
            kind="drills",
            item=drill_id,
            owner=member.get("/api/account").json["user"]["id"],
            action="revoke",
            reason="Privacy review",
            inform=False,
            fingerprint=fingerprint,
        )
        self.assert_status(staff.post("/api/admin/moderation", json=action), 204)
        tracking = "/api/admin/notifications"
        self.assertEqual(len(admin.get(tracking).json["items"]), 3)
        self.assertEqual([r["category"] for r in staff.get(tracking).json["items"]], ["moderation"])
        self.assertEqual(staff.get(tracking + "?category=subscription").json["items"], [])
        endpoint = "/api/admin/users/" + member.get("/api/account").json["user"]["id"]
        grant = {"role": "admin", "enabled": True}
        self.assert_status(staff.put(endpoint, json=grant), 403)
        self.assert_status(staff.delete(endpoint), 403)
        self.assert_status(admin.put(endpoint, json=grant | {"role": "poweruser"}), 400)
        self.assert_status(admin.put(endpoint, json=grant), 200)
        self.assert_status(member.get("/api/admin/users"), 200)
        self.assert_status(member.get("/admin/security-reports"), 200)
        self.assert_status(member.put(endpoint, json=grant), 403)
        fallback = "/api/admin/users/" + admin.get("/api/account").json["user"]["id"]
        self.assert_status(member.delete(fallback), 403)
        self.assert_status(member.put(fallback, json={"role": "editorial", "enabled": True}), 403)
        self.assert_status(admin.put(endpoint, json=grant | {"role": "user", "tier": "free"}), 200)
        self.assert_status(member.get("/api/admin/users"), 403)

    def test_admin_cannot_be_deleted_and_can_be_recovered_from_console(self):
        from hockeyplanner.admin_recovery import main

        app = self.create_app()
        self.account("admin")
        self.account("coach")
        admin, coach = (app.test_client() for _ in range(2))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        admin_id = admin.get("/api/account").json["user"]["id"]
        coach_id = coach.get("/api/account").json["user"]["id"]
        self.assert_status(
            admin.put(f"/api/admin/users/{coach_id}", json={"role": "editorial", "enabled": True}),
            200,
        )
        users = admin.get("/api/admin/users").json["users"]
        self.assertIn(coach_id, {user["id"] for user in users})
        fallback = next(user for user in users if user["id"] == admin_id)
        self.assertEqual((fallback["username"], fallback["role"]), ("admin", "admin"))
        self.assertEqual(
            next(user["role"] for user in users if user["id"] == coach_id), "editorial"
        )
        self.assert_status(coach.get("/api/admin/users"), 403)
        admin_path = f"/api/admin/users/{admin_id}"
        self.assert_status(coach.delete(admin_path), 403)
        self.assert_status(
            coach.put(
                admin_path,
                json={
                    "role": "editorial",
                    "enabled": True,
                    "password": "Replacement!Password",
                },
            ),
            403,
        )
        self.assert_status(
            admin.put(
                f"/api/admin/users/{coach_id}",
                json={
                    "role": "editorial",
                    "enabled": True,
                    "password": "Replacement!Password",
                },
            ),
            400,
        )
        self.assert_status(
            admin.put(
                "/api/account/password",
                json={
                    "current_password": "Incorrect!Password",
                    "new_password": "Replacement!Password",
                },
            ),
            403,
        )
        for changes in (
            {"role": "user", "enabled": True},
            {"role": "editorial", "enabled": False},
            {"role": "editorial", "enabled": True, "tier": "free"},
            {"role": "editorial", "enabled": True, "expires_on": "2030-01-01"},
        ):
            with self.subTest(changes=changes):
                self.assert_status(coach.put(admin_path, json=changes), 403)
        profile = admin.get("/api/account").json["user"]
        self.assertTrue(profile["enabled"] and profile["lifetime_access"])
        self.assertEqual(profile["role"], "admin")
        self.assert_status(admin.delete("/api/account", json={"password": PASSWORD}), 403)
        self.assertNotIn(b'id="profile-delete-account"', admin.get("/account").data)

        new_password = "Replacement!Password"
        with (
            patch(
                "sys.argv",
                [
                    "hockeyplanner-reset-admin",
                    "--email",
                    "new@example.com",
                    "--data-file",
                    str(self.database),
                ],
            ),
            patch("hockeyplanner.admin_recovery.getpass", side_effect=[new_password, new_password]),
        ):
            main()
        self.assertIsNone(admin.get("/api/account").json["user"])
        self.assert_status(
            admin.post("/api/login", json={"identifier": "admin", "password": PASSWORD}), 401
        )
        self.assert_status(
            admin.post(
                "/api/login", json={"identifier": "new@example.com", "password": new_password}
            ),
            204,
        )
        self.assertEqual(admin.get("/api/account").json["user"]["id"], admin_id)
        self.assert_status(
            admin.put(
                "/api/account/password",
                json={
                    "current_password": new_password,
                    "new_password": "Final!Password",
                },
            ),
            204,
        )

    def test_guests_can_edit_the_sample_but_need_an_account_to_save(self):
        app = self.create_app()
        guest = app.test_client()
        self.assertIn(b'href="/demo"', guest.get("/").data)
        demo = guest.get("/demo")
        self.assert_status(demo, 200)
        self.assertIn(b"Breakout passing", demo.data)
        self.assertIn(b"Create an account to save", demo.data)
        self.assertIn(b'id="preview-demo"', demo.data)
        self.assertEqual(guest.get("/editor/demo-draft").location, "/login?next=/editor/demo-draft")
        self.assert_status(guest.put(f"/api/drills/{uuid4()}", json={}), 401)

        self.account("coach")
        self.sign_in(guest, "coach")
        draft = guest.get("/editor/demo-draft")
        self.assert_status(draft, 200)
        self.assertIn(b"data-restore-demo", draft.data)

    def test_privacy_policy_and_pdf_are_public(self):
        guest = self.create_app().test_client()
        self.assertIn(b'class="site-footer-privacy" href="/privacy"', guest.get("/").data)
        registration = guest.get("/register")
        self.assert_status(registration, 200)
        self.assertIn(b'id="registration-policies"', registration.data)
        self.assertIn(b'href="/privacy" target="_blank" rel="noopener"', registration.data)
        page = guest.get("/privacy", headers={"Accept-Language": "fr-CA"})
        self.assert_status(page, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Politiques et confidentialité", html)
        self.assertNotIn("Renseignements liés à votre compte", html)
        self.assertNotIn("Projet pilote, disponibilité et responsabilité", html)
        self.assertIn("Conditions d’utilisation", html)
        english = guest.get("/privacy", headers={"Accept-Language": "en"}).get_data(as_text=True)
        self.assertIn("Télécharger le PDF", html)
        self.assertIn("Download PDF", english)
        self.assertIn(">Read policy</a>", english)
        self.assertIn(">Lire la politique</a>", html)
        for version in (english, html):
            self.assertIn('href="/security-policy"', version)
        for filename, expected_page, other_page in (
            ("politique-de-confidentialite.pdf", html, english),
            ("conditions-utilisation.pdf", html, english),
            ("privacy-policy.pdf", english, html),
            ("terms-of-use.pdf", english, html),
        ):
            path = f"/privacy/{filename}"
            self.assertIn(f'href="{path}"', expected_page)
            self.assertNotIn(f'href="{path}"', other_page)
            pdf = guest.get(path)
            self.assertEqual(pdf.status_code, 200)
            self.assertEqual(pdf.mimetype, "application/pdf")
            self.assertTrue(pdf.headers["Content-Disposition"].startswith("attachment;"))
            self.assertTrue(pdf.data.startswith(b"%PDF-"))
        self.assertIn(b"https://hockeyplanner.ca/privacy", guest.get("/sitemap.xml").data)

    def test_language_cookie_and_account_preference(self):
        app = self.create_app()
        client = app.test_client()
        response = client.get("/login", headers={"Accept-Language": "fr-CA"})
        self.assertIn(b'lang="fr-CA"', response.data)
        self.assertIn(b"Se connecter", response.data)
        browser_json = re.search(
            r'id="browser-translations" type="application/json">(.*?)</script>',
            response.get_data(as_text=True),
        ).group(1)
        translations = json.loads(browser_json)
        self.assertEqual(translations["Movement Legend"], "Légende des mouvements")
        self.assertEqual(translations["Drills"], "Exercices")
        self.assertEqual(translations["Practice Plans"], "Plans d’entraînement")
        self.assertEqual(translations["Groups"], "Groupes")
        self.assertEqual(translations["Generate drill"], "Générer l’exercice")

        response = client.post("/language", data={"language": "en", "next": "/login?next=/plans"})
        self.assert_status(response, 303)
        self.assertEqual(response.location, "/login?next=/plans")
        self.assertIn(b'lang="en"', client.get("/login", headers={"Accept-Language": "fr"}).data)

        self.account("coach")
        self.sign_in(client, "coach")
        self.assert_status(
            client.post("/language", data={"language": "fr-CA", "next": "/editor"}), 303
        )
        another_browser = app.test_client()
        self.sign_in(another_browser, "coach")
        self.assertIn(
            b'lang="fr-CA"', another_browser.get("/editor", headers={"Accept-Language": "en"}).data
        )
        self.assertIn("Éditeur d’exercices", another_browser.get("/editor").get_data(as_text=True))
        self.assertIn(
            "<title>Profil du compte · Hockey Planner</title>",
            another_browser.get("/account").get_data(as_text=True),
        )

    def test_language_selection_checks_locale_and_redirect(self):
        client = self.create_app().test_client()
        self.assert_status(client.post("/language", data={"language": "invalid"}), 400)
        response = client.post("/language", data={"language": "en", "next": "//example.com"})
        self.assertEqual(response.location, "/")

    def test_browser_language_priority_handles_regional_variants(self):
        client = self.create_app().test_client()
        for header, expected in (("en-US,fr-CA;q=0.8", "en"), ("fr-FR,en;q=0.8", "fr-CA")):
            with self.subTest(header=header):
                response = client.get("/login", headers={"Accept-Language": header})
                self.assertIn(f'lang="{expected}"'.encode(), response.data)

    def test_confirmation_email_uses_request_language_in_the_worker(self):
        deliveries = Queue()
        client = self.create_app().test_client()
        with (
            patch("hockeyplanner.email_confirmation.smtp_settings"),
            patch(
                "hockeyplanner.email_confirmation.send_email",
                side_effect=lambda *parts, **options: deliveries.put(parts),
            ),
        ):
            response = client.post(
                "/api/register",
                headers={"Accept-Language": "fr-CA"},
                json={
                    "username": "coach",
                    "email": "coach@example.com",
                    "password": PASSWORD,
                },
            )
            self.assert_status(response, 202)
            address, subject, body = deliveries.get(timeout=5)
        self.assertEqual(address, "coach@example.com")
        self.assertIn("Confirmez", subject)
        self.assertIn("code à six chiffres", body)
        self.assertIn("https://hockeyplanner.ca/confirm-email/", body)

    def test_regular_account_cannot_manage_another_account_with_its_exact_id(self):
        app = self.create_app()
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.account("admin")
        self.account("coach")
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        target_id = admin.get("/api/account").json["user"]["id"]
        path = f"/api/admin/users/{target_id}"
        changes = {"role": "user", "enabled": False}
        self.assert_status(guest.delete(path), 401)
        self.assert_status(coach.get("/api/admin/users"), 403)
        self.assert_status(coach.put(path, json=changes), 403)
        self.assert_status(coach.delete(path), 403)
        self.assertEqual(admin.get("/api/account").json["user"]["role"], "admin")

    def test_admin_actions_use_public_uuids(self):
        app = self.create_app()
        self.account("admin")
        internal_id = self.account("coach")
        admin = app.test_client()
        self.sign_in(admin, "admin")
        users = admin.get("/api/admin/users").json["users"]
        target = next(user for user in users if user["username"] == "coach")
        self.assertEqual(UUID(target["id"]).version, 4)
        path = f"/api/admin/users/{target['id']}"
        changes = {"role": "user", "enabled": False}
        self.assert_status(admin.put(f"/api/admin/users/{internal_id}", json=changes), 404)
        self.assert_status(admin.put(f"/api/admin/users/{uuid4()}", json=changes), 404)
        updated = admin.put(path, json=changes)
        self.assert_status(updated, 200)
        self.assertEqual(updated.json["user"]["id"], target["id"])
        self.assertFalse(updated.json["user"]["enabled"])
        self.assert_status(admin.delete(path), 204)
        self.assert_status(admin.delete(path), 404)

    def test_security_report_inbox(self):
        self.account("admin")
        self.account("coach")
        app = self.create_app()
        admin, coach, guest = (app.test_client() for _ in range(3))
        inbox = "/admin/security-reports"
        endpoint = "/api/security-reports"
        contact = guest.get("/.well-known/security.txt")
        self.assertEqual(contact.mimetype, "text/plain")
        self.assertIn("Contact: https://hockeyplanner.ca/security-report", contact.text)
        self.assertNotIn("@", contact.text)
        for path in ("/security-report", "/security-policy", inbox):
            page = guest.get(path)
            self.assertIn("noindex", page.headers["X-Robots-Tag"])
            self.assertIn('name="robots" content="noindex', page.text)
            self.assertNotIn(path, guest.get("/sitemap.xml").text)
        self.assert_status(guest.get(inbox), 401)
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        self.assert_status(coach.get(inbox), 403)
        coach_id = coach.get("/api/account").json["user"]["id"]
        self.assert_status(
            admin.put(f"/api/admin/users/{coach_id}", json={"role": "editorial", "enabled": True}),
            200,
        )
        self.assert_status(coach.get(inbox), 403)
        data = {"category": "privacy", "description": "Example <b>text</b>", "steps": "Step one"}
        self.assert_status(guest.post(endpoint, json=data | {"email": "bad address"}), 400)
        with patch.object(self.email_tasks, "submit") as submit:
            self.assert_status(guest.post(endpoint, json=data), 204)
            submit.assert_called_once()
            self.assertEqual(submit.call_args.args[1], "admin@example.com")
            self.assertNotIn("Example", str(submit.call_args))
        page = admin.get(inbox)
        self.assert_status(page, 200)
        self.assertIn("Example &lt;b&gt;text&lt;/b&gt;", page.text)
        self.assertIn("noindex", page.headers["X-Robots-Tag"])
        report_id = re.search(r'data-id="([^"]+)" data-revision="1"', page.text)[1]
        path = "/api/admin/security-reports/" + report_id
        review = {"status": "review", "notes": "Private note", "revision": 1}
        self.assert_status(guest.put(path, json=review), 401)
        self.assert_status(coach.put(path, json=review), 403)
        self.assert_status(admin.put(path, json=review), 204)
        self.assert_status(admin.put(path, json=review), 409)
        self.assertIn("Private note", admin.get(inbox + "?status=review").text)
        self.assertNotIn("Private note", admin.get(inbox + "?status=new").text)
        self.assertNotIn("Private note", guest.get("/security-report").text)
        for _ in range(3):
            self.assert_status(guest.post(endpoint, json={}), 400)
        self.assert_status(guest.post(endpoint, json=data), 429)

    def test_security_report_turnstile(self):
        settings = {
            "HOCKEYPLANNER_TURNSTILE_SITE_KEY": "test",
            "HOCKEYPLANNER_TURNSTILE_SECRET_KEY": "private",
        }
        with patch.dict(os.environ, settings):
            client = self.create_app().test_client()
        page = client.get("/security-report", headers={"Accept-Language": "fr-CA"})
        self.assertIn('data-action="security_report"', page.text)
        self.assertIn("Signaler un problème de sécurité", page.text)
        self.assertIn("challenges.cloudflare.com", page.headers["Content-Security-Policy"])
        data = {"category": "other", "description": "Test report for administrator"}
        self.assert_status(client.post("/api/security-reports", json=data), 403)
        with patch("hockeyplanner.turnstile.Turnstile.verify", return_value=True) as verify:
            self.assert_status(
                client.post("/api/security-reports", json=data | {"turnstile_token": "token"}), 204
            )
            verify.assert_called_once_with("token", "security_report")

    def test_illustrated_error_pages(self):
        from flask import abort

        app = self.create_app()

        @app.get("/test-error/<int:code>")
        def example_error(code):
            abort(code)

        client = app.test_client()
        for code, image, english, french in (
            (403, "rink-pass.webp", "Access denied", "Accès refusé"),
            (
                503,
                "resurfacer.webp",
                "Service temporarily unavailable",
                "Service temporairement indisponible",
            ),
        ):
            for language, title in (("en", english), ("fr-CA", french)):
                response = client.get(f"/test-error/{code}", headers={"Accept-Language": language})
                self.assert_status(response, code)
                self.assertIn(title, response.text)
                self.assertIn("error-art/" + image, response.text)
                self.assertTrue(response.cache_control.no_store)
            self.assertEqual(client.get("/static/error-art/" + image).mimetype, "image/webp")

    def test_turnstile(self):
        from io import BytesIO

        settings = {
            "HOCKEYPLANNER_TURNSTILE_SITE_KEY": "public-test",
            "HOCKEYPLANNER_TURNSTILE_SECRET_KEY": "private-test",
        }
        with patch.dict(os.environ, settings):
            client = self.create_app().test_client()
        for path in ("/login", "/register", "/forgot-password"):
            page = client.get(path)
            self.assertIn('data-sitekey="public-test"', page.text)
            self.assertNotIn("private-test", page.text)
            self.assertIn(
                "https://challenges.cloudflare.com", page.headers["Content-Security-Policy"]
            )
        self.assertNotIn(
            "challenges.cloudflare.com", client.get("/").headers["Content-Security-Policy"]
        )
        data = dict(username="player", email="player@example.com", password=PASSWORD)
        with patch("hockeyplanner.turnstile.urlopen") as verify:
            self.assert_status(client.post("/api/register", json=data), 403)
            self.assert_status(
                client.post("/api/forgot-password", json={"email": data["email"]}), 403
            )
            verify.assert_not_called()
            data["turnstile_token"] = "example"
            valid = dict(hostname="hockeyplanner.ca", action="register", success=True)
            for wrong in (dict(success=False), dict(hostname="other.test"), dict(action="login")):
                verify.return_value = BytesIO(json.dumps(valid | wrong).encode())
                self.assert_status(client.post("/api/register", json=data), 403)
            verify.side_effect = TimeoutError
            self.assert_status(client.post("/api/register", json=data), 503)
            verify.side_effect = None
            verify.return_value = BytesIO(json.dumps(valid).encode())
            with patch("hockeyplanner.api.EmailConfirmations.start_registration") as start:
                self.assert_status(client.post("/api/register", json=data), 202)
                start.assert_called_once()
            self.assertNotIn(PASSWORD.encode(), verify.call_args.args[1])
            self.account("coach")
            login = dict(identifier="coach", password=PASSWORD)
            for _ in range(3):
                response = client.post("/api/login", json=login | dict(password="incorrect"))
                self.assert_status(response, 401)
            self.assertEqual(response.json["code"], "turnstile")
            self.assert_status(client.post("/api/login", json=login), 403)
            verify.return_value = BytesIO(json.dumps(valid | dict(action="login")).encode())
            self.assert_status(
                client.post("/api/login", json=login | dict(turnstile_token="ok")), 204
            )

    def test_private_pages_and_secure_sessions(self):
        with patch.dict(os.environ, {"HOCKEYPLANNER_GTM_CONTAINER_ID": "GTM-TEST1234"}):
            client = self.create_app(secure_cookies=True).test_client()
        self.account("coach")
        self.assertTrue(self.sessions.kw["bind"].hide_parameters)
        for path in ("/", "/membership"):
            page = client.get(path)
            self.assertIn("GTM-TEST1234", page.text)
            self.assertIn("googletagmanager.com", page.headers["Content-Security-Policy"])
        login = client.post("/api/login", json={"identifier": "coach", "password": PASSWORD})
        self.assert_status(login, 204)
        for flag in ("Secure", "HttpOnly", "SameSite=Strict"):
            self.assertIn(flag, login.headers["Set-Cookie"])
        for path in ("/editor", "/drills", "/plans", "/account", "/membership"):
            page = client.get(path)
            self.assert_status(page, 200)
            self.assertNotIn("GTM-TEST1234", page.text)
            policy = page.headers["Content-Security-Policy"]
            self.assertIn("frame-ancestors 'none'", policy)
            self.assertNotIn("googletagmanager.com", policy)
            self.assertEqual(page.headers["X-Content-Type-Options"], "nosniff")
            if path == "/editor":
                nonce = re.search(r'<script nonce="([^"]+)"', page.text)[1]
                self.assertIn(f"'nonce-{nonce}'", policy)
                self.assertNotIn(nonce, client.get(path).text)
        logout = client.post("/api/logout")
        self.assertIn("Secure", logout.headers["Set-Cookie"])
        for path in ("/login", "/register", "/membership?plan=full", "/?next=/account"):
            self.assertNotIn("GTM-TEST1234", client.get(path).text)

    def test_welcome_page_and_protected_library(self):
        client = self.create_app().test_client()
        self.account("coach")
        welcome = client.get("/")
        self.assert_status(welcome, 200)
        self.assertIn(b"More Than a Game. A Community.", welcome.data)
        self.assertIn(b"Let AI help you plan practice.", welcome.data)
        french = client.get("/", headers={"Accept-Language": "fr-CA"})
        self.assertIn("Préparez votre entraînement avec l’IA.", french.text)
        self.assertIn("pour mes M11", french.text)
        for page in (welcome, french):
            self.assertNotIn("Power User", page.text)
        self.assertIn(b'data-public-root="https://hockeyplanner.ca/"', welcome.data)
        self.assert_status(client.get("/drills"), 401)

        self.sign_in(client, "COACH@EXAMPLE.COM")
        self.assertEqual(client.get("/").location, "/editor")
        self.assert_status(client.get("/drills"), 200)
        self.assert_status(client.get("/plans"), 200)
        self.assert_status(client.post("/api/logout"), 204)
        self.assert_status(client.get("/drills"), 401)

    def test_login_skips_plan_comparison_for_existing_members(self):
        app = self.create_app()
        self.account("admin")
        self.account("coach")
        Accounts(self.sessions).create(
            Credentials(username="pending", password=PASSWORD),
            email="pending@example.com",
            tier="pending",
        )
        guest = app.test_client()
        self.assertIn('class="welcome-sign-in" href="/login"', guest.get("/membership").text)
        for destination in ("/membership", "/membership?plan=free", "/membership?plan=full"):
            login = guest.get("/login", query_string={"next": destination})
            self.assertIn('data-next=""', login.text)
        for destination in ("/plans", "/drills", "/share/" + "a" * 43):
            login = guest.get("/login", query_string={"next": destination})
            self.assertIn(f'data-next="{destination}"', login.text)
        for name, tier in (("admin", "full"), ("coach", "free"), ("pending", "pending")):
            client = app.test_client()
            self.sign_in(client, name)
            self.assertEqual(client.get("/api/account").json["user"]["tier"], tier)
            editor = client.get("/editor")
            if tier == "pending":
                self.assertEqual(editor.location, "/membership?next=/editor")
            else:
                self.assert_status(editor, 200)

    def test_public_membership_and_registration_choice(self):
        deliveries = Queue()
        client = self.create_app(
            send_confirmation=lambda address, code, token: deliveries.put((code, token))
        ).test_client()
        self.account("admin")
        self.assertIn('href="/membership">Plans</a>', client.get("/").text)
        self.assertIn(
            "Forfaits", client.get("/membership", headers={"Accept-Language": "fr-CA"}).text
        )
        page = client.get("/membership")
        self.assert_status(page, 200)
        for plan in ("free", "full"):
            self.assertIn(f"/register?next=/membership?plan%3D{plan}", page.text)
        self.assertNotIn('id="promotion-form"', page.text)
        self.assertNotIn("account.js", page.text)
        self.assert_status(client.get("/plans"), 401)
        data = {"username": "player", "email": "player@example.com", "password": PASSWORD}
        self.assert_status(
            client.post("/api/register", json={**data, "return_to": "/membership?plan=other"}), 400
        )
        target = "/membership?plan=full"
        self.assert_status(client.post("/api/register", json={**data, "return_to": target}), 202)
        code, token = deliveries.get(timeout=5)
        result = client.post("/api/confirm-email", json={"token": token, "code": code})
        self.assertEqual(result.json["return_to"], target)
        self.assertEqual(result.json["tier"], "pending")
        selection = client.get(target).text.split('class="card membership-option membership-full"')[
            1
        ]
        self.assertIn("Your selection", selection)
        self.assertIn('id="promotion-form"', selection)

    def test_confirmation_is_queued_and_requires_a_valid_code(self):
        deliveries = Queue()
        release = Event()
        finished = Event()
        self.addCleanup(release.set)

        def deliver(address, code, token):
            deliveries.put((address, code, token))
            release.wait(timeout=5)
            finished.set()

        client = self.create_app(send_confirmation=deliver).test_client()
        response = client.post(
            "/api/register",
            json={
                "username": "coach",
                "email": "coach@example.com",
                "password": PASSWORD,
                "return_to": "/editor/demo-draft",
            },
        )
        self.assert_status(response, 202)
        address, code, token = deliveries.get(timeout=5)
        self.assertFalse(finished.is_set(), "The request waited for email delivery to finish.")
        release.set()
        self.assertTrue(finished.wait(timeout=5))
        self.assertEqual(address, "coach@example.com")
        self.assertRegex(code, r"^\d{6}$")

        wrong = "000001" if code == "000000" else "000000"
        self.assert_status(
            client.post("/api/confirm-email", json={"token": token, "code": wrong}), 400
        )
        confirmed = client.post("/api/confirm-email", json={"token": token, "code": code})
        self.assert_status(confirmed, 200)
        self.assertEqual(confirmed.json["return_to"], "/editor/demo-draft")
        self.assertEqual(client.get("/api/account").json["user"]["email"], address)
        self.assert_status(
            client.post("/api/confirm-email", json={"token": token, "code": code}), 400
        )

    def test_account_emails_embed_illustrations_and_keep_plain_text(self):
        from hockeyplanner.email_confirmation import smtp_confirmation
        from hockeyplanner.password_reset import smtp_password_reset

        address, token, code = "coach@example.com", "a" * 43, "123456"
        with (
            patch(
                "hockeyplanner.email_confirmation.smtp_settings",
                return_value=("smtp.example.com", "info@example.com", "ssl", 465),
            ),
            patch("hockeyplanner.email_confirmation.smtplib.SMTP_SSL") as smtp,
        ):
            smtp_confirmation(address, code, token)
            smtp_password_reset(address, token)
        self.assertEqual(smtp.call_args.kwargs["timeout"], 30)
        messages = [call.args[0] for call in smtp.return_value.send_message.call_args_list]
        for message, route, image_id in zip(
            messages,
            ("confirm-email", "reset-password"),
            ("email-verification", "password-recovery"),
            strict=True,
        ):
            link = f"https://hockeyplanner.ca/{route}/{token}"
            self.assertIn(link, message.get_body(("plain",)).get_content())
            html = message.get_body(("html",)).get_content()
            self.assertIn(link, html)
            self.assertIn(f"cid:{image_id}@hockeyplanner", html)
            image = next(part for part in message.walk() if part.get_content_type() == "image/jpeg")
            self.assertEqual(image["Content-ID"], f"<{image_id}@hockeyplanner>")
            self.assertTrue(image.get_payload(decode=True).startswith(b"\xff\xd8"))
        self.assertIn(code, messages[0].get_body(("html",)).get_content())

    def test_password_reset_is_single_use_and_unknown_addresses_get_same_response(self):
        deliveries = Queue()
        client = self.create_app(
            send_password_reset=lambda *parts: deliveries.put(parts)
        ).test_client()
        self.account("coach")

        unknown = client.post("/api/forgot-password", json={"email": "unknown@example.com"})
        known = client.post("/api/forgot-password", json={"email": "coach@example.com"})
        self.assert_status(unknown, 202)
        self.assert_status(known, 202)
        self.assertEqual(unknown.data, known.data)
        address, token = deliveries.get(timeout=5)
        self.assertEqual(address, "coach@example.com")

        update = {"token": token, "new_password": "New!StrongPassword"}
        self.assert_status(client.post("/api/reset-password", json=update), 204)
        self.assert_status(client.post("/api/reset-password", json=update), 400)
        self.assert_status(
            client.post("/api/login", json={"identifier": "coach", "password": PASSWORD}), 401
        )
        self.assert_status(
            client.post(
                "/api/login", json={"identifier": "coach", "password": update["new_password"]}
            ),
            204,
        )


class LibraryTests(ApplicationTestCase):
    @staticmethod
    def drill(title="Passing drill"):
        return {"id": str(uuid4()), "title": title, "description": "", "items": []}

    def test_manual_ai_review_preserves_schedule(self):
        from hockeyplanner.database import ReviewSchedule
        from hockeyplanner.review_worker import run_due

        app = self.create_app()
        admin, owner, guest = (app.test_client() for _ in range(3))
        for client, name in ((admin, "admin"), (owner, "owner")):
            self.account(name)
            self.sign_in(client, name)
        path = "/api/admin/moderation/review-now"
        self.assert_status(guest.post(path), 401)
        self.assert_status(owner.post(path), 403)
        self.assertIn('id="review-now"', admin.get("/admin/moderation?tab=ai").text)
        calls = []

        def scan(text):
            calls.append(text)
            self.assertEqual(admin.get(path).json["state"], "running")
            return ["name"]

        run_due(self.sessions, scan)
        with self.sessions() as session:
            expected = session.get(ReviewSchedule, 1).next_run
        drill = self.drill("Shared drill")
        api = "/api/drills/" + drill["id"]
        owner.put(api, json=drill)
        owner.put(api + "/link")
        self.assertFalse(run_due(self.sessions, scan))
        for _ in range(2):
            self.assert_status(admin.post(path), 202)
        self.assertEqual(admin.get(path).json["state"], "queued")
        self.assertTrue(run_due(self.sessions, scan))
        result = admin.get(path).json
        self.assertEqual((result["state"], result["checked"], result["failed"]), ("done", 1, 0))
        self.assertTrue(result["last"] and result["next"])
        self.assertFalse(run_due(self.sessions, scan))
        with self.sessions() as session:
            self.assertEqual(session.get(ReviewSchedule, 1).next_run, expected)
        with self.sessions.begin() as session:
            session.get(ReviewSchedule, 1).lease_until = 2100000000
        self.assertEqual(admin.get(path).json["state"], "running")
        self.assertEqual(admin.post(path).json["state"], "running")
        with self.sessions.begin() as session:
            session.get(ReviewSchedule, 1).lease_until = 0
        self.assertFalse(run_due(self.sessions, scan))
        admin.post(path)
        run_due(self.sessions, scan)
        self.assertEqual(len(calls), 1)
        admin.put("/api/admin/moderation/schedule", json=dict(enabled=False, minutes=60))
        self.assert_status(admin.post(path), 409)

    def test_automatic_submission_retries_and_worker_diagnostics(self):
        from urllib.error import HTTPError

        from sqlalchemy import select

        from hockeyplanner.database import ReviewJob, ReviewSchedule
        from hockeyplanner.review_worker import run_due

        app = self.create_app()
        admin = app.test_client()
        self.account("admin")
        self.sign_in(admin, "admin")
        self.assertTrue(run_due(self.sessions, lambda text: []))
        drill = self.drill("Two players passing")
        path = "/api/drills/" + drill["id"]
        self.assert_status(admin.put(path, json=drill), 204)
        self.assertFalse(run_due(self.sessions, lambda text: []))
        self.assertEqual(admin.post(path + "/platform").json["status"], "pending")

        def status():
            return admin.get("/api/admin/workers/health").json["workers"][-1]

        def failed(text):
            raise HTTPError("https://example.org", 429, "private detail", {}, None)

        for index, delay in enumerate([30, 120, 600, 3600], 1):
            self.assertTrue(run_due(self.sessions, failed))
            self.assertEqual(admin.get(path + "/platform").json["status"], "pending")
            state = status()
            self.assertEqual(state["status"], "degraded")
            self.assertEqual(state["attempts"], index)
            self.assertEqual(state["error"], "http_429")
            self.assertNotIn("private detail", str(state))
            self.assertEqual(state["failed_jobs"], 1)
            self.assertFalse(run_due(self.sessions, lambda text: []))
            with self.sessions.begin() as session:
                job = session.scalar(select(ReviewJob))
                self.assertEqual(job.due - job.failed_at, delay)
                job.due = 0
                self.assertGreater(session.get(ReviewSchedule, 1).next_run, 0)
        self.assertTrue(run_due(self.sessions, lambda text: []))
        self.assertEqual(admin.get(path + "/platform").json["status"], "published")
        self.assertEqual(status()["failed_jobs"], 0)
        self.assertEqual(status()["status"], "healthy")
        self.assertIsNone(status()["retry_at"])
        self.assertFalse(run_due(self.sessions, lambda text: []))

    def test_pending_submission_requires_clean_unchanged_review(self):
        from hockeyplanner.review_worker import run_due

        app = self.create_app()
        admin = app.test_client()
        self.account("admin")
        self.sign_in(admin, "admin")
        run_due(self.sessions, lambda text: [])

        def submit(title):
            drill = self.drill(title)
            path = "/api/drills/" + drill["id"]
            self.assert_status(admin.put(path, json=drill), 204)
            self.assertEqual(admin.post(path + "/platform").json["status"], "pending")
            return path + "/platform"

        flagged = submit("Flagged")
        run_due(self.sessions, lambda text: ["abuse"])
        self.assertEqual(admin.get(flagged).json["status"], "pending")
        self.assertIn("Flagged", admin.get("/admin/moderation?tab=ai").text)
        broken = submit("Bad response")
        run_due(self.sessions, lambda text: None)
        self.assertEqual(admin.get(broken).json["status"], "pending")
        self.assertEqual(
            admin.get("/api/admin/workers/health").json["workers"][-1]["error"], "invalid_response"
        )
        clean = submit("Passing")
        run_due(self.sessions, lambda text: [])
        self.assertEqual(admin.get(clean).json["status"], "published")
        self.assertEqual(admin.get(flagged).json["status"], "pending")
        edited = submit("Edited during check")

        def edit(text):
            item = next(
                row
                for row in Library(self.sessions).platform_submissions()
                if row["drill"]["title"] == "Edited during check"
            )
            route = f"/api/admin/platform-drills/{item['ownerId']}/{item['drill']['id']}"
            changed = dict(item["drill"], translations={"fr": {"title": "New text"}})
            self.assert_status(
                admin.put(route, json={"revision": item["revision"], "drill": changed}), 200
            )
            return []

        run_due(self.sessions, edit)
        self.assertEqual(admin.get(edited).json["status"], "pending")

    def test_scheduled_review_limits_scope_and_invalidates_old_flags(self):
        from hockeyplanner.database import ReviewSchedule
        from hockeyplanner.review_worker import run_due

        app = self.create_app()
        admin, owner, guest = (app.test_client() for _ in range(3))
        for client, name in ((admin, "admin"), (owner, "coach")):
            self.account(name)
            self.sign_in(client, name)
        uid = owner.get("/api/account").json["user"]["id"]
        path = "/api/admin/moderation"
        settings = path + "/schedule"
        options = {"enabled": True, "minutes": 15}
        self.assert_status(guest.put(settings, json=options), 401)
        self.assert_status(owner.put(settings, json=options), 403)
        self.assert_status(admin.put(settings, json=options | dict(minutes=0)), 400)
        self.assert_status(admin.put(settings, json=options), 204)
        drill = self.drill("Private drill")
        item = drill["id"]
        api = "/api/drills/" + item
        inbox = "/admin/moderation?tab=ai"
        self.assert_status(owner.put(api, json=drill), 204)
        self.assert_status(owner.post(api + "/shares", json=dict(username="admin")), 204)
        calls = []

        def detect(text):
            calls.append(json.loads(text))
            from hockeyplanner.ai_review import validated_findings

            return (
                validated_findings(
                    {
                        "findings": [
                            {"field": "fr.title", "issue": "name"},
                            {"field": "fr.title", "issue": "abuse"},
                        ]
                    },
                    text,
                )
                if json.loads(text).get("fr", {}).get("title")
                else ["name", "abuse"]
            )

        def due():
            with self.sessions.begin() as session:
                session.get(ReviewSchedule, 1).next_run = 0

        self.assertTrue(run_due(self.sessions, detect))
        self.assertEqual(calls, [])
        self.assertFalse(run_due(self.sessions, detect))
        self.assert_status(owner.put(api + "/link"), 200)
        due()
        self.assertTrue(run_due(self.sessions, detect))
        self.assertEqual(calls, [{"fr": {"title": "Private drill", "description": ""}}])
        page = admin.get(inbox).text
        self.assertIn("French title · A first or last name", page)
        self.assertIn("Personal name", page)
        self.assertIn("Insults or humiliation", admin.get("/admin/moderation?tab=links").text)
        version = re.search('data-review="([^"]+)"', page)[1]
        decision = dict(
            kind="drills", owner=uid, item=item, review=version, reason="Review this alert"
        )
        self.assert_status(admin.post(path, json=decision | dict(action="inspect")), 200)
        self.assert_status(admin.post(path, json=decision | dict(action="dismiss")), 204)
        due()
        run_due(self.sessions, detect)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("Private drill", admin.get(inbox).text)
        drill["title"] = "New version"
        self.assert_status(owner.put(api, json=drill), 204)
        due()

        def fail(text):
            raise OSError

        run_due(self.sessions, fail)
        self.assertFalse(run_due(self.sessions, detect))
        with patch("hockeyplanner.review_worker.time", return_value=2000000000):
            run_due(self.sessions, detect)
        due()
        run_due(self.sessions, detect)
        self.assertEqual(len(calls), 2)
        self.assertIn("New version", admin.get(inbox).text)
        self.assert_status(admin.post(path, json=decision | dict(action="inspect")), 404)
        self.assert_status(owner.delete(api + "/link"), 204)
        self.assertNotIn("New version", admin.get(inbox).text)
        self.assert_status(owner.post(api + "/platform"), 200)
        due()
        run_due(self.sessions, detect)
        self.assertIn("Drill submission", admin.get(inbox).text)
        self.assertIn("Personal name", admin.get("/admin/platform-drills").text)
        (entry,) = Library(self.sessions).platform_submissions()
        did = entry["drill"]["id"]
        review_path = f"/api/admin/platform-drills/{uid}/{did}/review"
        self.assert_status(
            admin.post(review_path, json={"revision": entry["revision"], "approve": True}), 204
        )
        due()
        run_due(self.sessions, detect)
        self.assertIn('data-kind="platform"', admin.get(inbox).text)
        self.assertNotIn('data-kind="submission"', admin.get(inbox).text)
        self.assert_status(admin.put(settings, json=options | dict(enabled=False)), 204)
        due()
        self.assertFalse(run_due(self.sessions, detect))

    def test_review_public_plan_and_concurrent_withdrawal(self):
        from hockeyplanner.database import ReviewSchedule
        from hockeyplanner.review_worker import run_due

        app = self.create_app()
        admin = app.test_client()
        self.account("admin")
        self.sign_in(admin, "admin")
        drill = self.drill("In public plan")
        plan = dict(name="Practice", activities=[drill], id=str(uuid4()))
        path = "/api/plans/" + plan["id"]
        self.assert_status(admin.put(path, json=plan), 200)
        self.assert_status(admin.put(path + "/link"), 200)
        calls = []

        def withdraw(text):
            calls.append(text)
            self.assert_status(admin.delete(path + "/link"), 204)
            return ["name"]

        run_due(self.sessions, withdraw)
        self.assertEqual(len(calls), 1)
        with self.sessions.begin() as session:
            row = session.get(ReviewSchedule, 1)
            self.assertEqual(row.minutes, 60)
            self.assertEqual(row.checked, 0)
            row.next_run = 0
        self.assert_status(admin.put(path + "/link"), 200)
        run_due(self.sessions, lambda text: ["sexual"])
        page = admin.get("/admin/moderation?tab=ai").text
        self.assertIn("In public plan", page)
        self.assertIn("Sexual content", page)

    def test_drill_sharing_modes_are_independent(self):
        app = self.create_app()
        admin, owner, member, other = (app.test_client() for _ in range(4))
        for client, name in (
            (admin, "admin"),
            (owner, "owner"),
            (member, "member"),
            (other, "other"),
        ):
            self.account(name)
            self.sign_in(client, name)
        uid = owner.get("/api/account").json["user"]["id"]
        drill = self.drill("Shared skating")
        item = drill["id"]
        path = "/api/drills/" + item
        shares = path + "/shares"
        incoming = "/api/shared-drills"
        self.assert_status(owner.put(path, json=drill), 204)
        self.assert_status(other.post(shares, json={"username": "member"}), 404)
        self.assert_status(owner.post(shares, json={"username": "owner"}), 400)
        for _ in range(2):
            self.assert_status(owner.post(shares, json={"username": "member"}), 204)
        (recipient,) = owner.get(shares).json["recipients"]
        self.assertEqual(recipient["username"], "member")
        self.assertIsNone(owner.get(path + "/link").json["token"])
        self.assertEqual(other.get(incoming).json["drills"], [])
        self.assertEqual(member.get(incoming).json["drills"][0]["drill"]["title"], "Shared skating")
        self.assert_status(member.put(path + "/link"), 404)
        target = dict(owner=uid, drill=item, reason="Check private drill")
        self.assert_status(other.post("/api/content-reports", json=target), 404)
        self.assert_status(member.post("/api/content-reports", json=target), 204)
        report = re.search('data-report="([^"]+)"', admin.get("/admin/moderation").text)[1]
        decision = dict(
            report=report, kind="drills", owner=uid, item=item, reason="Review for privacy"
        )

        def act(action):
            return admin.post("/api/admin/moderation", json=decision | dict(action=action))

        self.assert_status(act("inspect"), 200)
        self.assert_status(act("hold"), 204)
        self.assertEqual(member.get(incoming).json["drills"], [])
        self.assert_status(owner.post(shares, json={"username": "other"}), 404)
        self.assert_status(act("restore"), 204)
        token = owner.put(path + "/link").json["token"]
        self.assertEqual(owner.post(path + "/platform").json["status"], "pending")
        self.assertIn(item, admin.get("/admin/moderation?tab=links").text)
        self.assert_status(owner.delete(shares + "/" + recipient["id"]), 204)
        self.assertEqual(member.get(incoming).json["drills"], [])
        self.assert_status(act("inspect"), 404)
        self.assertEqual(owner.get(path + "/link").json["token"], token)
        self.assert_status(owner.delete(path + "/link"), 204)
        self.assertEqual(owner.get(path + "/platform").json["status"], "pending")
        owner.post(shares, json={"username": "member"})
        self.assert_status(member.delete(incoming + "/" + uid + "/" + item), 204)
        self.assertEqual(owner.get(shares).json["recipients"], [])
        owner.post(shares, json={"username": "member"})
        self.assert_status(owner.delete(path), 204)
        self.assertEqual(member.get(incoming).json["drills"], [])

    def test_notification_delivery_and_privacy(self):
        from hockeyplanner.database import Notification
        from hockeyplanner.email_tasks import EmailDeliveryError, EmailNotSubmitted
        from hockeyplanner.notifications import deliver

        app = self.create_app()
        admin, owner, guest = (app.test_client() for _ in range(3))
        self.account("admin")
        uid = self.account("owner")
        Accounts(self.sessions).set_locale(uid, "fr-CA")
        self.sign_in(admin, "admin")
        self.sign_in(owner, "owner")
        for url in ["/api/notifications", "/api/admin/notifications"]:
            self.assert_status(guest.get(url), 401)
        self.assert_status(owner.get("/api/admin/notifications"), 403)
        for client, url in [(owner, "/notifications"), (admin, "/admin/notifications")]:
            self.assertIn("noindex", client.get(url).headers["X-Robots-Tag"])
        drill = self.drill("Passes")
        path = "/api/drills/" + drill["id"]
        self.assert_status(owner.put(path, json=drill), 204)
        owner.put(path + "/link")
        fingerprint = re.search(
            'data-fingerprint="([a-f0-9]+)"', admin.get("/admin/moderation?tab=links").text
        )[1]
        data = dict(
            owner=owner.get("/api/account").json["user"]["id"],
            kind="drills",
            item=drill["id"],
            fingerprint=fingerprint,
            reason="Internal only",
            message="Remove names",
        )

        def act(action, inform=True):
            self.assert_status(
                admin.post("/api/admin/moderation", json=dict(data, action=action, inform=inform)),
                204,
            )

        act("hold", False)
        act("restore", False)
        act("revoke")
        inbox = "/api/notifications"
        tracking = "/api/admin/notifications?user=own"
        (row,) = owner.get(inbox).json["items"]
        self.assertEqual(row["message"], "Remove names")
        self.assertNotIn("Internal only", owner.get(inbox).text)
        self.assertNotIn("Remove names", admin.get(tracking).text)
        self.assertEqual(row["target"], "editor/" + drill["id"])
        mark = f"{inbox}/{row['id']}/read"
        self.assert_status(admin.post(mark), 204)
        self.assertEqual(owner.get(inbox).json["unread"], 1)
        self.assert_status(owner.post(mark), 204)
        self.assertIsNotNone(admin.get(tracking).json["items"][0]["read"])
        self.assertIsNone(owner.get(inbox).json["banner"])

        def rejected(*args, **options):
            raise EmailNotSubmitted()

        deliver(self.sessions, rejected)
        with self.sessions.begin() as session:
            notice = session.get(Notification, row["id"])
            self.assertEqual(notice.mail, "queued")
            notice.scheduled = 0
        sent = []
        for _ in range(2):
            deliver(self.sessions, lambda *args, **options: sent.append((*args, options)))
        (mail,) = sent
        self.assertEqual(mail[0], "owner@example.com")
        self.assertIn("révoqué", mail[1])
        self.assertIn("/notifications", mail[2])
        self.assertIn("Remove names", mail[2])
        self.assertIn("Remove names", mail[3]["html"])
        self.assertNotIn("Internal only", str(mail[:3]) + mail[3]["html"])
        cid, image = mail[3]["inline_jpeg"]
        self.assertIn("cid:" + cid, mail[3]["html"])
        self.assertTrue(image.startswith(b"\xff\xd8"))
        (tracked,) = admin.get(tracking + "&mail=sent").json["items"]
        self.assertEqual(tracked["attempts"], 2)
        self.assertTrue(tracked["sent"])
        group = admin.post("/api/groups", json={"name": "U13"}).json["id"]
        for _ in range(2):
            admin.post(f"/api/groups/{group}/members", json={"username": "owner"})
            owner.post(path + "/shares", json={"username": "admin"})
        self.assertEqual(owner.get(inbox).json["unread"], 1)
        self.assertEqual(admin.get(inbox + "?category=sharing").json["unread"], 1)

        def uncertain(*args, **options):
            raise EmailDeliveryError()

        deliver(self.sessions, uncertain)
        deliver(self.sessions, lambda *args: sent.append(args))
        self.assertEqual(len(sent), 1)
        retry = f"/api/admin/notifications/{row['id']}/retry"
        self.assert_status(owner.post(retry), 403)
        self.assert_status(admin.post(retry), 409)
        self.assertEqual(len(admin.get(tracking + "&mail=unknown").json["items"]), 1)
        self.assert_status(owner.post(inbox + "/read"), 204)
        self.assertEqual(owner.get(inbox + "?status=unread").json["items"], [])

    def test_moderation_public_links_and_audit(self):
        app = self.create_app()
        admin, owner, guest = (app.test_client() for _ in range(3))
        self.account("admin")
        self.account("owner")
        self.sign_in(admin, "admin")
        self.sign_in(owner, "owner")
        uid = owner.get("/api/account").json["user"]["id"]
        path = "/admin/moderation"
        action = "/api/admin/moderation"
        self.assert_status(guest.get(path), 401)
        self.assert_status(owner.get(path), 403)
        self.assert_status(owner.post(action, json={}), 403)
        drill = self.drill("Private drill")
        item = drill["id"]
        api = "/api/drills/" + item
        self.assert_status(owner.put(api, json=drill), 204)
        decision = dict(kind="drills", owner=uid, item=item, reason="Review for privacy")
        self.assert_status(admin.post(action, json=decision | {"action": "inspect"}), 404)
        token = owner.put(api + "/link").json["token"]
        url = f"/share/{token}/drill/{item}"
        self.assertIn("Report this content", guest.get(url).text)
        page = admin.get(path + "?tab=links")
        self.assertIn("Private drill", page.text)
        self.assertNotIn(token, page.text)
        self.assertIn("noindex", page.headers["X-Robots-Tag"])
        decision["fingerprint"] = re.search('data-fingerprint="([a-f0-9]+)"', page.text)[1]
        self.assert_status(
            guest.post("/api/content-reports", json=dict(token=token, reason="Reported example")),
            204,
        )
        self.assertIn("Reported example", admin.get(path).text)
        self.assert_status(
            admin.post(action, json=decision | dict(action="inspect", reason="")), 400
        )
        self.assertEqual(
            admin.post(action, json=decision | dict(action="inspect")).json["drills"][0]["title"],
            "Private drill",
        )
        self.assertIn("Review for privacy", admin.get(path + "?tab=views").text)
        self.assert_status(admin.post(action, json=decision | dict(action="warn")), 204)
        self.assertIn("Review for privacy", owner.get("/editor").text)
        self.assertNotIn("Review for privacy", guest.get("/").text)
        self.assert_status(admin.post(action, json=decision | dict(action="hold")), 204)
        self.assert_status(guest.get(url), 404)
        self.assert_status(owner.put(api + "/link"), 404)
        self.assertIn("Private drill", owner.get("/api/library").text)
        self.assertIn(item, admin.get(path + "?tab=holds").text)
        self.assert_status(admin.post(action, json=decision | dict(action="restore")), 204)
        self.assert_status(guest.get(url), 200)
        self.assert_status(admin.post(action, json=decision | dict(action="revoke")), 204)
        self.assert_status(guest.get(url), 404)
        self.assertIn(item, admin.get(path + "?tab=actions").text)
        self.assert_status(owner.put(api + "/link"), 200)
        self.assert_status(admin.post(action, json=decision | dict(action="revoke")), 404)

    def test_publication_quarantine_preserves_link_and_hides_catalog(self):
        from hashlib import sha256

        app = self.create_app()
        admin, guest = app.test_client(), app.test_client()
        self.account("admin")
        self.sign_in(admin, "admin")
        uid = admin.get("/api/account").json["user"]["id"]
        source = self.drill("Official test drill")
        path = "/api/drills/" + source["id"]
        self.assert_status(admin.put(path, json=source), 204)
        self.assert_status(admin.post(path + "/platform"), 200)
        (submission,) = Library(self.sessions).platform_submissions()
        item = submission["drill"]["id"]
        self.assert_status(
            admin.post(
                f"/api/admin/platform-drills/{uid}/{item}/review",
                json=dict(revision=submission["revision"], approve=True),
            ),
            204,
        )
        platform = f"/api/platform-drills/{uid}/{item}"
        token = admin.get(platform + "/link").json["token"]
        url = f"/share/{token}/drill/{item}"
        data = dict(
            kind="platform",
            owner=uid,
            item=item,
            reason="Review publication",
            fingerprint=sha256(token.encode()).hexdigest(),
        )
        self.assertIn(token, guest.get("/sitemap.xml").text)
        self.assertIn(item, admin.get("/admin/moderation?tab=links").text)
        self.assert_status(
            admin.post("/api/admin/moderation", json=data | dict(action="hold")), 204
        )
        self.assert_status(guest.get(url), 404)
        self.assertNotIn(token, guest.get("/sitemap.xml").text)
        self.assertNotIn(item, guest.get("/drill-library").text)
        self.assertEqual(admin.get("/api/library").json["platform_drills"], [])
        self.assert_status(admin.get(platform + "/link"), 404)
        self.assert_status(admin.post(platform + "/copy", json={"id": str(uuid4())}), 404)
        self.assert_status(
            admin.post("/api/admin/moderation", json=data | dict(action="restore")), 204
        )
        self.assert_status(guest.get(url), 200)
        self.assertIn(token, guest.get("/sitemap.xml").text)

    def test_moderation_requires_an_active_report_for_private_shares(self):
        app = self.create_app()
        admin, owner, member, guest = (app.test_client() for _ in range(4))
        for client, name in ((admin, "admin"), (owner, "owner"), (member, "member")):
            self.account(name)
            self.sign_in(client, name)
        uid = owner.get("/api/account").json["user"]["id"]
        item = str(uuid4())
        plan = dict(name="Private practice", id=item, activities=[self.drill()])
        path = "/api/plans/" + item
        self.assert_status(owner.put(path, json=plan), 200)
        target = dict(plan=item, owner=uid, reason="Report this plan")
        reports = "/api/content-reports"
        action = "/api/admin/moderation"
        self.assert_status(guest.post(reports, json=target), 403)
        self.assert_status(member.post(reports, json=target), 404)
        owner.post(path + "/shares", json={"username": "member"})
        group_id = owner.post("/api/groups", json={"name": "Coaches"}).json["id"]
        group = "/api/groups/" + group_id
        owner.post(group + "/members", json={"username": "member"})
        member.post(group + "/invitation")
        owner.put(group + "/plans/" + item)
        self.assert_status(member.post(reports, json=target), 204)
        decision = dict(owner=uid, item=item, kind="plans", reason="Investigate report")
        self.assert_status(admin.post(action, json=decision | dict(action="inspect")), 404)
        inbox = "/admin/moderation"
        decision["report"] = re.search('data-report="([^"]+)"', admin.get(inbox).text)[1]
        self.assertEqual(
            admin.post(action, json=decision | dict(action="inspect")).json["name"], plan["name"]
        )
        self.assert_status(admin.post(action, json=decision | dict(action="hold")), 204)
        self.assertNotIn(item, member.get("/api/shared-plans").text)
        self.assertNotIn(item, member.get(group).text)
        self.assert_status(member.get(f"{group}/plans/{uid}/{item}"), 404)
        self.assert_status(admin.post(action, json=decision | dict(action="restore")), 204)
        self.assertIn(item, member.get("/api/shared-plans").text)
        self.assertIn(item, member.get(group).text)
        self.assert_status(admin.post(action, json=decision | dict(action="unshare")), 204)
        self.assert_status(admin.post(action, json=decision | dict(action="inspect")), 404)
        self.assert_status(admin.post(action, json=decision | dict(action="close")), 204)
        self.assertIn("Report this plan", admin.get(inbox + "?tab=closed").text)
        self.assert_status(member.post(reports, json=target | dict(group=group_id)), 204)
        decision["report"] = re.search('data-report="([^"]+)"', admin.get(inbox).text)[1]
        self.assert_status(admin.post(action, json=decision | dict(action="unshare")), 204)
        self.assertNotIn(item, member.get(group).text)
        self.assertIn(item, owner.get("/api/library").text)

    def test_suspension_can_revoke_links_and_outgoing_shares_independently(self):
        app = self.create_app()
        admin, owner, member, guest = (app.test_client() for _ in range(4))
        for name, client in (("admin", admin), ("coach", owner), ("member", member)):
            self.account(name)
            self.sign_in(client, name)
        uid = owner.get("/api/account").json["user"]["id"]
        account = f"/api/admin/users/{uid}"
        active = {"role": "user", "enabled": True}
        suspended = active | {"enabled": False}
        self.assert_status(admin.put(account, json=active | {"revoke_shares": True}), 400)
        drill = self.drill()
        plan = {
            "id": str(uuid4()),
            "name": "Practice",
            "activities": [drill | {"duration_minutes": 8}],
        }
        dpath = f"/api/drills/{drill['id']}"
        path = f"/api/plans/{plan['id']}"
        self.assert_status(owner.put(dpath, json=drill), 204)
        self.assert_status(owner.put(path, json=plan), 200)
        group = "/api/groups/" + owner.post("/api/groups", json={"name": "Staff"}).json["id"]
        self.assert_status(owner.post(group + "/members", json={"username": "member"}), 204)
        self.assert_status(member.post(group + "/invitation"), 204)
        shared = f"{group}/plans/{uid}/{plan['id']}"
        direct = f"/api/shared-plans/{uid}/{plan['id']}/link"
        for links, shares in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(links=links, shares=shares):
                token = owner.put(path + "/link").json["token"]
                drill_token = owner.put(dpath + "/link").json["token"]
                self.assert_status(owner.post(path + "/shares", json={"username": "member"}), 204)
                self.assert_status(owner.put(group + "/plans/" + plan["id"]), 204)
                self.assert_status(member.get(shared), 200)
                self.assert_status(member.get(direct), 200)
                changes = suspended | {"revoke_public_links": links, "revoke_shares": shares}
                self.assert_status(admin.put(account, json=changes), 200)
                self.assert_status(owner.get("/api/library"), 401)
                self.assert_status(
                    owner.post("/api/login", json={"identifier": "coach", "password": PASSWORD}),
                    401,
                )
                for state in ("suspended", "reactivated"):
                    if state == "reactivated":
                        self.assert_status(admin.put(account, json=active), 200)
                        self.assert_status(owner.get("/api/library"), 401)
                        self.sign_in(owner, "coach")
                    self.assert_status(guest.get("/share/" + token), 404 if links else 200)
                    self.assert_status(
                        guest.get(f"/share/{drill_token}/drill/{drill['id']}"),
                        404 if links else 200,
                    )
                    self.assert_status(member.get(direct), 404 if shares else 200)
                    self.assert_status(member.get(shared), 404 if shares else 200)
                self.assertEqual(owner.get("/api/library").json["plans"][0]["id"], plan["id"])

    def test_drill_translations_in_library_plans_and_shares(self):
        app = self.create_app()
        coach_id = self.account("coach")
        coach = app.test_client()
        self.sign_in(coach, "coach")
        drill = {
            "id": str(uuid4()),
            "items": [],
            "original_language": "fr",
            "translations": {
                "fr": {"title": "Sortie", "description": "**Glisser**"},
                "en": {"title": "Breakout", "description": "**Skate**"},
            },
        }
        path = f"/api/drills/{drill['id']}"
        self.assert_status(coach.put(path, json=drill), 204)
        (entry,) = coach.get("/api/library").json["drills"]
        self.assertEqual(entry["title"], "Breakout")
        self.assertEqual(entry["translations"], drill["translations"])
        plan = {"id": str(uuid4()), "name": "Practice", "activities": [entry]}
        result = coach.put(f"/api/plans/{plan['id']}", json=plan)
        self.assertEqual(result.json["activities"][0]["title"], "Breakout")
        with self.sessions() as session:
            for record in session.query(LibraryRecord).filter_by(owner_id=coach_id):
                data = json.loads(record.body)
                saved = data["activities"][0] if record.collection == "plans" else data
                self.assertEqual(saved["translations"], drill["translations"])
                self.assertNotIn("title", saved)
                self.assertNotIn("description", saved)
        coach.post("/language", data={"language": "fr-CA", "next": "/drills"})
        library = coach.get("/api/library").json
        self.assertEqual(library["drills"][0]["description"], "**Glisser**")
        self.assertEqual(library["plans"][0]["activities"][0]["title"], "Sortie")
        token = coach.put(path + "/link").json["token"]
        guest = app.test_client()
        for language, text in drill["translations"].items():
            preview = guest.post(
                "/api/shared-plans/preview",
                json={"token": token, "drill_id": drill["id"]},
                headers={"Accept-Language": language},
            )
            self.assert_status(preview, 200)
            self.assertEqual(preview.json["plan"]["name"], text["title"])
        drill["original_language"] = "en"
        del drill["translations"]["fr"]
        self.assert_status(coach.put(path, json=drill), 204)
        self.assertEqual(coach.get("/api/library").json["drills"][0]["title"], "Breakout")

    def test_free_drill_limit_allows_updates_at_capacity(self):
        app = self.create_app()
        self.account("admin")
        self.account("coach")
        coach = app.test_client()
        self.sign_in(coach, "coach")

        for _ in range(20):
            drill = self.drill()
            self.assert_status(coach.put(f"/api/drills/{drill['id']}", json=drill), 204)

        extra = self.drill()
        response = coach.put(f"/api/drills/{extra['id']}", json=extra)
        self.assert_status(response, 409)
        self.assertEqual(response.json["capacity"]["limit"], 20)
        self.assert_status(
            coach.put(f"/api/drills/{drill['id']}", json=drill | {"title": "Updated"}), 204
        )

        admin = app.test_client()
        self.sign_in(admin, "admin")
        path = "/api/admin/plan-limits"
        limits = {"drills": 1, "plans": 1}
        self.assert_status(coach.put(path, json=limits), 403)
        self.assert_status(admin.put(path, json=limits | {"drills": 0}), 400)
        self.assert_status(admin.put(path, json=limits), 204)
        self.assertIn(b'id="max-drills"', admin.get("/admin/limits").data)
        self.assertEqual(Library(self.sessions).free_limits(), limits)
        self.assertEqual(
            coach.put(f"/api/drills/{extra['id']}", json=extra).json["capacity"]["limit"], 1
        )
        self.assert_status(
            coach.put(f"/api/drills/{drill['id']}", json=drill | {"title": "Still editable"}), 204
        )
        plan = {"id": str(uuid4()), "name": "Practice", "activities": [drill]}
        self.assert_status(coach.put(f"/api/plans/{plan['id']}", json=plan), 200)
        extra_plan = plan | {"id": str(uuid4())}
        response = coach.put(f"/api/plans/{extra_plan['id']}", json=extra_plan)
        self.assert_status(response, 409)
        self.assertEqual(response.json["capacity"]["limit"], 1)

    def test_only_staff_can_update_a_published_drill_in_place(self):
        self.account("admin")
        self.account("coach")
        app = self.create_app()
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        original = self.drill("Sortie")
        path = f"/api/drills/{original['id']}"
        self.assert_status(coach.put(path, json=original), 204)
        self.assert_status(coach.post(path + "/platform"), 200)
        (submission,) = Library(self.sessions).platform_submissions()
        owner = submission["ownerId"]
        uid = submission["drill"]["id"]
        review = f"/api/admin/platform-drills/{owner}/{uid}/review"
        self.assert_status(
            admin.post(review, json={"revision": submission["revision"], "approve": True}), 204
        )

        platform = f"/api/platform-drills/{owner}/{uid}"
        token = coach.get(platform + "/link").json["token"]
        self.assert_status(coach.post(platform + "/copy", json={"id": str(uuid4())}), 201)
        (linked,) = coach.get("/api/library").json["platform_drills"]
        plan = {"id": str(uuid4()), "name": "Practice", "activities": [linked]}
        self.assert_status(coach.put(f"/api/plans/{plan['id']}", json=plan), 200)
        stem = f"/admin/published-drills/{owner}/{uid}"
        page = admin.get(stem + "/edit")
        self.assert_status(page, 200)
        self.assertIn(b"data-editing-publication", page.data)
        self.assertIn(b"data-edit-published", admin.get("/drills").data)
        revision = re.search(r'data-editorial-revision="([0-9a-f]+)"', page.text)[1]
        linked["translations"]["en"] = {"title": "Breakout", "description": "**Skate**"}
        linked["items"] = [{"type": "cone", "x": 55, "y": 80}]
        edit = {"revision": revision, "drill": linked}
        api = "/api" + stem
        self.assert_status(guest.put(api, json=edit), 401)
        self.assertNotIn(b"data-edit-published", coach.get("/drills").data)
        self.assert_status(coach.get(stem + "/edit"), 403)
        self.assert_status(coach.put(api, json=edit), 403)
        self.assert_status(admin.put(api, json=edit | {"drill": original}), 400)
        self.assert_status(
            admin.put(f"/api/admin/users/{owner}", json={"role": "editorial", "enabled": True}), 200
        )
        self.assertIn(b"data-edit-published", coach.get("/drills").data)
        self.assert_status(coach.get(stem + "/edit"), 200)
        result = coach.put(api, json=edit)
        self.assert_status(result, 200)
        self.assertNotEqual(revision, result.json["revision"])
        self.assert_status(admin.put(api, json=edit), 409)
        self.assertIn(b"Breakout", guest.get(f"/share/{token}/drill/{uid}").data)
        data = coach.get("/api/library").json
        self.assertEqual(data["platform_drills"][0]["platformAuthor"], "coach")
        self.assertEqual(data["platform_drills"][0]["translations"], linked["translations"])
        self.assertEqual(data["plans"][0]["activities"][0]["items"], linked["items"])
        self.assertEqual({d["title"] for d in data["drills"]}, {"Sortie", "Copie de : Sortie"})

    def test_platform_drills_are_read_only_and_copies_are_independent(self):
        app = self.create_app()
        self.account("admin")
        self.account("coach")
        owner, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(owner, "admin")
        self.sign_in(coach, "coach")

        original = self.drill()
        path = f"/api/drills/{original['id']}"
        owner_id = owner.get("/api/account").json["user"]["id"]
        self.assert_status(owner.put(path, json=original), 204)
        self.assert_status(coach.post(path + "/platform"), 404)
        self.assert_status(owner.post(path + "/platform"), 200)
        (submission,) = Library(self.sessions).platform_submissions()
        platform_id = submission["drill"]["id"]
        self.assertNotEqual(platform_id, original["id"])
        review = f"/api/admin/platform-drills/{owner_id}/{platform_id}/review"
        self.assert_status(
            owner.post(review, json={"revision": submission["revision"], "approve": True}), 204
        )
        self.assert_status(coach.put(f"/api/drills/{platform_id}", json=submission["drill"]), 403)
        self.assertIn(b'id="activity-count">2</span>', owner.get("/editor").data)
        personal_library = coach.get("/drills")
        self.assertIn(b'id="activity-count">1</span>', personal_library.data)
        self.assertIn(b'<dialog id="plan-viewer"', personal_library.data)
        self.assertIn(b"data-preview-pdf>PDF</button>", personal_library.data)
        self.assertIn(b"data-preview-png>PNG</button>", personal_library.data)

        token = coach.get(f"/api/platform-drills/{owner_id}/{platform_id}/link").json["token"]
        platform = f"/api/platform-drills/{owner_id}/{platform_id}"
        preview_path = f"/share/{token}/drill/{platform_id}"
        private_drill = self.drill() | {"title": "Unpublished drill"}
        self.assert_status(owner.put(f"/api/drills/{private_drill['id']}", json=private_drill), 204)
        catalog = guest.get("/drill-library")
        self.assert_status(catalog, 200)
        self.assertIn(f'href="{preview_path}?from_library=1"'.encode(), catalog.data)
        self.assertIn(b'<header class="welcome-header">', catalog.data)
        self.assertIn(b'class="welcome-sign-in" href="/login"', catalog.data)
        self.assertIn(b'href="/#about"', catalog.data)
        self.assertNotIn(b'class="welcome-sign-in"', coach.get("/drill-library").data)
        self.assertNotIn(b"Original author:", catalog.data)
        self.assertIsNone(coach.get("/api/library").json["platform_drills"][0]["platformAuthor"])
        self.assertIn(b"data-free-pdf", catalog.data)
        self.assertNotIn(b"Unpublished drill", catalog.data)
        self.assertIn(b'href="/drill-library"', guest.get("/").data)
        sitemap = guest.get("/sitemap.xml").data
        self.assertIn(b"https://hockeyplanner.ca/drill-library", sitemap)
        canonical = f"https://hockeyplanner.ca{preview_path}".encode()
        self.assertIn(canonical, sitemap)
        self.assertNotIn(private_drill["id"].encode(), sitemap)
        self.assertNotIn(b"Disallow: /share/", guest.get("/robots.txt").data)
        preview = guest.get(preview_path)
        self.assert_status(preview, 200)
        self.assertIn(b'href="https://creativecommons.org/licenses/by/4.0/"', preview.data)
        self.assertIn(b'cc-by-badge.png" width="60" height="21"', preview.data)
        self.assertIn(b"<span>CC BY 4.0</span>", preview.data)
        self.assertNotIn(b"Original author:", preview.data)
        self.assertIn(b'rel="canonical" href="' + canonical + b'"', preview.data)
        self.assertNotIn(b'id="plan-viewer-exit-link"', preview.data)
        library_preview = guest.get(preview_path + "?from_library=1")
        self.assert_status(library_preview, 200)
        self.assertIn(
            b'id="plan-viewer-exit-link" class="button-link plan-viewer-exit" '
            b'href="/drill-library"',
            library_preview.data,
        )
        self.assertIn(
            b'data-exit-label="Exit Fullscreen" hidden>Enter Fullscreen', library_preview.data
        )
        self.assertIn(b'href="/drill-library">Exit preview', library_preview.data)
        self.assertIn(b'rel="canonical" href="' + canonical + b'"', library_preview.data)
        account_preview = coach.get(preview_path + "?from_library=account")
        self.assert_status(account_preview, 200)
        self.assertEqual(account_preview.data.count(b"data-preview-copy"), 2)
        self.assertIn(b"data-preview-pdf>PDF</button>", account_preview.data)
        self.assertIn(b"data-preview-png>PNG</button>", account_preview.data)
        self.assertNotIn(b"data-preview-copy", preview.data)
        self.assertIn(f'href="/login?next={preview_path}"'.encode(), preview.data)
        self.assertIn(
            b'id="plan-viewer-exit-link" class="button-link plan-viewer-exit" href="/drills"',
            account_preview.data,
        )
        self.assertIn(
            b'href="/drill-library">Exit preview',
            guest.get(preview_path + "?from_library=account").data,
        )
        editor = owner.get(f"/editor/{original['id']}")
        self.assertNotIn(b"<span>CC BY 4.0</span>", editor.data)
        self.assertLess(editor.data.index(b'id="pdf"'), editor.data.index(b'id="png"'))
        self.assertLess(
            editor.data.index(b"data-preview-pdf"), editor.data.index(b"data-preview-png")
        )
        self.assertIn(b'<button type="submit" class="plan-viewer-exit"', editor.data)
        self.assertIn(b"data-preview-pdf>PDF</button>", editor.data)
        self.assertIn(b"data-preview-png>PNG</button>", editor.data)
        self.assertNotIn(b"data-preview-copy", editor.data)
        self.assertNotIn(b'id="plan-viewer-exit-link"', editor.data)
        self.assertNotIn("X-Robots-Tag", preview.headers)
        self.assertIn(b"data-free-pdf", preview.data)
        self.assertNotIn(b'id="accept-plan-link"', preview.data)
        copy_id = str(uuid4())
        self.assert_status(coach.post(platform + "/copy", json={"id": copy_id}), 201)
        (copy,) = coach.get("/api/library").json["drills"]
        self.assertEqual(copy["id"], copy_id)
        self.assertEqual(copy["title"], f"Copie de : {original['title']}")
        self.assertNotIn("platformSource", copy)
        self.assert_status(
            coach.put(
                f"/api/drills/{copy_id}",
                json=copy | {"translations": {"fr": {"title": "My drill"}}},
            ),
            204,
        )
        published = next(
            drill
            for drill in owner.get("/api/library").json["drills"]
            if drill["id"] == original["id"]
        )
        self.assertEqual(published["title"], original["title"])
        self.assert_status(owner.delete(path + "/platform"), 405)
        management = f"/api/admin/platform-drills/{owner_id}/{platform_id}"
        self.assert_status(coach.delete(management), 403)
        self.assert_status(owner.delete(management), 204)
        self.assertNotIn(preview_path.encode(), guest.get("/drill-library").data)
        self.assertNotIn(canonical, guest.get("/sitemap.xml").data)
        self.assert_status(guest.get(preview_path), 404)

    def test_editorial_copy_can_be_edited_independently_and_preserves_attribution(self):
        self.account("admin")
        self.account("coach")
        app = self.create_app()
        admin, coach, guest = (app.test_client() for _ in range(3))
        self.sign_in(admin, "admin")
        self.sign_in(coach, "coach")
        drill = self.drill() | {"title": "Review my drill"}
        path = f"/api/drills/{drill['id']}"
        self.assert_status(coach.put(path, json=drill), 204)
        self.assert_status(coach.post(path + "/platform"), 200)
        self.assertEqual(coach.post(path + "/platform").json["status"], "pending")
        self.assert_status(coach.delete(path + "/platform"), 405)
        self.assertEqual(coach.get(path + "/platform").json["status"], "pending")
        self.assertIn(b'<button id="share-platform"', coach.get(f"/editor/{drill['id']}").data)
        self.assertNotIn(b"Review my drill", guest.get("/drill-library").data)
        (item,) = Library(self.sessions).platform_submissions()
        stem = f"/admin/platform-drills/{item['ownerId']}/{item['drill']['id']}"
        edit = {
            "revision": item["revision"],
            "drill": {**item["drill"], "translations": {"fr": {"title": "Editorial revision"}}},
        }
        self.assert_status(coach.get(stem + "/edit"), 403)
        self.assertIn(b"Original author: coach", admin.get(stem + "/edit").data)
        self.assert_status(coach.put("/api" + stem, json=edit), 403)

        drill["title"] = "My private changes"
        self.assert_status(coach.put(path, json=drill), 204)
        self.assertIn(b"Review my drill", admin.get(stem + "/edit").data)
        result = admin.put("/api" + stem, json=edit)
        self.assert_status(result, 200)
        self.assert_status(admin.put("/api" + stem, json=edit), 409)
        self.assert_status(
            admin.post(
                "/api" + stem + "/review", json={"revision": item["revision"], "approve": True}
            ),
            409,
        )
        self.assert_status(
            admin.post(
                "/api" + stem + "/review",
                json={"revision": result.json["revision"], "approve": True},
            ),
            204,
        )
        self.assertNotIn(b"Editorial revision", admin.get("/admin/platform-drills").data)
        public_library = admin.get("/drill-library")
        self.assert_status(public_library, 200)
        self.assertIn(b"Editorial revision", public_library.data)
        self.assertNotIn(b"data-unpublish", public_library.data)
        self.assertIn(b'data-account-role="admin"', admin.get("/drills").data)
        self.assertIn(b'data-account-role="user"', coach.get("/drills").data)
        self.assertNotIn(b"data-unpublish", coach.get("/drill-library").data)
        self.assertNotIn(b"data-unpublish", guest.get("/drill-library").data)
        self.assert_status(admin.get("/admin/published-drills"), 404)
        self.assertEqual(coach.get("/api/library").json["drills"][0]["title"], "My private changes")
        self.assert_status(coach.delete(path), 204)
        catalog = guest.get("/drill-library").data
        self.assertIn(b"Editorial revision", catalog)
        self.assertIn(b"Original author: coach", catalog)
        self.assertNotIn(b"My private changes", catalog)
        self.assert_status(admin.put("/api" + stem, json=edit), 404)
        self.assert_status(admin.delete(f"/api/admin/users/{item['ownerId']}"), 204)
        self.assertIn(b"Original author: coach", guest.get("/drill-library").data)
        self.assert_status(
            admin.get(
                "/api/platform-drills" + stem.removeprefix("/admin/platform-drills") + "/link"
            ),
            200,
        )

    def test_existing_accounts_and_platform_snapshots_gain_public_uuids(self):
        owner_id = self.account("admin")
        coach_id = self.account("coach")
        original = self.drill()
        draft = original | {
            "id": str(uuid4()),
            "platformSource": {"ownerId": owner_id, "drillId": original["id"]},
        }
        plan = {"id": str(uuid4()), "name": "Existing plan", "activities": [draft]}

        with self.sessions.begin() as session:
            session.add_all(
                [
                    LibraryRecord(
                        owner_id=owner_id,
                        collection="drills",
                        id=original["id"],
                        body=json.dumps(original),
                    ),
                    LibraryRecord(
                        owner_id=coach_id, collection="plans", id=plan["id"], body=json.dumps(plan)
                    ),
                ]
            )
        with self.sessions.begin() as session:
            session.add(
                PlatformDrill(
                    owner_id=owner_id, drill_id=original["id"], token="legacy-platform-token"
                )
            )
        UserPublicIdentity.__table__.drop(self.sessions.kw["bind"])

        first = open_database(self.database)
        self.addCleanup(first.kw["bind"].dispose)
        second = open_database(self.database)
        self.addCleanup(second.kw["bind"].dispose)
        identity = Accounts(first).list_users()[0]
        self.assertEqual(identity.id, owner_id)
        self.assertEqual(identity.public_id.version, 4)
        self.assertEqual(Accounts(second).list_users()[0].public_id, identity.public_id)
        with second() as session:
            for record in session.query(LibraryRecord):
                stored = json.loads(record.body)
                drill = stored["activities"][0] if record.collection == "plans" else stored
                self.assertEqual(drill["original_language"], "fr")
                self.assertEqual(drill["translations"]["fr"]["title"], original["title"])
                self.assertNotIn("title", drill)
        data = Library(second).read(coach_id)
        self.assertEqual(data["platform_drills"][0]["original_language"], "fr")
        source = {"ownerId": str(identity.public_id), "drillId": original["id"]}
        self.assertEqual(data["platform_drills"][0]["platformSource"], source)
        self.assertEqual(data["plans"][0]["activities"][0]["platformSource"], source)

    def test_shared_plan_opens_for_guests_and_can_be_copied(self):
        app = self.create_app()
        self.account("owner")
        self.account("recipient")
        owner, recipient, guest = (app.test_client() for _ in range(3))
        self.sign_in(owner, "owner")
        owner_id = owner.get("/api/account").json["user"]["id"]
        self.sign_in(recipient, "recipient")

        drill = self.drill()
        plan = {
            "id": str(uuid4()),
            "name": "Practice plan",
            "activities": [drill | {"duration_minutes": 8}],
        }
        path = f"/api/plans/{plan['id']}"
        self.assert_status(owner.put(f"/api/drills/{drill['id']}", json=drill), 204)
        self.assert_status(owner.put(path, json=plan), 200)
        self.assert_status(
            owner.put(f"/api/drills/{drill['id']}", json=drill | {"title": "Updated drill"}), 204
        )
        link = owner.put(path + "/link")
        self.assert_status(link, 200)
        token = link.json["token"]
        preview = guest.get(f"/share/{token}/present")
        self.assert_status(preview, 200)
        self.assertEqual(preview.headers["X-Robots-Tag"], "noindex")
        self.assertNotIn(token.encode(), guest.get("/sitemap.xml").data)
        preview = guest.post("/api/shared-plans/preview", json={"token": token})
        self.assert_status(preview, 200)
        self.assertEqual(preview.json["plan"]["activities"][0]["duration_minutes"], 8)
        self.assertEqual(preview.json["plan"]["activities"][0]["title"], "Updated drill")
        self.assert_status(recipient.get(path + "/link"), 404)
        self.assert_status(recipient.get(f"/api/shared-plans/{owner_id}/{plan['id']}/link"), 404)
        self.assert_status(
            recipient.post(
                f"/api/shared-plans/{owner_id}/{plan['id']}/copy",
                json={"id": str(uuid4())},
            ),
            404,
        )
        self.assert_status(recipient.post("/api/shared-plans/claim", json={"token": token}), 204)

        copy_id = str(uuid4())
        self.assert_status(
            recipient.post(f"/api/shared-plans/{owner_id}/{plan['id']}/copy", json={"id": copy_id}),
            201,
        )
        library = recipient.get("/api/library").json
        (copy,) = library["plans"]
        (copied_drill,) = library["drills"]
        self.assertEqual(copied_drill["title"], "Copie de : Updated drill")
        self.assertEqual(copy["id"], copy_id)
        self.assertNotEqual(copied_drill["id"], drill["id"])
        self.assertEqual(copy["activities"][0]["id"], copied_drill["id"])
        self.assertEqual(copy["activities"][0]["duration_minutes"], 8)
        self.assertNotIn("duration_minutes", copied_drill)
