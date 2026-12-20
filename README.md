# Hockey Planner

Plan hockey drills with an interactive rink and a local drill library.

Flask serves each screen through a Jinja template that extends `base.html`. The interactive rink, drag-and-drop, PDF exports, and fullscreen viewer run in JavaScript. Public share links and PDF QR codes use the `/share/` routes.

## Run the application

From the project root, run these commands.

```sh
uv sync
uv run hockeyplanner
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in a modern browser. Create an account with a username, email address, and password. Then choose **Free** on the plan selection page. **Full Access** includes unlimited drills and practice plans, AI drill generation and bilingual translation. Free users can select **Upgrade plan** to compare plans. Full Access subscribers can manage their subscription in **Account Profile**. Switching to Free preserves saved content and applies the Free limits to new drills and plans. Sign in with either your username or your email address. If you have an older account without an email address, sign in with your username and add an email address when prompted. To change your email address later, click your name in the header. In PyCharm, you can also run `src/main.py` with the interpreter from the `.venv` folder.

Free accounts can save up to 20 drills and 3 practice plans. Editing a saved item does not use another slot, and deleting an item frees its slot. Copies of shared plans and their drills use slots in the recipient’s library.

## Run the tests

```sh
uv run --locked python -m pytest test
```

The tests use temporary SQLite databases and simulated email delivery.

### Pre-commit checks

Install the Git hook once per checkout.

```sh
uv sync --locked
uv run --locked pre-commit install
```

The hook runs Ruff and the full test suite before each commit. To run the same
checks manually, use `uv run --locked pre-commit run --all-files`.

## Translate the interface

English is the source language. Canadian French translations are maintained in
`src/hockeyplanner/translations/fr_CA/LC_MESSAGES/messages.po`. Refresh the
catalog when changing text in Python, Jinja, or JavaScript:

```sh
uv run --locked pybabel extract -k email_text:2 -F babel.cfg -o src/hockeyplanner/translations/messages.pot .
uv run --locked pybabel update -i src/hockeyplanner/translations/messages.pot -d src/hockeyplanner/translations
```

Review new and fuzzy translations in the `.po` file. The container build
compiles the catalog for Flask and generates a browser catalog from the same
source. To compile locally, run `uv run --locked python -m hockeyplanner.compile_i18n`.

## Create a drill

- Under **Layout**, choose **Full rink**, **Half rink**, or **Quarter rink**. The quarter-rink view crops both axes and extends past the horizontal midpoint enough to keep the entire goal and crease visible.
- Choose a marker and click the rink to place it. Click **Player** to see the teams. Blue is the default. Select **Team B** to place a red player. Use **Referee** to place an official. With **Select and Move**, Shift-click to select multiple players, then choose a color in **Player** to change them together. Use **Shot on goal** to mark where a shot begins.
- To mark the steps of a drill, choose **Step number**, select a number from 1 to 9, and click the rink.
- Choose a movement and a line shape. Drag from the starting point to the destination. When drawing a curve, move the pointer off the direct path to shape the bend. Choose **Freehand** to follow the pointer with a smoothed line.
- Use **Select and Move** to reposition or delete an item. When a goal is selected, use the rotation buttons to turn it in 15° increments. To move several items, drag from an empty area to draw a rectangle around them, then drag any selected item. Hold **Shift** to start the rectangle over an item. Undo and redo apply to changes on the rink.
- Enter a name and description. Click **Save Drill** to add the drill to the library or update the saved version.
- Use **PNG** or **PDF** to download the rink diagram with the drill name and description.

The application stores drills and plans in `data/hockeyplanner.sqlite3` on the machine running the server. Data is private to each account and remains available after you close the browser or restart the server. The first account created inherits the existing server library, including practice plans. Create that account on the computer before enabling network access. If you previously saved drills in your browser, open the updated app using the same address and browser profile and confirm ownership before importing records into the displayed account. Declining leaves the original browser data intact.

To access the same library from your phone, run `uv run hockeyplanner --host 0.0.0.0` on the computer and open `http://<computer-ip>:8000` on a phone connected to the same network. Sign in with the same account to access your data. The local development server uses HTTP. The container listens on 0.0.0.0:8000 and requires HTTPS for cookies, including when a reverse proxy terminates TLS. On public networks, serve the application through an HTTPS proxy and start it with `--secure-cookies`.

