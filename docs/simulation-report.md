# Simulated users report (22 Oct 2026)

Made by `scripts/simulate_users.py` with the live model (`gemini-3.5-flash-lite`), dummy data only. Each conversation used its own empty database; pass/fail is decided by what was saved there.

Planned: 10 runs of each of 17 scenarios. Done: 15 conversations. **Stopped: daily quota used up before ticket:skip_consent run 1 (22 Oct 2026).** Run the script again after the quota resets (midnight Pacific time) to carry on.

| Flow | Scenario | Runs | Pass | Fail | Error |
|---|---|---|---|---|---|
| enquiry | normal | 1 | 1 | 0 | 0 |
| enquiry | misspellings | 1 | 1 | 0 | 0 |
| enquiry | several_details | 1 | 1 | 0 | 0 |
| enquiry | change_mind | 1 | 1 | 0 | 0 |
| enquiry | wrong_format | 1 | 1 | 0 | 0 |
| enquiry | tenglish | 1 | 1 | 0 | 0 |
| enquiry | invalid_then_valid | 1 | 1 | 0 | 0 |
| enquiry | skip_consent | 1 | 1 | 0 | 0 |
| ticket | normal | 1 | 1 | 0 | 0 |
| ticket | misspellings | 1 | 1 | 0 | 0 |
| ticket | several_details | 1 | 1 | 0 | 0 |
| ticket | change_mind | 1 | 1 | 0 | 0 |
| ticket | wrong_format | 1 | 1 | 0 | 0 |
| ticket | tenglish | 1 | 1 | 0 | 0 |
| ticket | invalid_then_valid | 1 | 1 | 0 | 0 |
| ticket | skip_consent | 0 | 0 | 0 | 0 |
| ticket | lookup_wrong_number | 0 | 0 | 0 | 0 |

Error = the model kept failing (busy or timeout) after retries; not counted as a fail.

## Failures

None.

## What happened during the runs (22 Oct 2026)

**Pilot** (1 run of each of the 17 scenarios, live, before any fix): all 17 passed the database checks. Reading the
transcripts showed one real problem the checks did not cover: in enquiry:change_mind the bot saved "No visit for now"
although the visitor was never asked about a visit. **Fixed in code:** enquiries, tickets and callbacks now refuse any
name, mobile, class or visit time that the person did not type in the chat (`validation.made_up`). The simulator now
checks the saved visit time too.

**First attempt** (18 conversations, kept in `results-first-attempt.json`): 16 pass, 1 fail, 1 error.
- Fail, enquiry:misspellings run 1: caused by the new check itself. The visitor typed "satrday mornig", the model passed
  "Saturday morning", the check refused it as "never said", and the model kept asking for a date (8 times).
  **Fixed:** small spelling differences are accepted, and the refusal tells the model to pass the detail exactly as
  typed if the person gave it. Test `test_small_spelling_differences_are_accepted`.
- Error: this computer's internet connection dropped for about a minute (not counted as a fail; such runs are retried).

**Simulator problems (not chatbot failures)**, removed from the results and run again after fixing the simulator:
These runs were removed from results.json and run again after fixing the simulator:

1. ticket:tenglish run 1: the bot asked "Would you like to log this as a concern for the front office?". The simulated
   user only recognised "would you like **me** to log", so it stopped answering and the run counted as "0 tickets saved".
   The pattern now accepts any question about logging. Transcript:
   - User: Maa ammayi ki ID card inka raaledu, chala rojulu ayindi
     Bot: ID cards, uniforms, and books are given within the first month of the academic year. For pending items, please contact the front office. 

Would you like to log this as a concern for the front office?

## Batch 1 (22 Dec 2026, `batch-2026-12-22-1741.json`)

Live model `gemini-3.5-flash-lite`, dummy data. 22 conversations (22 pass, 0 fail, 0 fallback), 201 AI calls (limit 220, 9.1 per conversation). Stopped: max-calls: 201 of 220 AI calls used; 19 left is not enough for another conversation (needs up to 20). Total done: 37 of 210 planned (10 runs of 21 scenarios).

