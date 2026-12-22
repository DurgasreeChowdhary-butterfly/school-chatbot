# Runbook: what to do when something goes wrong

For the person who runs the chatbot. Commands are given for the Docker set-up (docs/deploy.md) and, where different,
for running it directly on Windows (README). Run Docker commands in the project folder on the server.

**First, always:** open `https://<your chatbot address>/health`. `{"status":"ok", ..., "database":"ok"}` means the
server and database are fine (it does not test the AI or email). Then read the log (section 7).

---

## 1. Fallback mode: the AI is not answering

When the AI fails, is too slow, or today's AI budget is used up, the bot switches to **fallback mode**. Parents see
the school's wording from `kb/school.json` ("fallback"), filled in with the front office phone, email and office
hours from `contacts.md`, and a **"Request a call back" form** (name, mobile, short reason, "I agree" to the privacy
notice). The form works without the AI: requests are saved and the front office gets the usual email. Questions are
not answered and enquiries or concerns are not taken until the AI works again.

**What staff see:** a banner at the top of the staff page: "AI is paused until <time> (India time): <why>. The bot
is taking callback requests only ...". They should call back the parents in **Callback requests**.

**It switches on** (logged once: `AI is paused until ... the bot is taking callback requests only`) when:
- today's budget of `AI_DAILY_CALL_LIMIT` AI requests is used (until the AI limit resets, about 1:30 pm India time, section 2);
- the AI says its daily quota is used up (`quota_day`; until the same reset);
- the AI says "too many requests" (`rate_limit`; for 1 minute);
- 3 messages in a row failed (server errors, timeouts or broken answers; for 5 minutes).

After a pause the next message tries the AI again; one good answer ends fallback mode (logged once:
`AI is working again`). Retries: one quick retry (after half a second) for a server error or timeout, never for
"too many requests" or a used-up quota. One AI request may take at most `AI_TIMEOUT_SECONDS` (default 15).

1. Read the log (section 7):
   ```bash
   docker compose logs --since 30m chatbot | grep -iE "AI request failed|AI is paused|AI is working again"
   ```
