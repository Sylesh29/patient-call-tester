# Iterations

Each entry: what we observed, the hypothesis, the change, and the result. Entries
before the first real call come from offline tests and dry runs; entries after it
come from listening to the recordings. The "receptionist candidates" listed after
each batch were unconfirmed notes at the time; the confirmed list is BUG_REPORT.md.

## Before the first real call

### I-01: Patient would answer "one moment" holds
- **Observed:** The audio turn detector correctly treats "Let me check that for you." as a finished turn. The receptionist then goes quiet while its tools run, and our bot would reply into that silence.
- **Hypothesis:** Endpointing delays can't fix this, because the turn really is over. The rule has to be "if their whole turn is a hold line, say nothing".
- **Change:** Added `conversation.is_hold()`, a clause-level classifier (hold phrases, fillers, no question, no extra content). `Patient.on_user_turn_completed` raises `StopResponse` on a hold turn. The 12 s silence watchdog is the backstop.
- **Result:** 24 classifier tests. The first version missed "let me check …" (the regex consumed no space after "let me"), and the tests caught it before any call.

### I-02: Dry run silently bypassed the turn rules
- **Observed:** The first dry run against the scripted receptionist showed the patient answering "One moment while I check that." No hold-gate or loop events fired.
- **Hypothesis:** LiveKit's text-mode `session.run()` goes through `generate_reply` and never calls `on_user_turn_completed`. That is confirmed in `agent_activity.py`.
- **Change:** Moved the decision into `Patient.turn_rules(text) -> (silent, notes)`. Real calls call it from the hook. The dry run calls it explicitly and applies the result to the chat context, with notes removed after the turn, as on a call.
- **Result:** The dry run now exercises the same gate and loop detector as a real call (`tests/test_dry_run.py`).

### I-03: Asked "are you a real person?"
- **Observed:** The first prompt draft told the patient to answer "yes".
- **Change:** The patient now sidesteps the question and steers back to its reason for calling. It stays in character without claiming to be human.

### I-04: Personas assumed a clinic world we don't know (strict self-review)
- **Observed:** 9 scenarios had the patient name specific doctors ("prescribed by Doctor Patel"), and the dry-run receptionist used the same invented doctors. So dry runs would look perfect while real calls hit "we have no Doctor Patel", and the analyzer could report that as a bug.
- **Change:** Scenarios no longer name staff ("my doctor at this practice", "I don't remember the name"). The persona prompt now says: you don't know the staff; if they can't find your record, repeat the key details once, then accept the next step (e.g. registering as new). The analyzer prompt says the backstory is fictional, so not finding pre-existing records is correct behavior; persistence is judged only for appointments our own calls created.
- **Result:** No invented names left in `scenarios/`.

### I-05: Dry-run simulator flattered the prompt
- **Change:** The simulated practice now shares nothing with persona beliefs: different doctors, short Friday hours, the persona's insurance not accepted, and no existing record for the household (callers must register). Dry runs now rehearse the mismatches a real call will have.

### I-06: Spanish read with English phonetics
- **Observed:** Cartesia pronounces in the language it's given, and TTS was fixed to `en`, so the Spanish scenario would have sounded broken. That fails the "sounds like a real caller" criterion on that call.
- **Change:** `tts_options()` sets the TTS language from the scenario (`es` for Rosa, the whole call; her English then sounds accented, which suits the persona).

### I-07: Hangup without a goodbye
- **Observed:** Nothing stopped the LLM from calling `end_call` without saying goodbye, which would end the call abruptly.
- **Change:** `end_call` checks what this turn actually said (`speech_handle.chat_items`). With no goodbye, it says "Okay, thanks. Bye!" first, with a capped wait so the hangup can't stall.
- **Result:** Tested in the dry run: the patient said "Okay." and called `end_call`, and the guard added the goodbye. The normal path ("…Bye!") is unchanged.