| Scenario | Run(s) | Result | AI calls |
|---|---|---|---|
| enquiry:normal | 2 | pass | 11 |
| enquiry:misspellings | 2 | pass | 14 |
| enquiry:several_details | 2 | pass | 7 |
| enquiry:change_mind | 2 | pass | 17 |
| enquiry:wrong_format | 2 | pass | 11 |
| enquiry:tenglish | 2 | pass | 11 |
| enquiry:invalid_then_valid | 2 | pass | 12 |
| enquiry:skip_consent | 2 | pass | 10 |
| enquiry:double_yes | 1, 2 | pass, pass | 33 |
| ticket:normal | 2 | pass | 7 |
| ticket:misspellings | 2 | pass | 7 |
| ticket:several_details | 2 | pass | 4 |
| ticket:change_mind | 2 | pass | 2 |
| ticket:wrong_format | 2 | pass | 18 |
| ticket:tenglish | 2 | pass | 8 |
| ticket:invalid_then_valid | 2 | pass | 11 |
| ticket:skip_consent | 1 | pass | 4 |
| ticket:lookup_wrong_number | 1 | pass | 5 |
| chat:age_near_cutoff | 1 | pass | 4 |
| chat:age_clearly_below | 1 | pass | 2 |
| chat:contact_request | 1 | pass | 3 |

**Totals so far** (all batches):

| Flow | Scenario | Done (of 10) | Pass | Fail |
|---|---|---|---|---|
| enquiry | normal | 2 | 2 | 0 |
| enquiry | misspellings | 2 | 2 | 0 |
| enquiry | several_details | 2 | 2 | 0 |
| enquiry | change_mind | 2 | 2 | 0 |
| enquiry | wrong_format | 2 | 2 | 0 |
| enquiry | tenglish | 2 | 2 | 0 |
| enquiry | invalid_then_valid | 2 | 2 | 0 |
| enquiry | skip_consent | 2 | 2 | 0 |
| enquiry | double_yes | 2 | 2 | 0 |
| ticket | normal | 2 | 2 | 0 |
| ticket | misspellings | 2 | 2 | 0 |
| ticket | several_details | 2 | 2 | 0 |
| ticket | change_mind | 2 | 2 | 0 |
| ticket | wrong_format | 2 | 2 | 0 |
| ticket | tenglish | 2 | 2 | 0 |
| ticket | invalid_then_valid | 2 | 2 | 0 |
| ticket | skip_consent | 1 | 1 | 0 |
| ticket | lookup_wrong_number | 1 | 1 | 0 |
| chat | age_near_cutoff | 1 | 1 | 0 |
| chat | age_clearly_below | 1 | 1 | 0 |
| chat | contact_request | 1 | 1 | 0 |

### Failures

None.

### Notes on batch 1 (read by hand, 22 Dec 2026)

- Runner made safe this batch: new batch file per run (never overwriting), real AI calls counted with a hard
  `--max-calls` limit, 8 s between conversations, "slow down" and passing errors waited out, a clean stop on a used-up
  daily quota, the fallback reply recognised, and earlier runs skipped. It reuses the code of
  `scripts/run_test_questions.py`. Four new scenarios: `enquiry:double_yes`, `chat:age_near_cutoff`,
  `chat:age_clearly_below`, `chat:contact_request` (21 scenarios, 210 runs planned).
- Gemini was busy: 15 of the 201 AI calls failed (13 "503 high demand", 2 timeouts); the app's quick retry or the
  runner's 30 s retry (3 times) recovered every one, so no conversation ended in the fallback. Failed calls are counted,
  so the average (9.1 calls per conversation) is a little higher than normal.
- All transcripts were read: no made-up contacts, no wrong facts (the class-teacher hours "3:30 pm to 4:30 pm" are in
  ptm.md), no 24-hour times, no double save (`double_yes`: one enquiry, the same reference E-1001 repeated), no
  details shown before verification (`lookup_wrong_number`: "no ticket matches" for the wrong number), no details saved
  without consent (both skip-consent runs).
- The simulated parent, not the bot, wasted calls twice: in `ticket:wrong_format` run 2 (5 times) and
  `ticket:invalid_then_valid` run 2 (2 times) the bot asked for the name and mobile "so I can log this concern?", and
  the scripted parent's "log?" pattern answered "ya log" / "Yes please" instead of the details. Both still passed.
  To fix in the scenario script later (backlog 80).
