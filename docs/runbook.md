# Runbook: what to do when something goes wrong

For the person who runs the chatbot. Commands are given for the Docker set-up (docs/deploy.md) and, where different,
for running it directly on Windows (README). Run Docker commands in the project folder on the server.

**First, always:** open `https://<your chatbot address>/health`. `{"status":"ok", ..., "database":"ok"}` means the
server and database are fine (it does not test the AI or email). Then read the log (section 7).

---

## 1. The bot says "I'm having trouble right now. Please call the front office."

This reply means the AI service did not answer. Visitors still see the front office number, but no enquiries or
concerns can be saved until it is fixed.

1. Read the log and look for `Provider failed` (section 7):
   ```bash
   docker compose logs --since 30m chatbot | grep -i "provider"
   ```
2. What the message means:

   | Log says | Cause | Fix |
   |---|---|---|
   | `429 (daily quota used up)` | The AI's daily limit is used | Section 2 |
   | `429` (without "daily") or `503` | The AI service is busy | Usually passes in minutes (the bot already retries twice). If it lasts an hour, check https://status.cloud.google.com |
   | `400` / `API key not valid` / `403` | Wrong or cancelled key | Put a valid key in `.env` (`GEMINI_API_KEY`), then restart (section 4) |
   | `404` / `model ... not found` | The model name is wrong or the model was retired | Set `MODEL_NAME` in `.env` to a current model (https://ai.google.dev/gemini-api/docs/models), restart, run `python scripts/compare_models.py <name> --only 1 2` |
   | `Gemini request failed: ConnectError` / `getaddrinfo` | The server has no internet | Check the server's network |
   | `timed out` / `504` | The AI took too long | Try again; if it keeps happening, try another model |
   | `Could not create the AI provider` | A setting is missing | Check `LLM_PROVIDER`, `MODEL_NAME` and the key in `.env` |

3. After a fix, check with one message: `python scripts/docker_check.py --url https://<your address>` (it sends one
   chat message and checks the staff login), or ask "What are the school timings?" on the website.

## 2. The AI quota runs out

The Gemini **free tier** has a daily limit per model. It resets at **midnight Pacific time** (12:30 or 13:30 in India,
depending on the time of year). The log says `429 (daily quota used up)`.

Choose one:
- **Wait** for the reset. Visitors see "I'm having trouble ... call the front office" until then.
- **Switch model for today**: another model has its own limit. Set `MODEL_NAME` in `.env`, restart (section 4).
  Check it first with `python scripts/compare_models.py <model-name> --only 1 2 21` (skips models whose quota is
  used up). Only use models that passed the full test (`docs/test-report.md`).
- **Move to a paid tier** (the real fix, and required before real parents use the bot): in Google AI Studio, add
  billing to the project. The key and model stay the same. Set a monthly budget alert there.

Never send real parents' details through the free tier.

## 3. Email stops

1. Open the staff page, **Outbox** box. Read the status and the error under each row:
   - `failed` with an error: the mail server refused. The chatbot retries after 1, 5, 15 and 60 minutes (5 tries).
   - `blocked`: on purpose. `TEST_MODE=true` without `TEST_RECIPIENT`, or a placeholder address (example.com) in
     `kb/<campus>/routing.json`.
   - `logged`: email is not set up (`SMTP_HOST` is empty).
2. Test the settings: `docker compose exec chatbot python scripts/send_test_email.py`
   (Windows: `python scripts/send_test_email.py`). It explains the problem in plain words. Common causes: the
   mailbox password or app password was changed or revoked; the provider's daily sending limit was reached.
3. Fix `.env`, restart (section 4), then press **Resend** on the failed rows (rows that used up their 5 tries are
   not retried by themselves).
4. Urgent safety emails are sent before everything else once email works again. If email was down for a long time,
   tell the principal to check urgent concerns on the staff page directly.

## 4. Restart

| What | Docker | Windows |
|---|---|---|
| Restart the chatbot | `docker compose restart chatbot` | In the server window press Ctrl+C, then `uvicorn backend.app.main:app` again |
| After changing `.env` | `docker compose up -d` (it picks up the change) | Ctrl+C and start again |
| After changing the code | `git pull`, then `docker compose up -d --build` | `git pull`, `pip install -r requirements.lock.txt -r requirements-dev.txt`, start again |
| Everything (also Caddy) | `docker compose down`, then `docker compose up -d` | — |

A restart keeps everything in SQLite: chats, enquiries, tickets, the outbox, staff logins, rate limits and blocked
login addresses (since 21 Dec 2026). Only the "possible attack" log reminder starts again.
Check `/health` afterwards.

## 5. Restore a backup

Only if the database is lost or damaged. Full steps: docs/deploy.md, section 8, "Restore". In short:

```bash
docker compose exec chatbot ls /app/data/backups          # pick a backup
docker compose stop chatbot
docker compose run --rm chatbot python scripts/restore_db.py /app/data/backups/chatbot-YYYYMMDD-HHMMSS.db
docker compose start chatbot
```

The script checks the backup, shows how many records it holds, asks for YES, and keeps the current database as
`chatbot.before-restore-<date-time>.db` (restore that file the same way to undo). Anything that came in after the
backup was made is lost: check the outbox emails from that time.

## 6. Update the school content

1. Put the new documents in `incoming/` (never in Git) and run `python scripts/ingest_docs.py`.
2. Read `docs/content-review.md`; send the questions to the school; fix the drafts in `drafts/pilot-campus/`
   (remove every NEEDS REVIEW).
3. `python scripts/approve_kb.py` copies the drafts into `kb/` (it refuses while marks are left).
4. Update by hand if they changed: `kb/pilot-campus/routing.json` (who gets which concern, emails),
   `config/working_days.json` (holidays), `kb/school.json`.
5. `python scripts/check_kb.py --live` must say "All checks passed".
6. New test questions: `python scripts/generate_checks.py`, review, rename (README).
7. Restart the chatbot (section 4): the knowledge is read when the server starts.
8. Run `python -m pytest` and the answer-quality test (README, "Test"). Check the staff page box
   **Questions the bot could not answer** over the next days.

Small fixes (a phone number, a date): edit the file in `kb/pilot-campus/` directly, run `check_kb.py --live`, restart.

## 7. See the logs

| What | Docker | Windows |
|---|---|---|
| Live log | `docker compose logs -f chatbot` (Ctrl+C to stop) | the server window |
| Last hour | `docker compose logs --since 1h chatbot` | — |
| Only problems | `docker compose logs --since 1h chatbot \| grep -E "WARNING\|ERROR"` | — |
| Caddy (HTTPS) | `docker compose logs caddy` | — |

The log never contains message text, names, phone numbers (shown as [phone]) or email addresses ([email]). IP addresses and chat ids appear only as a short code like `client-3f9a1c0b2d` or `chat-7e21aa90c4`: the same code always means the same address or chat, so related lines can be matched. Enquiries, tickets and callbacks are logged by reference (E-1001, T-1001, C-1001).

What the important lines mean:

| Line | Meaning |
|---|---|
| `Provider failed: ...` | The AI did not answer (section 1) |
| `Email N to <role> failed (try X of 5)` | Email problem (section 3) |
| `Possible attack on the staff login: ...` | Many wrong staff passwords from many addresses. Wrong attempts are slowed down; nobody is locked out. If it goes on for hours, change `ADMIN_PASSWORD` and restart |
| `Staff login blocked for client-<code>` | One address typed 5 wrong passwords; it can try again after 15 minutes |
| `Rate limit hit (client-<code>, chat-<code>)` | Someone sent messages very fast; they were asked to wait a minute |
| `Setting problem: ...` | A mistake in `.env`; read the message |
| `Reply had N contact detail(s) not in the knowledge` | The AI made up an email or phone number and was corrected; if frequent, check the model |
| `Reminder job made N notification(s)` | Normal: reminders or escalations were sent |
| `Retention purge ... deleted ...` | Normal: the nightly clean-up ran |

## 8. Regular checks

- Daily: the staff page (urgent concerns, failed emails, the red banner).
- Weekly: copy backups off the server (docs/deploy.md, section 8); look at "Questions the bot could not answer".
- Monthly: `pip-audit -r requirements.lock.txt`; restore one backup on a test computer to be sure backups work.

## 9. Staff accounts

Each staff member logs in with their own email and password. The shared ADMIN_PASSWORD keeps working only until
the first Admin has logged in and chosen their own password (see "The shared password" below).

**Where to type the commands.** On the server, in the project folder, start each command with
`docker compose exec chatbot python`. On your own computer (Windows, without Docker), start it with
`.venv\Scripts\python.exe` and use backslashes: `.venv\Scripts\python.exe scripts\staff_accounts.py list`.

**Add a person**
1. Run:
   ```bash
   docker compose exec chatbot python scripts/staff_accounts.py add --name "Priya Rao" --email priya@school.in --role "Accounts office"
   ```
2. The screen shows a **temporary password** (like `yu9h-kk93-6ndq-uw27`). It is shown only this once.
3. Give it to the person yourself, in person or by phone. **Do not email it.**
4. They choose their own password the first time they log in.

Roles: Admission counsellor, Front office, Accounts office, Transport coordinator, Principal, Vice principal,
Class teacher, Coordinator (from routing.json), or Admin. Capital letters do not matter.

**See who has an account** (it never shows passwords):
```bash
docker compose exec chatbot python scripts/staff_accounts.py list
```

**Someone forgot their password** (their old password stops working, and they are logged out everywhere):
```bash
docker compose exec chatbot python scripts/staff_accounts.py reset-password priya@school.in
```
Hand over the new temporary password as above.

**Someone leaves the school** (they are logged out at once; nothing is deleted, so what they did stays on record):
```bash
docker compose exec chatbot python scripts/staff_accounts.py disable priya@school.in
docker compose exec chatbot python scripts/staff_accounts.py enable priya@school.in     # to undo
```

If something is wrong (an unknown email, a role that does not exist, an email that already has an account), the
script says "Nothing was changed." and why.

**A new staff member's first login (tell them these steps)**
1. Open the staff page (the address ends with `/staff`).
2. Type your email and the temporary password you were given. Press **Log in**.
3. The page "Choose your own password" opens. Type the temporary password again, then your new password twice.
   At least 12 characters; not your name or email; not a common password. Press **Save my new password**.
4. The staff page opens and shows your name and role at the top. Until step 3 is done, nothing else can be opened.

Changing a password (or a reset by you) logs that person out everywhere else. Disabling an account logs them out at once.

**The shared password (ADMIN_PASSWORD)**
- It keeps working (leave the email empty on the login page) until **an active Admin account has logged in and chosen
  its own password**. At that moment it stops working **for good**, everyone logged in with it is logged out, and the
  log shows once: `The shared ADMIN_PASSWORD is now switched off for good`. You can then remove it from `.env`.
- So: create your Admin account first, log in with it and choose your password, then create the others.

**All Admins are locked out (forgot the password, or every Admin account is disabled)**
Nothing can be fixed from the website. On the server, in the project folder:
1. See the accounts:
   `docker compose exec chatbot python scripts/staff_accounts.py list`
2. If the Admin account is disabled:
   `docker compose exec chatbot python scripts/staff_accounts.py enable admin@school.in`
3. Make a new temporary password:
   `docker compose exec chatbot python scripts/staff_accounts.py reset-password admin@school.in`
4. Log in with it on the staff page and choose a new password.
5. If no Admin account exists at all, create one:
   `docker compose exec chatbot python scripts/staff_accounts.py add --name "..." --email ... --role Admin`

If the chatbot container is not running, use `docker compose run --rm chatbot python ...` instead of
`docker compose exec chatbot python ...` (it starts a one-off copy with the same database).
On your own computer without Docker, the same steps are `.venv\Scripts\python.exe scripts\staff_accounts.py ...`.

**"The login is busy right now"**: more than `LOGIN_CONCURRENCY` (default 2) password checks were waiting for more
than `LOGIN_WAIT_SECONDS` (default 5). It clears in seconds; chat is never slowed down by logins. Both are in `.env`.

## 10. First deploy checklist

Verified on 21 Dec 2026 with Docker Desktop on the development computer (local test settings, fake AI, no email).
Repeat it on the real server before the school uses the chatbot; on the server, use the real `.env` and domain.

**Local test start** (never uses your real `.env` or API key):
```bash
CHATBOT_ENV_FILE=deploy/local-test.env CHATBOT_DOMAIN=localhost docker compose up -d --build
```
(PowerShell: `$env:CHATBOT_ENV_FILE="deploy/local-test.env"; $env:CHATBOT_DOMAIN="localhost"; docker compose up -d --build`.)
With `localhost`, Caddy makes its own certificate, so the browser warns about it: that is expected locally only.

**Smoke test** (health, one chat, staff login page, and fake X-Forwarded-For headers must still hit the rate limit):
```bash
python scripts/docker_check.py --url https://your-domain             # on the real server: no --insecure
python scripts/docker_check.py --url https://localhost --insecure --env-file deploy/local-test.env   # local test
```
`--env-file` says where to read ADMIN_PASSWORD and CHAT_LIMIT_PER_IP (default `.env`). `--no-chat` skips the chat
message (one AI request on a real server). Wait a minute before chatting again: the last check uses up the limit.

| Checked | How | Result 21 Dec 2026 |
|---|---|---|
| Image builds | `docker compose build` | 144 s the first time (base image download), 42 s after a change; 260 MB |
| Runs as a normal user, not root | `docker compose exec chatbot id` | uid 1000 (chatbot); cannot change its own code |
| Nothing secret in the image | `docker history`, and the files in the image searched for every value in `.env` | none found; no `.env`, database, tests, docs, `incoming/` or `drafts/` in the image |
| HTTPS through Caddy | `https://localhost/health` | `{"status":"ok","database":"ok"}` |
| Chat window, one chat, staff login page | `/widget/chat.js`, `/demo`, `/chat`, `/staff` | all answer; the login page has the email field |
| Smoke test | `scripts/docker_check.py` | all 4 checks passed (the rate limit holds behind Caddy) |
| Database survives `docker compose down` / `up` | an enquiry saved before, seen on the staff page after | kept (named volume `chatbot-data`) |
| Staff accounts inside the container | `staff_accounts.py add`, `list`, `reset-password` | work |
| Backup, copy off the server, restore | section 8 of docs/deploy.md: `backup_db.py`, `docker compose cp`, `stop`, `run --rm ... restore_db.py`, `start` | worked; the old database was kept for undo |
| Content checker inside the container | `docker compose exec chatbot python scripts/check_kb.py` | passes in demo mode; `--live` lists 19 things (dummy content) |
| No visitor IP addresses in logs | `docker compose logs` | only `client-<code>`; Caddy writes no access log |
| Log size limited | `docker inspect -f '{{.HostConfig.LogConfig}}' <container>` | json-file, 10 MB x 3, both containers |
| Local time | `docker compose exec chatbot date` | **was UTC (fixed)**: the image now sets `TZ=Asia/Kolkata` |

**Two things to know on Windows.** Git Bash changes paths that start with `/` (for example `/app/data/backups/...`
becomes `D:/Git/app/...`), so `restore_db.py /app/data/...` fails with "There is no file". Run Docker commands in
PowerShell, or first type `export MSYS_NO_PATHCONV=1` in Git Bash. On a Linux server this does not happen.

**Stop the local test:** `docker compose down` (keeps the data volume). `docker compose down -v` also deletes the
test database: never run `-v` on the real server.
