# Verified backlog (21 Dec 2026)

Every item from `docs/progress.md`, plus the features claimed in older notes, checked against the code and tests in this
repo at commit `64d8b11`. Nothing is marked DONE only because a document says so.

**Status meanings**
- **DONE**: the code exists and at least one test covers it (test file named).
- **PARTIAL**: the code exists but is untested or incomplete (what is missing is said).
- **NOT STARTED**: no code found.
- **UNVERIFIABLE**: can only be confirmed with a live AI call, real email or a real server.

**Buckets** (for anything not DONE)
- **A**: needs the school (real content, privacy notice, pilot campus, staff testers, admin contact).
- **B**: needs money or accounts (paid AI tier, SMTP email, server, domain/HTTPS).
- **C**: can be built now with dummy data.
- **D**: testing that needs AI calls (free tier, about 40 enquiries a day).

Out of scope for now and not listed: Telugu/Hindi answers, WhatsApp, login/OTP, ERP data, vendor group, surveys.

## Backlog

| # | Item | Status | Evidence | Bucket |
|---|---|---|---|---|
| 1 | Chat loop with tool calls (max 4 rounds) | DONE | `backend/app/chat_service.py`; `test_chat.py` (unknown_tool..., endless_tool_calls...) | - |
| 2 | Swappable AI provider layer; only `llm/` imports SDKs | DONE | `backend/app/llm/base.py`, `factory.py`; `test_chat.py` (only_llm_folder_imports_provider_sdks) | - |
| 3 | FakeLLM for tests | DONE | `llm/fake_provider.py`; used by every test (`tests/conftest.py`) | - |
| 4 | Gemini provider: message conversion, failure kinds, timeout | DONE | `llm/gemini_provider.py` reports the kind of failure (no retries inside); one quick retry for server errors/timeouts in `chat_service.py`, none for 429; `AI_TIMEOUT_SECONDS` 15; `test_chat.py`, `test_ai_fallback.py` | - |
| 5 | Anthropic Claude provider | NOT STARTED | `llm/anthropic_provider.py` is a stub that raises `NotImplementedError` | B |
| 6 | Friendly reply when the AI fails | DONE | `test_chat.py` (provider_failure..., provider_exception..., failed_turn_is_not_remembered) | - |
| 7 | Contact details copied exactly (email repair, made-up contact check) | DONE | `chat_service.py`; `test_chat.py` (garbled_email..., made_up_contact_...) | - |
| 8 | Answers only from approved content (40-question live test) | DONE | Re-run 22 Dec 2026 with live gemini-3.5-flash-lite, default temperature: **39/40** (October 40/40); `docs/test-runs/regression-2026-12-22.json`. Re-graded with the fixed grader: Q24 passes (backlog 75), Q12 fails the new "must not start with Yes" rule (backlog 76); no wrong facts. Re-run after every change to rules, model or content | - |
| 9 | Automatic answer checks (`grade_answers.py`, `test-checks.json`) | DONE | `test_generate_checks.py` (checks_agree_with_real_answers_judged_by_hand) | - |
| 10 | 40-question runner scripts (`run_test_questions.py`, `compare_models.py`, `consistency_report.py`, `show_results.py`) | DONE | 22 Dec 2026: `run_test_questions.py` and `compare_models.py` share one safe runner; `tests/test_regression_runner.py` (fake AI). Live use: runbook section 11 | - |
| 11 | Chat window: one script tag, opening flow, campus and group choice, dark theme, phone width | DONE | `widget/chat.js`, `chat.css`; `test_widget_browser.py` | - |
| 12 | Demo label in the chat window and staff page | DONE | `test_widget_browser.py` (`.sc-demo` and `#demo` visible), `test_staff.py`, `test_chat.py` | - |
| 13 | Embed on another website, CORS allow/block | DONE | `docs/embed-test.html`; `test_embed_browser.py` | - |
| 14 | Clickable links, emails and phone numbers in bot replies | DONE | Only kb/-published phones and emails, and https links on the school website (kb/school.json); `backend/app/contacts.py`, `widget/chat.js` (DOM nodes, no innerHTML); `test_widget_browser.py` (8 link and XSS tests), `test_allowed_contacts.py`; one set of 53 examples in `tests/data/link_cases.json` checked in Python (`test_link_cases.py`) and JS; links at least 44px tall on phones | - |
| 15 | Browser support beyond Chrome/Chromium (Firefox, Safari engine, real phone) | NOT STARTED | Only Chromium/Chrome are used in the browser tests | C |
| 16 | Enquiry capture with validated fields and backend-enforced confirmation | DONE | `enquiry_tools.py`, `validation.py`; `test_enquiries.py` | - |
| 17 | Refuse details the person never typed | DONE | `validation.made_up`; `test_made_up_details.py` | - |
| 18 | Duplicate enquiry detection (same mobile, same campus: note added) | DONE | `test_enquiries.py` (duplicate_mobile_adds_a_note...) | - |
| 19 | Route enquiry to the campus counsellor, outbox notification | DONE | `routing.py`, `notify.py`; `test_enquiries.py` (counsellor_email_can_be_overridden...), `test_email.py` | - |
| 20 | Visit / counselling request and callback request | DONE | `visit_preference` in `enquiry_tools.py`, `request_callback` in `ticket_tools.py`; `test_made_up_details.py`, `test_tickets.py` (callback_request) | - |
| 21 | Concern tickets with category routing from `routing.json` | DONE | `ticket_tools.py`; `test_tickets.py` (ticket_is_routed_by_category, routing_file_matches_escalation_md) | - |
| 22 | Safety, health, bullying go straight to people (urgent) | DONE | `test_tickets.py` (safety_ticket_is_urgent_and_alerts_people_at_once), `test_email.py` (urgent_safety_emails_are_sent_first) | - |
| 23 | Ticket status lookup that leaks nothing, lockout after 5 failures | DONE | `test_tickets.py`, `test_persistence.py` (failed_lookups_survive_a_restart) | - |
| 24 | Enquiry reminders and ticket escalation on working days | DONE | `jobs.py`, `workdays.py`; `test_enquiries.py`, `test_tickets.py`, `test_workdays.py` | - |
| 25 | Working days and holidays file (`config/working_days.json`) | DONE | `test_workdays.py` | - |
| 26 | Parent told when a ticket status changes | NOT STARTED | No code; needs SMS/WhatsApp (out of scope) | B |
| 27 | Staff page: login, lists, status changes, CSV export, reminders button | DONE | `staff.py`, `staff_pages/`; `test_staff.py`, `test_widget_browser.py` | - |
| 28 | Staff logins and rate limits survive a restart | DONE | Tables `staff_sessions` and `rate_limit_events` (hashed tokens, chat ids and addresses); blocked login addresses too; `test_restart_state.py` (real restarts) | - |
| 29 | Per-person staff accounts and record of who changed what | PARTIAL | Commits 1 and 2 of 4 done (`docs/plan-staff-accounts.md`): accounts, scrypt, `scripts/staff_accounts.py`, per-person login with a forced password change, shared password switching off after the first Admin login; `test_staff_accounts.py`, `test_staff_login.py`. Role filters (3) and the per-person audit trail (4) to do | C |
| 30 | Consent step before collecting details | DONE | `test_hardening.py` (nothing_is_saved_without_consent...), `test_widget_browser.py` (consent_card) | - |
| 31 | Rate limits, input limits, phone masking in logs, CORS, prompt-injection guards | DONE | `test_hardening.py`, `test_security.py` | - |
| 32 | Chat sessions, consent and pending enquiries stored in SQLite | DONE | `test_persistence.py` | - |
| 33 | Email outbox in test mode (redirect, never example.com, retries, resend, urgent first) | DONE | `notify.py` (TEST_MODE defaults to true, line 39); `test_email.py` with a fake SMTP server | - |
| 34 | `send_test_email.py` with plain-English errors | DONE | `test_send_test_email.py` (fake SMTP server only) | - |
| 35 | Real email delivery through an SMTP provider | UNVERIFIABLE | SMTP_HOST/USER/PASSWORD/FROM empty in `.env`; never sent to a real server | B |
| 36 | Content checker `check_kb.py` (files, headings, routing, holidays, leftover dummy data) | DONE | `test_check_kb.py` | - |
| 37 | `check_kb.py --live` passes (real content in kb/) | NOT STARTED | Today: 19 things to fix: 18 files with dummy content, plus the placeholder website in `kb/school.json` (checked since 21 Dec 2026) | A |
| 38 | Document ingestion `ingest_docs.py` (PDF, Word, Excel, text, Windows OCR) | DONE | `test_ingest.py`, `test_ingest_rehearsal.py` | - |
| 39 | `approve_kb.py` (incl. `--partial` to copy only ready files) | DONE | `test_ingest.py` (partial_approve_copies_only_ready_files, approve_refuses_while_marks_remain) | - |
| 40 | Ingest rehearsal with six harder documents | DONE | `ingest_rehearsal.py`; `test_ingest_rehearsal.py` | - |
| 41 | Process the 3 files in `incoming/` | NOT STARTED | `calendar-2027-28.docx`, `fee-circular-2027.pdf`, `notice-board-photo.txt` not ingested; whether they are real school documents is not known | A |
| 42 | `scripts/content_day.py` | NOT STARTED | File does not exist | C |
| 43 | Test question generator `generate_checks.py` | DONE | `test_generate_checks.py` | - |
| 44 | `test-checks.json` updated with real facts | NOT STARTED | Checks match dummy content only | A |
| 45 | Simulated conversations (`simulate_users.py`) | PARTIAL | Runner made safe 22 Dec 2026 (batch files, AI call limit, gaps, retries, quota stop, fallback recognised, resume; reuses `run_test_questions.py`); `tests/test_simulate_users.py` (fake AI). 21 scenarios x 10 = 210 planned; **37 of 210 done, all passed** (15 on 22 Oct, 22 in batch 1 on 22 Dec, 201 AI calls, 9.1 per conversation). About 8 more batches of 220 calls (`docs/simulation-report.md`) | D |
| 46 | Security review fixes (headers, CSP, cookies, SQL injection, CSRF, API docs off when live) | DONE | `docs/security-review.md`; `test_security.py`, `test_security_browser.py` | - |
| 47 | Login attack slowdown without global lockout, staff banner | DONE | `test_security.py` (attack_from_many_addresses..., delay_is_capped, attack_banner...) | - |
| 48 | Data retention purge and delete-a-person on request | DONE | `retention.py`, `purge_old_records.py`; `test_retention.py`, `test_security_browser.py` | - |
| 49 | Unanswered questions report | DONE | `unanswered.py`; `test_unanswered.py` | - |
| 50 | Backup and restore | DONE | `backup_db.py`, `restore_db.py`; `test_backup.py`, `test_backup_restore.py` | - |
| 51 | Pinned package versions | DONE | `requirements.lock.txt`; `test_lock.py` | - |
| 52 | Proxy header trust (rate limit sees the real visitor behind Caddy) | DONE | `test_proxy_headers.py` | - |
| 53 | Docker + Caddy package | DONE | First real build and run 21 Dec 2026 (Docker Desktop, local test settings): HTTPS via Caddy, smoke test, data survives down/up, accounts, backup/restore and check_kb inside the container, no IPs in logs, log rotation, non-root, no secrets in the image; fixed: time zone (was UTC). docs/runbook.md section 10. Not yet on a real server | - |
| 54 | Deployed server with domain and HTTPS | NOT STARTED | Nothing deployed; CHATBOT_DOMAIN not set | B |
| 55 | Nightly backup and purge scheduled | NOT STARTED | Only described in `docs/deploy.md`; needs a server | B |
| 56 | Staff guide and runbook | DONE | `docs/staff-guide.md`, `docs/runbook.md` (documents; no test applies) | - |
| 57 | Paid AI tier before real parent data | NOT STARTED | `.env` uses the Gemini free tier | B |
| 58 | Real privacy notice wording | NOT STARTED | `kb/pilot-campus/privacy_notice.md` is dummy | A |
| 59 | Pilot campus real content, staff testers, admin contact | NOT STARTED | All kb/ content is dummy | A |
| 60 | Summer vacation end date confirmed | NOT STARTED | Assumed 31 May 2027 in `config/working_days.json` | A |
| 61 | Separate holiday calendar per campus | NOT STARTED | One `config/working_days.json` for all campuses | C |
| 62 | More than one server process | PARTIAL | Logins, limits and blocked addresses are now shared through SQLite; the reminder and email jobs run in every process and several processes are untested | C |
| 63 | Partial-content mode (claimed in old notes) | NOT STARTED | No code or setting found | C |
| 64 | `check_kb.py --partial` (claimed in old notes) | NOT STARTED | `check_kb.py` has only `--kb`, `--config`, `--live` (the `--partial` that exists is in `approve_kb.py`, item 39) | C |
| 65 | Hand-off answers test, 25/25 (claimed) | NOT STARTED | No such test; only 2 hand-off cases in `generate_checks.py` (lines 210, 290) | D |
| 66 | Duplicate-save protection for enquiries (same "yes" twice in a row, or twice at the same moment x20) | DONE | `enquiry_tools.confirm_enquiry` claims and saves in one transaction (`db.transaction`); `test_duplicate_save.py` (found a real double save before the fix, 21 Dec 2026). Enquiry emails are queued in the same transaction | - |
| 67 | Burst test | DONE | `test_ai_fallback.py`: 50 chats at once with a slow AI (no errors, rate limit held, each callback saved once) and with a failing AI (all answered by the fallback in about 3 s) | - |
| 68 | Duplicate-ticket protection (two calls in one turn, resent message, same moment x20; a different concern is still a new ticket) and ticket emails queued in the same transaction; same for callbacks (same mobile and reason) | DONE | `ticket_tools.create_ticket` (same chat + category + tidied text within 10 minutes, one transaction); `test_duplicate_save.py` | - |
| 69 | For staff testers to decide: same mobile, second enquiry is saved as a note on the first; confirm whether siblings should be separate enquiries | NOT STARTED | `enquiry_tools.confirm_enquiry` matches existing enquiries by campus + mobile only (`test_enquiries.py` duplicate_mobile_adds_a_note...) | A |
| 70 | Privacy notice: mention that a hashed form of the device's internet address is kept for up to 15 minutes to stop misuse | NOT STARTED | Wording in `docs/decisions.md` (21 Dec 2026); `kb/pilot-campus/privacy_notice.md` is dummy | A |
| 71 | No personal data in logs: IP addresses and chat ids only as a short one-way code, no phone numbers, emails or names (references instead); Docker logs limited to 3 x 10 MB per service | DONE | `backend/app/logs.py` (also the web server's access log); `docker-compose.yml`; `test_logs_private.py` | - |
| 72 | Fallback mode when the AI fails or the daily budget is used: school's contacts + callback form without the AI, daily AI budget (`AI_DAILY_CALL_LIMIT`), pause and staff banner | DONE | `backend/app/ai_guard.py`, `fallback.py`, `POST /callback`, widget form; wording in `kb/school.json`; `test_ai_fallback.py`, `test_widget_browser.py` | - |
| 73 | Check the real free-tier/paid limits in Google AI Studio and set `AI_DAILY_CALL_LIMIT` to match | NOT STARTED | Default 450 is based on forum reports of about 500 a day for Flash-Lite (not the official table) | B |
| 74 | Re-run the 40-question test after the am/pm rule in prompts.py and the am/pm times in kb/ | DONE | 22 Dec 2026: 39/40, 42 AI calls (1.05 per question). No 24-hour times, no made-up contacts, no wrong facts. Q24 said "9:00 am to 3:00 pm" (correct, but written with ":00"; see 75) | - |
| 75 | The AI writes whole hours as "3:00 pm" although kb/ says "3 pm"; the Q24 check did not accept "3:00 pm" | DONE | 22 Dec 2026: `grade_answers.py` compares times by meaning ("15:00" = "3 pm" = "3pm" = "3:00 pm" = "3.00 pm" = "3 PM"; "4 pm" still fails), for every check; `tests/test_grader_times.py`. The 22 Dec run re-graded without AI calls: Q24 passes | - |
| 76 | Eligibility answers (Q12: child 5 years 8 months, Grade 1) started with "Yes," and later claimed "can join" | DONE | 22 Dec 2026. **Before:** Q12 x10 6/10 started "Yes" (prompt only). Attempt 1, a generic prompt rule: 10/10 "Yes", most claiming "can join"/"meets" (not adopted). Attempt 2, age worked out in code (`backend/app/eligibility.py`, rule read from kb/admissions.md; an age given is today's age, projected to the next cut-off): 11/11 began with the tool's sentence, but the full run ran out of calls (not adopted). **Attempt 3 (adopted):** same tool, plus a request for the date of birth when an age in years and months projects to within 2 months of the minimum (inclusive); wired as tool `check_age_eligibility` + rule 15 in prompts.py. Live 22 Dec 2026, `docs/test-runs/regression-full42-agetool-band-2026-12-22-1719.json`: **42/42** (40/40 + new Q41 clearly eligible, Q42 born one day short), 49 AI calls; Q12 asks for the date of birth with no claim either way. Tests: `tests/test_eligibility.py` | - |
| 77 | `compare_models.py` and `run_test_questions.py` looked for the old fallback text, and compare_models overwrote `compare-<model>.json` | DONE | 22 Dec 2026: one runner (in-process, throwaway database): timestamped file never overwritten, fallback graded "fallback", real AI calls counted, `--max-calls` hard stop (default 150), `--gap` (default 8), clean stop with partial results on a used-up daily quota, `--questions`, `--repeat`, `--label`; `tests/test_regression_runner.py`; runbook section 11 | - |
| 78 | Referrals to roles not named in kb/: Q8 said "the academic office", Q35 "the academic coordinator" (kb/ has "Coordinator" in escalation.md) | NOT STARTED | Seen in the 22 Dec 2026 runs (Q35 also in earlier runs); no contact details were made up. Watch; a check could flag role names not in kb/ | D |
| 79 | Finish the simulated conversations: 173 of 210 runs left | NOT STARTED | `python scripts/simulate_users.py --max-calls 220` once per quota day (about 19-22 conversations each; about 8 batches) | D |
| 80 | Simulated parent answers "ya log" when the bot asks for name and mobile "so I can log this concern?" (its 'log?' pattern is checked first) | NOT STARTED | Batch 1, ticket:wrong_format run 2 and ticket:invalid_then_valid run 2; the runs passed but wasted about 10 AI calls. Fix in `run_ticket`: check for name/mobile before the log question | D |
| 81 | Staff audit trail (plan commit 4): who viewed, changed, exported, deleted; account changes; "last changed by"; Admin-only audit page; kept `AUDIT_RETENTION_MONTHS` | DONE | 22 Dec 2026: `backend/app/audit.py`, table `staff_audit`, `/staff/audit`; `tests/test_audit_trail.py` (20), `tests/test_audit_browser.py`. The school must confirm the months (plan question 12) | - |
| 82 | Audit trail extras from the plan: CSV export of the trail, each person seeing their own lines, a date filter | NOT STARTED | Left out of commit 4; "own lines" goes with role filtering (commit 3, waits for the school) | C |

## Suggested next 3 build steps from bucket C

1. ~~**Duplicate-save test (item 66)**~~: done 21 Dec 2026 (`tests/test_duplicate_save.py`); it found and fixed a real double save.
2. ~~**Clickable links, emails and phone numbers in replies (item 14)**~~: done 21 Dec 2026.
3. ~~**Staff logins and rate limits stored in SQLite (item 28)**~~: done 21 Dec 2026.