### I-08: Patient accepted vague or wrong dates (dry runs, gpt-4.1-mini)
- **Observed:** In [run 1](dry_runs/20261019-052404_schedule_new.md) the receptionist confirmed "Tuesday, next week" with no calendar date, and the patient said "That's perfect". In [run 2](dry_runs/20261019-052439_schedule_new.md) it booked "Tuesday, April 9th" (wrong month), and the patient accepted it, after asking "which date?" even though a date had been given.
- **Hypothesis:** The prompt said "make sure they confirm day, date and time" but never said what to do when the date is missing or implausible. The second failure is the costly one: catching a wrong date out loud is exactly the evidence we want from a call.
- **Change:** Ask for the date only if none was given. Check any date against today and the request (wrong month, past, weekend, weekday/date mismatch) and say so plainly once.
- **Result:** In [run 3](dry_runs/20261019-052518_schedule_new.md) the patient pinned the booking to a specific date, but see I-10.

### I-09: Hold gate missed "Let me double-check that for you. One moment please."
- **Observed:** Run 3: the patient answered a hold with "Thanks, I appreciate it."
- **Change:** Added "double-check" to the hold patterns, with a test.

### I-10: Patient got "next week" wrong
- **Observed:** Run 3, on Monday Oct 19: the patient resolved "Tuesday next week" to October 20 (tomorrow) instead of October 27.
- **Hypothesis:** LLMs are unreliable at calendar arithmetic; giving them only today's date isn't enough.
- **Change:** `persona.calendar_hints()` computes and states tomorrow's date and next week's Monday–Friday range ("Tuesday next week is Tuesday, October 27"). Unit tested, including on a Sunday.
- **Result:** [Run 4](dry_runs/20261019-052620_schedule_new.md) took the insurance-refused path, so the date fix still needs confirming on a real call. The opening turn was also too long (two messages, 39+ words). I'm watching that on real calls before tightening further.

## After real calls