## Browse drills and plans

Use **Drill Library** in the header to browse saved drills and open them in the editor. **Practice Plans** shows your plans and the drills in each one.

## Build a practice plan

Open **Practice Plans**, click **New Plan**, enter a name, and select one or more saved drills in the order they should be run. You can reopen drills from the plan, change the selection, or delete the plan. Plans and drills are stored in the same application database.

Use **View Fullscreen** to present drills in the saved order. Use **Previous** and **Next** or the left and right arrow keys to navigate. Click **Exit Presentation** to return to the list.

## Delete your account

Open **Account Profile**, choose **Delete my account**, and enter your current password. Account deletion permanently removes your profile, drills, practice plans, and shares and ends all active sessions. Copies already saved by other users remain in their accounts.

## Administer accounts

The first account receives the `admin` role. Administrators manage roles, accounts, subscriptions, promotions, limits, system settings and security reports. The protected `admin` account cannot be removed, suspended or demoted. Other accounts start as `user`. Only an administrator can grant staff access.

The `editorial` role manages submissions, published drills, content reports, quarantine and removal. Editors can run AI reviews and track publication and moderation notifications. Only administrators can change the AI schedule. Both staff roles have Full Access for as long as they retain the role. On upgrade, the legacy privileged account named `admin` becomes an administrator and the other legacy privileged accounts become editors. Regular accounts are unchanged.

## Share plans

Click **Share** on a plan and enter the recipient’s username. The plan appears under **Shared with me** in the recipient’s account with read-only access. **Copy to My Account** saves an independent copy of the plan and each drill to the recipient’s library. The owner can revoke access to the original. The recipient can also remove it from **Shared with me**. Copies already saved remain available.

You can also create a share link from **Share**. Anyone with the link can preview the plan, present it in fullscreen, and print it without signing in. Recipients must sign in to accept the share or make an editable copy. Disabling the link prevents new recipients from accepting it. In the same dialog, use **Remove access** to revoke access for someone who has already accepted.

Drill and plan PDFs use portrait Letter paper and include the Hockey Planner logo and contact details. Free drill PDFs always include a public QR code, so save your changes before exporting. Full Access users can enable a public QR code by selecting **Add a public QR link to the PDF** in the editor. To add plan QR codes, enable the public link under **Share** on an owned practice plan. A shared plan PDF includes a QR code for the full plan and one for each drill. The drill code opens the fullscreen carousel at that drill, and the plan code starts at the first drill. A standalone drill code opens only that drill. These links work without an account. Plans shared with you include QR codes when their owner has enabled a public link. Export PDFs from a site address that recipients can reach.

To deactivate codes printed in plan PDFs, disable the public link in the practice plan's **Share** dialog.

## Configure account email

Registration and email changes require a six-digit code sent to the new address. The email contains a link to the confirmation page. Requests expire after 30 minutes. The app creates an account only after confirmation and keeps the existing address active until an email change is confirmed.

The sign-in page also lets users request a password reset at their registered email address. Reset links expire after 30 minutes and can be used once. Resetting a password signs out all existing sessions for the account.

If you do not already have a local `.env` file, copy the template.

```sh
cp -n .env-template .env
```

Fill in the values supplied by your SMTP provider, then start the application.

```sh
uv run --env-file .env hockeyplanner
```

Keep the `.env` file private. It is excluded from Git.

| Variable | Purpose |
| --- | --- |
| `HOCKEYPLANNER_PUBLIC_URL` | Public base URL for account emails, copied share links, and PDF QR codes. Defaults to `https://hockeyplanner.ca`. |
| `HOCKEYPLANNER_SMTP_HOST` | SMTP server hostname. |
| `HOCKEYPLANNER_SMTP_FROM` | Sender email address. |
| `HOCKEYPLANNER_SMTP_SECURITY` | `starttls` by default, or `ssl` for implicit TLS. |
| `HOCKEYPLANNER_SMTP_PORT` | Defaults to `587` for STARTTLS and `465` for implicit TLS. |
| `HOCKEYPLANNER_SMTP_USERNAME`, `HOCKEYPLANNER_SMTP_PASSWORD` | Credentials for an authenticated SMTP server. |