2. What the message means:

   | Log says | Cause | Fix |
   |---|---|---|
   | `today's AI limit is used up` | `AI_DAILY_CALL_LIMIT` reached | Wait for the reset (about 1:30 pm India time), or raise the limit (section 2) |
   | `AI request failed (quota_day)` | The AI's own daily quota is used | Section 2 |
   | `AI request failed (rate_limit)` or `(server)` | The AI service is busy | Usually passes in minutes. If it lasts an hour, check https://status.cloud.google.com |
   | `(bad_output)` with `API key not valid` / `403` | Wrong or cancelled key | Put a valid key in `.env` (`GEMINI_API_KEY`), then restart (section 4) |
   | `404` / `model ... not found` | The model name is wrong or the model was retired | Set `MODEL_NAME` in `.env` to a current model (https://ai.google.dev/gemini-api/docs/models), restart, run `python scripts/compare_models.py <name> --only 1 2` |
   | `(server)` with `ConnectError` / `getaddrinfo` | The server has no internet | Check the server's network |
   | `(timeout)` | The AI took longer than `AI_TIMEOUT_SECONDS` | Usually passes; if it keeps happening, try another model |
   | `Could not create the AI provider` | A setting is missing | Check `LLM_PROVIDER`, `MODEL_NAME` and the key in `.env` |

3. After a fix, check with one message: `python scripts/docker_check.py --url https://<your address>` (it sends one
   chat message and checks the staff login), or ask "What are the school timings?" on the website.

**Change the wording** parents see in fallback mode: edit `"fallback"` in `kb/school.json` (`{phone}`, `{email}` and
`{hours}` are filled in from `contacts.md`), then restart. `scripts/check_kb.py` checks that it is there.

## 2. The daily AI budget and the AI quota

**The AI limit resets at about 1:30 pm India time (12:30 pm from March to early November, when the US is on summer
time).** That is midnight in Los Angeles, when Google's free-tier day starts again.

`AI_DAILY_CALL_LIMIT` (default **450**) is the most AI requests the bot makes in one **quota day**: midnight to
midnight in `AI_QUOTA_TZ` (default `America/Los_Angeles`, Google's day; summer time is handled automatically). One
parent message usually needs 1 or 2 requests (more when it saves an enquiry). When the limit is reached the bot goes
into fallback mode until the next reset, so it stops **before** Google starts refusing. If Google refuses anyway
(`quota_day`), the bot also pauses until that reset. The count is in the database (table `ai_usage`, one row per
quota day), so a restart does not reset it. Everything else (saved times, logs, reminders, "today" for parents)
stays in India time. If a paid tier or another provider resets at a different time, set `AI_QUOTA_TZ` in `.env`.

The default is about 90% of the Gemini **free tier** for Flash-Lite models (about 500 requests a day and 15 a minute,
December 2026; check the real numbers in Google AI Studio, they change). The 15-a-minute limit means a busy moment can
give `rate_limit` pauses of a minute.

Choose one:
- **Wait** for the reset (about 1:30 pm, or 12:30 pm in summer, India time). Parents can leave callback requests meanwhile.
- **Switch model for today**: another model has its own limit. Set `MODEL_NAME` in `.env`, restart (section 4).
  Check it first with `python scripts/compare_models.py <model-name> --only 1 2 21` (skips models whose quota is
  used up). Only use models that passed the full test (`docs/test-report.md`).
- **Move to a paid tier** (the real fix, and required before real parents use the bot): in Google AI Studio, add
  billing to the project. The key and model stay the same. Set a monthly budget alert there, and raise
  `AI_DAILY_CALL_LIMIT` in `.env` to match the budget (it then protects the bill instead of the free quota).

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
| `AI request failed (<kind>): ...` | One AI request did not work (section 1) |
| `AI is paused until ... callback requests only` | Fallback mode started (section 1); logged once |
| `AI is working again` | Fallback mode ended |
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

**The audit trail (who did what)**
- Every action on the staff page is recorded with the person's name, the reference (E-, T-, C-) and the time (India
  time): opening the lists, changing a status, exporting a CSV, checking or deleting a person's data, resending an email,
  running reminders, "content added", logging in and out, and account changes. Never a parent's name, phone or email.
- Under each status the staff page shows "Last changed by <name>, <time>".
- **Only an Admin** sees the full record: the **Audit trail** link at the top of the staff page (`/staff/audit`).
  Filter by staff member or by reference (for example `T-1004`). Others get "Only an Admin can see the audit trail".
- Account commands typed on the server show as "Server command"; logins with the old shared password show as
  "Shared password" (it cannot tell people apart, which is why personal accounts are better).
- Rows are kept for `AUDIT_RETENTION_MONTHS` (default 12, in `.env`; the school confirms the number). The nightly
  `scripts/purge_old_records.py --apply` deletes older ones (its output shows "audit row(s)"). Backups include the trail;
  `restore_db.py` shows how many audit rows a backup has.
- To answer "who changed T-1004?": open the Audit trail, type `T-1004` in Reference, press Show.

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

## 11. Run the 40-question answer test

Run it after every change to the AI's rules (`backend/app/prompts.py`), the model, or the content in `kb/`. It uses
**real AI calls** (about 1 per question), so run it on a computer with the dummy content and the free-tier key in
`.env`, never with real parent or child data. No server is needed, and the real database is never touched.

1. Open a terminal in the project folder (`school-chatbot`).
2. Run all 40 questions:
   `.venv\Scripts\python.exe scripts\run_test_questions.py`
   It takes about 6 minutes (8 seconds between questions) and prints each answer as it goes.
3. Read the last lines: `Automatic checks: 39 pass, 1 fail`, then one line per answer that did not pass, with the
   reason (for example `missing: portal`).
4. The answers are saved in `docs/test-runs/regression-<date>-<time>.json` (a new file every time, never overwriting
   an older run). `<same name>.summary.json` says how many AI calls were used and why the run stopped, if it did.
5. Read the answers yourself now and then: `.venv\Scripts\python.exe scripts\show_results.py docs\test-runs\<file>.json`.
6. To re-check a saved run after changing `docs/test-checks.json` (no AI calls):
   `.venv\Scripts\python.exe scripts\grade_answers.py docs\test-runs\<file>.json`

**Useful options**

| Option | What it does |
|---|---|
| `--questions 12` or `--questions 5 6 17` | Only these questions |
| `--repeat 10` | Ask each question 10 times (to see how often an answer varies) |
| `--max-calls 150` | Never more than this many real AI calls (default 150). It stops before going over |
| `--gap 8` | Seconds between questions (default 8; the free tier allows about 15 calls a minute) |
| `--label after-kb-swap` | A word added to the file name |

Example: `.venv\Scripts\python.exe scripts\run_test_questions.py --questions 12 --repeat 10 --max-calls 12`

**What the verdicts mean:** `pass` (the facts are there), `fail` (something is missing, wrong, or starts with "Yes"
where the honest answer is no), `fallback` (the AI could not answer, so the bot showed the contacts and the
callback form: not a judgement of the answer).

**If it stops early:** `Stopped: daily quota` means Google's free daily quota is used up: the answers so far are
saved; run the rest the next day (after 1:30 pm India time in winter) with `--questions`. `Stopped: max-calls`
means the limit was reached; raise `--max-calls` only if you have quota left. "Slow down" errors are waited out and
retried automatically (twice at most).

To compare several models on the same questions: `.venv\Scripts\python.exe scripts\compare_models.py <model> <model>`
(the same safety rules, one file per model).