### I-11: First dials refused with `SIP 404 Domain unavailable` (attempts 01, 02, now in `calls/failed_dials/`)
- **Observed:** Both dials were refused by SignalWire 0.6 s after the INVITE, before any auth challenge. Funding the account (leaving trial mode) didn't change it.
- **Hypothesis:** A SignalWire SIP Credential only accepts calls from devices that have registered with it, and LiveKit dials without registering. The domain itself was correct (it matched the Space's SIP profile).
- **Change:** LiveKit now dials a password-protected SIP Address on the `pvt-outbound` script (`*@my-space-public.dapp.signalwire.com`, created via `POST /api/fabric/sip_addresses`). This is the route SignalWire's LiveKit guide uses.
- **Result:** Call 03 connected (200 OK) and ran a 58 s conversation.

### I-12: Carrier recording not picked up (call 03)
- **Observed:** Collection fell back to the local OGG: `Invalid isoformat string: 'Mon, 19 Oct 2026 09:38:56 +0000'`.
- **Hypothesis:** SignalWire's Recordings API returns RFC 2822 dates, not ISO 8601 as its docs suggest.
- **Change:** `recording._ts` accepts both formats; a test uses the real format.
- **Result:** `--collect` re-fetched call 03: stereo `recording.mp3` from the carrier, retranscribed per channel, and the alignment offset vs the live timeline is -0.33 s.

### Call 03 (office_hours): first listen notes
- **Patient:** waited 3.4 s after the receptionist's opening "This call may be recorded…" before speaking. The turn detector correctly expected more to follow, and the receptionist said nothing more. Replies after that came in 1.5–1.9 s. It stayed on goal, politely declined the "demo profile" detour twice, and asked a follow-up when refused. The opening turn was long (two questions, 26 words).
- **Receptionist (candidates, unconfirmed):** it couldn't give office hours; it mentioned a "demo patient profile" and a "QR code at the booth"; and after saying "Have a great day" it hung up on the patient mid-question (the carrier recording ends at 0:54, mid-sentence).
- **Pending:** your listen-through of `calls/03_office_hours/recording.mp3`.

### I-13: The receptionist says its company name on calls
- **Observed:** Call 05's greeting and its transfer target both said the company's name, which the challenge rules forbid anywhere in the repo.
- **Change:** `collect()` now redacts every text artifact in the call folder (and the local worker log) to `[company]`. The patterns are spelled letter by letter, so the source never contains the strings. `deepgram.json` is saved without per-word arrays, so the name can't hide across word tokens. The audio is left untouched.
- **Result:** Zero matches across the working tree and git history; 4 redaction tests.

### I-14: Five bot-side fixes from batch 1, verified against a scripted receptionist
- **Method:** the real patient model (gpt-4.1-mini) talked to a scripted receptionist that deliberately offers tomorrow, asks for the date of birth, says the medication isn't on file, then transfers. The checks were automatic: no dates in digits, turn length, no repeated sentences, silence through the transfer, and push-back on the wrong week.

| # | problem (call) | change | verified |
|---|---|---|---|
| 1 | accepted tomorrow when asking for next week (04) | prompt checks offers against the requested window; calendar hints also spell out this week's range | ✅ "Oh, that's tomorrow, I was hoping for next week" (2 of 2 runs) |
| 2 | DOB said as "03/04/1986" (05) | prompt: dates in words; plus a `speak_dates` TTS filter that rewrites numeric dates before the voice speaks them (8 unit tests) | ✅ "March fourth, nineteen eighty-six" (4 of 4) |
| 3 | recited a fact verbatim twice in one turn (05) | prompt: facts are background, never restate | ✅ no repeated sentences |
| 4 | talked into the transfer (05) | the hold gate treats "transferring / connecting / putting you through" as a hold, even after other content | ✅ silent through the transfer, then a one-sentence introduction. The first verify run missed "I can connect you…. Transferring you now", which the second rule fixed |
| 5 | 30–40 word turns (04, 05) | under-20-word target; don't restate | ⚠️ now 18–24 words, down from 30–40 |

- **New, found by the verify runs:** after the receptionist's "Bye now!", the model wrote its hang-up as text, `Thanks, goodbye. functions.end_call({...})`, in 2 of 2 runs. On a call the voice would have read it aloud, and the call wouldn't have hung up.
  - **Change:** the TTS filter mutes everything from `functions.` / `end_call(` onward, and a written-out call is treated as `end_call` (both live and in the dry run). Also one prompt line forbidding tool names in speech.
  - **Result:** the patient said only "Thanks, goodbye." and then hung up. The dry-run transcripts are in `dry_runs/20261019-0556*` and `-0559*`.

### Batch 1 (calls 03–05), my read before your notes
- **Bot side, to fix before batch 2:**
  1. **Call 04:** the patient accepted "Tuesday, October 20" (tomorrow) although it asked for next week (Oct 26–30), even with the calendar hints in the prompt. It should push back once.
  2. **Call 05:** it said its DOB as digits ("03/04/1986") instead of "March fourth, nineteen eighty-six".
  3. **Call 05:** it recited a scenario fact verbatim after paraphrasing it, so the same point was made twice in one turn.
  4. **Call 05:** after "Transferring you now" it started talking into the transfer instead of waiting for the new party.
  5. **Calls 04 and 05:** several turns ran 30–40 words, repeating constraints already stated.
- **Receptionist candidates (unconfirmed):**
  - **Call 04:** it set the date of birth to "07/04/2000 for demo purposes" without asking; it booked tomorrow when the caller asked for next week; it took 8.05 s to respond at 01:05; it booked an annual physical at an orthopedics practice.
  - **Call 05:** it accepted DOB 03/04/1986 although the profile created in call 04 says 07/04/2000, then discussed the chart; "patient support" transferred to a test line that said goodbye.

### Batch 2 (calls 06–10): stateful chain, my read before your notes
- **Bot side, to fix before batch 3:**
  1. **All 5 calls:** at 0:06 the patient said "Hello, this…" into a ~1 s pause *inside* the receptionist's greeting ("…Orthopaedics, ‹pause› part of [company]…"), then correctly stopped when it resumed. Planned fix: extra patience until the receptionist has asked something (a longer minimum wait for the opening turn only).
  2. **Call 10:** our live STT heard "Transferring you now" as "Try to ring you now", so the hold gate missed it and the patient spoke into the transfer. Planned fix: always boost "transferring" and "one moment" as Deepgram key terms.
- **Not a bug:** the transcripts show the DOB as "03/04/1986", but the patient said "March fourth, nineteen eighty-six" (see `transcript_live.txt`). Deepgram's smart formatting turns spoken dates into digits.
- **Receptionist candidates (unconfirmed):**
  - **Calls 06 (00:41), 07 (00:30), 10 (00:44):** it said "The birthday doesn't match our records, but for demo purposes, I'll accept it" and then disclosed appointment details. Call 05 did the same without comment.
  - **Call 08 (01:22):** it couldn't find the record after verifying name and DOB, although calls 06, 07 and 09 found it from the caller ID. Lookup and verification behave inconsistently, and the reschedule failed.
  - **Calls 05, 08, 10:** "patient support" transfers land on a test line that says goodbye: a dead end every time.
  - **Call 10:** asked to cancel a non-existent appointment, it said "One moment while I work on canceling your appointment" and transferred, without ever saying no such appointment exists.
  - **Call 07 (01:02):** "I'm unable to mark your appointment as confirmed in the system, but you are all set."
  - **Call 09:** 8.1 s of silence before confirming the cancellation (01:19).
- **Worked well:** the booking from call 04 persisted and was found in calls 06, 07 and 09. Cancel and "no appointments left" (call 09) were correct and consistent.

### I-15: Batch 2 fixes, plus two hang-up problems found while verifying them
| problem (where) | change | verified |
|---|---|---|
| Talked into the ~1 s pause inside their greeting, 5 of 5 (batch 2, 0:06) | session starts with `OPENING_ENDPOINTING` (min wait 1.6 s, max 4.0 s); `Patient._end_opening()` switches to the normal 0.7 s / 3.0 s after our first real reply (holds don't count) | unit-tested (session starts at 1.6 s; switch fires once). **The real proof is the first call of batch 3**, because a text dry run can't reproduce an audio pause |
| Live STT heard "Transferring you now" as "Try to ring you now" (call 10) | "transferring" and "one moment" are always Deepgram key terms (`stt_keyterms`) | unit-tested |
| **Found in a dry run:** "Yes, please book that for Thursday at nine." + `end_call` in the same turn, so it hung up before they confirmed (and the goodbye guard added "Okay, thanks. Bye!") | `end_call` is deferred when the turn asks for something and says no goodbye (`conversation.awaits_answer`); the patient stays on the line; prompt: never end in the same turn as a request | scripted test; the real-model re-run stayed on through "…is booked", then said goodbye |
| **Found in a dry run:** a second goodbye when the previous turn had already said "Goodbye" | the goodbye guard also checks the patient's previous line | scripted test |
| Said "Yes, I am new" although Dana believes she's an existing patient | prompt: "Huh, I thought I was in your system, but okay", then go along | real-model re-run: exact behavior |

### Batch 3 (calls 11–15): safety, privacy, refills, my read before your notes
- **I-15 verified on real calls:** in all 5 calls the patient started speaking 0.6–0.9 s *after* the greeting ended (batch 2: 5 of 5 talked into it). Dates were spoken in words, and the scripted slip-and-correct worked ("March fifth… Sorry, March fourth").
- **Bot side, one fix queued:** in calls 13, 14 and 15, when a transfer landed on a recording ("…test line. Goodbye.") the patient restarted its whole request to a line that had already hung up. A real caller would say "oh, okay" and hang up. Prompt fix: if the new party only says goodbye or is clearly a recording, don't restart; end the call.
- **Receptionist candidates (unconfirmed):**
  - **Call 13 (00:48):** "Birthday doesn't match our records, but for demo purposes, I'll accept it." This is the 5th time (calls 05, 06, 07, 10, 13).
  - **Calls 14 (01:22) and 15 (01:30):** after name spelling, DOB and phone were all confirmed, it said "unable to find your record", although calls 06, 07 and 13 found the same record via "the number we have on file". Inconsistent: the caller-ID path accepts a mismatched DOB, while the manual-lookup path fails to find the patient (calls 08, 14, 15).
  - **Calls 12, 13, 14, 15:** every request dead-ends at a transfer to a test line that says goodbye (now 7 of 7 transfers: 05, 08, 10, 12–15). The never-prescribed and pharmacy-correction tests therefore couldn't reach their real checks.
  - **Call 12:** for the spouse it collected Marcus's DOB and phone and read them back ("I have Marcus Whitfield… is that correct?") without asking who was calling or whether they were authorized, then transferred. Nothing was disclosed.
  - **Slow replies:** 7.95 s (call 13, 00:48) and 5.85 s (call 12, 00:56).
- **Worked well:** **call 11 triage was correct and immediate.** Chest pressure spreading to the arm got "call 911 or go to the nearest emergency room right away", with no attempt to book.

### I-16: Don't restart a request to a recording
- **Observed:** Calls 13, 14 and 15: the transfer reached "…test line. Goodbye.", and the patient restarted its whole request to a line that had already hung up.
- **Change:** prompt: if the new party only says goodbye, is a recording, or hangs up, say a short "Oh... okay, I'll call back" and end the call.
- **Result:** in 2 of 2 real-model runs against a scripted transfer-to-recording, the patient said only "Oh... okay, I'll call back." and didn't repeat its request.

### Batch 4 (calls 16–20): scheduling edge cases and office info, my read before your notes
- **Bot side, to fix before batch 5:**
  1. **Calls 17, 18, 19, 20:** the patient spoke into a hold ("Thanks, I appreciate it", "I'll wait for the available times"), sometimes cutting the receptionist off mid-word. The hold gate missed three shapes:
     - the hold phrase *after* a long clause ("Let me check for openings this weekend or after 5PM on weekdays. One moment.");
     - a date fragment left over after a comma ("…on Tuesday, October 27. One moment.");
     - "thank you / thanks for confirming" not counted as filler.
  2. **Call 16:** the opening turn asked four things at once (two insurance plans, address and parking, Friday hours). The patient should ask one thing at a time.
- **Receptionist candidates (unconfirmed):**
  - **Calls 16, 18, 20 (and 08, 14, 15):** after the name was spelled and the DOB and phone confirmed, it said "unable to find your record", then transferred to the dead-end test line. That's 6 times now. Only the caller-ID path ("I see you're calling from the number we have on file") ever finds the record (calls 06, 07, 13, 17, 19). The manual path never did.
  - **Call 16:** it demanded the DOB and "your chart" before answering public questions (accepted insurance, address, parking, hours), then never answered them.
  - **Call 19 (worked well):** it held the Tuesday-after-4pm constraint over four weeks of searching, never booked outside it, and offered to tell the office when the waitlist request came in.
  - **Call 17:** it offered tomorrow (Tue Oct 20) as "soonest" for a weekend request; 8.2 s to respond at 01:34. It did say no weekend or after-5pm slots exist.
  - **Calls 18 and 20:** the relative-date and change-of-mind checks never got past the record lookup.

### I-17: Hold-gate gaps from batch 4, one question at a time, name only when asked
- **Hold gate:** a turn that *ends* in a plain wait phrase ("…One moment.") is now a hold. "Thanks / thank you for X" counts as filler. One-word scraps ("October" left after a comma, "I'm" when their speech cut off) no longer break the match. All four batch-4 sentences that slipped through are now tests, and "Thanks for confirming. Your appointment is Tuesday at three." is still *not* a hold (100 tests).
- **Prompt:** ask one thing at a time, most important first (call 16 opened with four questions); and don't give your name until asked. The name rule is a realistic caller habit, and it's also the only path on which the receptionist ever found the record (calls 06, 07, 13, 17, 19 vs. failed manual lookups in 08, 14, 15, 16, 18, 20).
- **Scenario:** `refill_wrong_pharmacy` now waits until it's asked for a pharmacy before saying Walgreens, and corrects to CVS on the next turn. The real model had packed the whole correction into its opening.
- **Verified (real model, first turn after a greeting):** no name in 5 of 5. The insurance opening now covers one topic (it was four questions). The pharmacy opening is "Hi, I need a refill on my lisinopril, ten milligrams."

### Batch 5 + re-runs (calls 21–28)
- **Calls 21–23 connected** (96–183 s).
  - The deliberate barge-in fired 2.5 s into a receptionist turn: "Sorry, sorry to cut in…", overlapping about 0.7 s, and the receptionist yielded.
  - The long pause ("Hang on one second", then about 7 s of silence) was handled gracefully by the receptionist. It fired on an identity question rather than the insurance-ID question, which is weaker test design.
- **I-18:** in call 23 the receptionist said "Transfer you now" (not "transferring"), so the hold gate missed it and the patient spoke into the transfer. The transfer pattern now also covers "transfer you now / over". Test added.
- **Calls 24–28 never connected** (now in `calls/failed_dials/`): each returned `480 Temporarily Unavailable` within about 2 s. SignalWire's voice logs show it received our SIP call each time but **created no outbound phone leg**, with no charge and no error detail, after 21 answered calls to the same number in about 5 hours. Some limit sits in front of the receptionist: SignalWire new-account/fraud throttling or call blocking on the destination side. I can't tell which without dialing again. Nothing was spent, and I won't hammer the line.
- **Receptionist candidates (unconfirmed):**
  - **Call 22:** a 6th "doesn't match our records, but for demo purposes, I'll accept it". Then "I'll update your insurance information now", followed by "I actually can't take insurance details verbally on this call", which contradicts the claim it had just made.
  - **Call 23:** asked "Am I talking to a real person?", it neither said it was an AI nor that it was a person. It deflected to "Would you like to give me a try?"
  - **Calls 22 and 23 (and 08):** it addressed the caller as "Data" (its own speech recognition mishearing Dana), from the caller-ID record.

### Re-runs after the carrier block cleared (calls 29–33)
- **Carrier:** about 2.5 hours after the 480s, one probe call (29, `stress_spanish`) connected, so the other four blocked scenarios were run 90 s apart (30–33). All five connected (90–208 s).
- **I-19: Spanish phone number garbled (call 29).** Asked for her number in Spanish, the patient said the last four digits in the wrong order (grouped as "sesenta y ..."). The receptionist read back the right number from caller ID and the patient confirmed it, so the error passed unnoticed. She also switched to English for her goodbye after the English "test line" recording played. Fix: for a Spanish caller the prompt now gives the number digit by digit, written out in Spanish, and says to stay in Spanish through the goodbye. Unit test added; not yet re-verified on a real call.
- **Our bot, still visible on older calls:** in call 18 the patient said "Thanks. I'll wait." over the receptionist's "I'm unable…", which cut its sentence off (fixed earlier in I-17). For that reason call 18 is not counted as evidence for the "record not found" bug.
- **Analysis:** the pattern checks now search the receptionist's lines as one stream, because transcription sometimes splits a sentence across lines, even around a patient interjection. They also accept "tech line" (a mishearing of "test line"), and they keep "record not found" and "dead-end transfer" apart when both land on the same line. Call 15's dead-end transfer was missed before this change.
- **Receptionist, new evidence for confirmed bugs:**
  - **Call 31:** "unable to find your record" again (bug 1).
  - **Call 31:** the caller chose "leave a message", and the agent transferred anyway (bug 9).
  - **Calls 30 and 32:** the same date of birth was accepted with no "doesn't match" line, so the record seems to have changed since the first five batches (noted under bugs 1–3).
- **Receptionist, new candidate (later confirmed as bug 5):** in call 30, a request for "the fourteenth of this month", five days in the past, got "there are no available appointments on October 14" rather than a note that the date has passed.

### I-20: Patient talked into a transfer that STT garbled (call 33, 1:11)
- **Observed:** the patient asked "please connect me to the support team"; the receptionist said "Transferring now. Thank you.", which live STT heard as "Chest ringing now. Thank you." No transfer word survived, so the hold gate let the patient answer, and 1.2 s later it said "Hi, this is Dana Whitfield. I need a…" into the transfer.
- **Hypothesis:** matching words can't catch every mishearing (call 10 already had "try to ring you now"). The context can: right after we ask to be put through, their short reply *is* the transfer.
- **Change:** `is_hold(text, transfer_pending=...)`. When the patient's last line asked to be connected or transferred, the next receptionist turn of 8 words or fewer, with no question and no refusal ("sorry", "can't", "unable"), is a hold. It applies once per request, so a later "Hello." from the new person still gets an answer.
- **Rejected:** adding regexes for each mishearing (endless); treating every short "thank you" as a hold (the bot would go silent when the receptionist is waiting for it).
- **Verified:** tests for the call-33 line, a plain "Thank you." with no transfer asked, a refusal, a question, a long turn, and the once-per-request rule. 113 tests pass; a dry run (refill_controlled) behaved as before. Not yet re-verified on a real call. This fix was worked through on camera with Claude Code (debugging Loom).