## Security reports

Edit `src/hockeyplanner/security.txt` to update the public contact or expiry date.
The app replaces `{public_root}` with the configured public URL including its trailing
slash. Rebuild and redeploy the container after editing the file.

The public contact at `/.well-known/security.txt` points to `/security-report` and
`/security-policy`. Review the contact information and renew the expiry in
`pages.py` before 2027-11-30. Keep the public URL on HTTPS.
Only active administrators can open
`/admin/security-reports`. The app stores messages in the application database
and queues an alert containing only the dashboard URL to the fallback administrator’s email
when available. Only the administrator can view and retry failed security alerts
under **Administration → Database and email → Failed emails**. Check the inbox
even if email delivery fails. SMTP operations use a 30-second timeout. A timeout
or disconnect before submission allows up to three attempts in total. Uncertain
deliveries cannot be retried from the dashboard. Reports and internal
notes remain stored until removed by the database operator.

The form uses Turnstile when configured and allows five attempts per client
address per ten minutes per application process. The proxy may share one address
across clients. The form, policy and dashboard use noindex and are omitted from
the sitemap. The contact file remains public.

## Cloudflare Turnstile

In Cloudflare, allow the exact hostname in `HOCKEYPLANNER_PUBLIC_URL` for your widget.
In the ignored local `.env` file set `HOCKEYPLANNER_TURNSTILE_SITE_KEY` and
`HOCKEYPLANNER_TURNSTILE_SECRET_KEY` without quotes. Refresh the Podman secrets and recreate
the pod as described below. Both values empty disables Turnstile for local development.
Supplying only one value prevents startup. Never put real values in `.env-template`.

Registration and password reset requests require verification. Sign-in requires it after
three failures within the existing one-minute window per client address and application
process. Clients behind a reverse proxy may share that address. The server checks the
widget action and hostname and rejects protected requests if verification is unavailable.

## Google Analytics 4

Set `HOCKEYPLANNER_GA_MEASUREMENT_ID` in `.env` to your web stream's Measurement ID (for example, `G-XXXXXXXXXX`), then restart the app. Analytics runs only for signed-out visitors on the home and membership pages without query parameters or URL fragments.

For Google Tag Manager, set `HOCKEYPLANNER_GTM_CONTAINER_ID` to your `GTM-…` container ID. On the same eligible pages, the app loads that container at the top of the HTML head instead of the direct GA4 integration. Configure and publish the GA4 tag in the container.

For the direct GA4 integration, turn off Enhanced Measurement on the stream because the app sends page views explicitly. After configuration, visit an eligible page and check the GA4 Realtime report.

## Deploy with Podman

The [deployment manifest](deploy/hockeyplanner.yaml) declares one Podman pod named `hockeyplanner` with separate web and PostgreSQL containers. The web app connects to the database over the shared pod's loopback interface. PostgreSQL stores its data in the named volume `hockeyplanner-postgres-data`, and the pod publishes application port `8000`.

From the project root, create `.env` from `.env-template` if needed, and configure the public URL and SMTP settings. Then run:

```sh
python3 deploy/configure-secrets.py
podman network exists hockeyplanner || podman network create hockeyplanner
podman build -t localhost/hockeyplanner:latest .
podman kube play --network hockeyplanner deploy/hockeyplanner.yaml
podman pod ps
podman logs hockeyplanner-web
```

Open the app at [http://127.0.0.1:8000](http://127.0.0.1:8000). For a LAN-only deployment, you can set `HOCKEYPLANNER_PUBLIC_URL` to an address recipients can reach.

After editing `.env`, run `python3 deploy/configure-secrets.py` again and recreate the pod with `podman kube play --replace --network hockeyplanner deploy/hockeyplanner.yaml`. The configuration script preserves the database passwords on subsequent runs. Keep the PostgreSQL volume when replacing the pod.

To enable **Generate with AI** for Full Access subscribers and staff, set `HOCKEYPLANNER_OPENAI_API_KEY` in the deployment environment. Optionally set `HOCKEYPLANNER_OPENAI_MODEL` to a model that supports Structured Outputs and image inputs. The app sends the generation prompt, any attached reference image, and up to three public drill examples to OpenAI. Review and apply the generated diagram or Markdown description in the editor, then save the drill normally.

Under **Description languages**, choose the active language or **French and English**. To keep the diagram, select **Improve the description only**. When a description exists, you can also translate it directly in either direction without writing a prompt. Direct translation sends only the source title, description and language pair to OpenAI. The preview lets you choose which changes to apply. Replacing an existing translation requires selecting its checkbox, and existing titles are preserved.

AI instructions are in `src/hockeyplanner/prompts/`. Edit
`ai_drill_generation_instruction.txt` for generation, descriptions and translation,
or `ai_drill_review_instruction.txt` for publication and moderation checks.
Rebuild and redeploy the image after editing either file.

The `hockeyplanner-drill-review` worker checks for work every three seconds.
Submitting a copy to the platform queues an immediate review. A clean result publishes
the original submitted revision in a transaction. Flagged or editorially modified
copies stay in the human review queue. A personal save never requests publication.
The administrator can pause or reschedule these under **Content moderation → AI alerts**
(5–1440 minutes, initially 60). The first run covers existing eligible drills.
Only titles and descriptions from editorial submissions, published drills, public
drill links and drills in public plan links go to the configured OpenAI model.
Reviews use the same API key and billing account as draft generation. Unchanged
text is skipped. Failures trigger retries after 30 seconds, 2 minutes, 10 minutes,
then at the configured interval. Longer provider retry delays take precedence.
The queue survives restarts. **Platform workers** shows the error category, failure
count, last failure time and next retry. No drill text or provider response is logged.

Signed-in users can view their inbox at `/notifications`. Administrators can filter delivery and read history at `/admin/notifications`. Read timestamps reflect explicit actions in the app. Sent timestamps indicate SMTP acceptance. Keep private moderation notes in the log and use the separate author message for instructions.

The subscription worker also checks queued notification emails every minute in batches of up to 20. A confirmed submission failure schedules retries after 1, 5 and 15 minutes. Administrators can retry exhausted deliveries. Uncertain outcomes remain flagged to avoid duplicate emails. Group invitations trigger at most one email per recipient in a five-minute window. Illustrated emails include the explicit message to the author and a link to the authenticated inbox. Internal notes and AI findings stay out of email.

The subscription worker checks Full Access expiration dates at startup and hourly afterward. It sends one illustrated email reminder per account and expiration date when 30 days or fewer remain, including the expiration date. The database records the attempt before sending to prevent duplicates. A later scan retries only if the SMTP failure occurred before the message was submitted. Delivery failures are logged in `hockeyplanner-subscription-worker`.

For local development, launching `hockeyplanner` without `HOCKEYPLANNER_DB_HOST` still uses SQLite. To connect directly to PostgreSQL, set `HOCKEYPLANNER_DB_HOST` and `HOCKEYPLANNER_DB_PASSWORD`. The optional `HOCKEYPLANNER_DB_NAME`, `HOCKEYPLANNER_DB_USER`, and `HOCKEYPLANNER_DB_PORT` default to `hockeyplanner`, `hockeyplanner`, and `5432`.

A database client on the Podman host can connect to `127.0.0.1:5432` with database and user `hockeyplanner`. Use the password from the `hockeyplanner-postgres-app` Podman secret. The PostgreSQL port is published on the host's IPv4 loopback address only.

### Recover the admin account

From the Podman host, reset the email and password of the account named `admin`:

```sh
podman exec -it hockeyplanner-web hockeyplanner-reset-admin --email info@hockeyplanner.net
```

For a local SQLite deployment, run `uv run --locked hockeyplanner-reset-admin --email info@hockeyplanner.net` from the project root. Pass `--data-file` if the app uses a custom SQLite file. The command prompts twice for the new password with terminal echo disabled, sets the email directly, and revokes previous sessions and recovery links.
