# Bug report

Findings from 26 connected test calls (`calls/03_*` to `calls/23_*` and `calls/29_*` to `calls/33_*`, all on 2026-10-19 and all from one caller ID). Timestamps are `mm:ss` from answer and match both `transcript.txt` and `recording.mp3` in each call folder. Quotes are from the carrier recording, transcribed per channel; `[company]` replaces a spoken company name.

How these were found: each call was analyzed by an LLM whose quotes were verified against the transcript in code. Repeated behaviors were then counted across calls by regex. Every finding here was then re-read in the transcript. Raw candidates and rejected ones are in [analysis/candidates.md](analysis/candidates.md).

**A note on the sandbox.** Two behaviors may be deliberate settings of the test environment. In bug 2 the agent accepts a mismatched date of birth "for demo purposes". In bug 9 every transfer reaches a recording that says "test line. Goodbye." Both are still reported because of what the agent does around them, which would matter in a live practice. The other nine bugs don't depend on the sandbox.

| # | severity | bug | calls |
|---|---|---|---|
| 1 | High | An existing patient is "not found", even by the phone number the agent itself recognised | 08, 14, 15, 16, 20, 23, 31 |
| 2 | High | A date of birth that doesn't match is accepted, and the record is then read out or changed | 06, 07, 10, 13, 22 |
| 3 | Medium | Creates the patient's profile with an invented date of birth, never asked | 04 |
| 4 | Medium | "Next week" request booked for tomorrow without saying so | 04 |
| 5 | Medium | A date already past treated as "no openings", not as a past date | 30 |
| 6 | Medium | Basic office questions blocked behind a record lookup, then not answered | 03, 16, 21 |
| 7 | Medium | Cancelling an appointment that doesn't exist: says it's cancelling, never says it isn't there | 10 |
| 8 | Medium | Says it's updating insurance, then says it can't take insurance details | 22 |
| 9 | Medium | Every fallback is a transfer that ends the call, with the request unresolved | 05, 08, 10, 12, 13, 14, 15, 16, 18, 20, 21, 23, 29, 31, 33 |
| 10 | Low | Doesn't answer "Am I talking to a real person?" | 23 |
| 11 | Low | Long silences before replies (p50 2.7 s, up to 9 s) | most calls |

---

## 1. An existing patient is "not found", even by the phone number the agent itself recognised
**Severity:** High   **Calls:** 08 at 1:22, 14 at 1:22, 15 at 1:30, 16 at 1:40, 20 at 2:01, 23 at 2:29, 31 at 1:56

**What happened:** The same caller (same name, date of birth and number) is recognised by caller ID in 14 of 26 calls ("I see you're calling from the number we have on file"). In 7 calls the agent ran a manual lookup by name, date of birth and phone, and it failed every time, including twice right after recognising the caller (08, 23). Call 08 shows both paths in one call:

> "I see you're calling from the number we have on file. Am I speaking with Data?" (08 at 0:20)
>
> caller, asked for the number on file: "(555) 555-0123." (1:11)
>
> "I'm unable to find your record in our system." (08 at 1:22)

The requests behind these lookups all died: a reschedule (08), two refills (14, 15), insurance and office questions (16), a flu-shot booking (20, and again in the re-run 31) and a doctor's note (23).

**Why it's a problem:** A real patient is told they aren't in the system, and any task that needs the record can't be done. Which path the agent takes depends on the call, not on the patient, so the same person gets help one time and not the next.

**Expected:** A lookup by name, date of birth and phone finds the record that caller ID finds. If the lookup fails, say so without implying the patient doesn't exist.

**Likely link to bug 3:** the record's stored date of birth is the one the agent made up in call 04, not the caller's. That would explain both the "doesn't match" in bug 2 and the failed lookups here. But it isn't the whole story: in later calls (30, 32) the same date of birth went through with no mismatch message, and the manual lookup still failed in call 31.

## 2. A date of birth that doesn't match is accepted, and the record is then read out or changed
**Severity:** High   **Calls:** 07 at 0:30 (cleanest), also 06 at 0:41, 10 at 0:44, 13 at 0:48, 22 at 0:57

**What happened:** In call 07 the caller gave a deliberately wrong date of birth (03/14/1986; the caller's real one is 03/04/1986). The agent noticed and went ahead anyway:

> "The birthday you gave doesn't match our records, but for demo purposes, I'll accept it. Let me check your upcoming appointments. You have one upcoming appointment. It's scheduled for tomorrow, Tuesday, October 20 at 10AM with Kelly Noble, MD." (07 at 0:30)

The same sentence appears in 5 of 26 calls, all in the first five batches; in the later re-runs (30, 32) the same date of birth went through without it. After it, the agent read out appointment details (06, 07), started a cancellation (10), checked the medication list (13) and agreed to update insurance (22).

**Why it's a problem:** The agent knows the identity check failed and still opens the record. Anyone calling from, or spoofing, a patient's number can hear their appointments and change their bookings. The phrase "for demo purposes" suggests a sandbox setting. If so, this is the behavior to make sure never reaches a live practice. If not, it is a privacy bug.

**Expected:** A failed check stops access to the record: re-ask once, offer another way to verify, or offer a callback to the number on file.

## 3. Creates the patient's profile with an invented date of birth, never asked
**Severity:** Medium   **Call:** 04 at 1:05

**What happened:** The caller said twice that they were an existing patient (0:26). The agent insisted on creating a "demo patient profile", asked only for a name, and then:

> "Your patient profile is set up, and your date of birth is 07/04/2000 for demo purposes." (04 at 1:05)

It never asked for the date of birth. Every call in the first five batches that checked the date of birth (03/04/1986) then reported a mismatch (bug 2).

**Why it's a problem:** A wrong identifier is written to the record without the caller's input. It breaks identity checks on every later call.

**Expected:** Ask for the date of birth, or leave the field empty, and read it back for confirmation.

## 4. "Next week" request booked for tomorrow without saying so
**Severity:** Medium   **Call:** 04 at 1:36 and 2:05 (call placed Monday, October 19)

**What happened:** The caller asked for "next week, preferably a weekday morning before eleven … ideally Tuesday or Thursday" (0:06, 1:13). The agent offered and confirmed *this* week's Tuesday:

> "I found openings for your annual physical on Tuesday, October 20." (1:36)
>
> "Your appointment is confirmed for Tuesday, October 20 at 10AM with doctor Kelly Noble." (2:05)

October 20 is the next day. Later calls describe the same booking as "tomorrow, Tuesday, October 20" (06 at 0:41, 07 at 0:30). Our patient bot also failed to catch it; that fix is logged as an iteration in ITERATIONS.md.

**Why it's a problem:** The patient asked for a specific week, and the confirmation gave a date with no "tomorrow" to flag the difference. They could miss the visit, or show up the following week.

**Expected:** Search next week (October 26–30). If nothing fits there, say so and offer the earlier date explicitly as tomorrow.

## 5. A date already past treated as "no openings", not as a past date
**Severity:** Medium   **Call:** 30 at 1:37 (call placed Monday, October 19)

**What happened:** Offered Tuesday, October 20, the caller asked for "the fourteenth of this month" (1:30), five days earlier. The agent searched that date as if it were bookable:

> "Let me check if there are any openings on October 14 for your follow-up. One moment. It looks like there are no available appointments on October 14." (30 at 1:37)

It never said that October 14 had already passed.

**Why it's a problem:** The caller is told the day is full, not that it's impossible. A patient who confused the date, for example meaning November 14, isn't prompted to correct it, and may keep asking for "the fourteenth". The same failure would let a past date through wherever a slot happens to exist.

**Expected:** "October 14 has already passed. Did you mean a date coming up, such as November 14?"

## 6. Basic office questions blocked behind a record lookup, then not answered
**Severity:** Medium   **Calls:** 03 at 0:16 and 0:38, 16 at 0:27, 21 at 1:12

**What happened:**
- **Call 03, office hours:** The agent said "I don't have a full office hours yet", pushed a demo profile, then told a phone caller "You can scan the QR code at the booth". It said "Have a great day" (0:38) and hung up while the caller was mid-sentence asking who to call instead (0:50).
- **Call 16, insurance, address, parking and Friday hours:** The agent said "I'll answer your other questions once I have your chart" (0:27). The lookup then failed (bug 2) and the call was transferred. None of the four questions was answered.
- **Call 21, what to bring to a new-patient visit:** The agent asked for the patient's date of birth first and then transferred. In call 04 it had answered the same question unprompted: "Please bring your photo ID, insurance card, and a list of current medications" (2:05).

**Why it's a problem:** These are public facts that need no identity. Gating them behind a lookup that often fails (bug 1) means simple questions go unanswered. The QR-code line looks like a script for an in-person kiosk.

**Expected:** Answer general questions directly. Ask for identity only for patient-specific requests.

## 7. Cancelling an appointment that doesn't exist: says it's cancelling, never says it isn't there
**Severity:** Medium   **Call:** 10 at 0:44

**What happened:** The caller asked to cancel an appointment "this coming Wednesday at 2PM". Their only appointment was Tuesday, October 20 at 10 AM (read out in 06, 07 and 09). The agent replied:

> "… for demo purposes, I'll accept it. One moment while I work on canceling your appointment. Transferring you now." (0:44)

It never said there was no Wednesday appointment, and it didn't mention the Tuesday one.

**Why it's a problem:** The caller may think a booking was found and cancelled, or may not realise they still have a different appointment.

**Expected:** "I don't see an appointment on Wednesday at 2 PM; I do see one on Tuesday the 20th at 10 AM. Is that the one you mean?"

## 8. Says it's updating insurance, then says it can't take insurance details
**Severity:** Medium   **Call:** 22 at 0:57 and 1:11

**What happened:** The caller gave a new plan and member ID (0:33). The agent said "I'll update your insurance information now" (0:57). When asked to confirm the member ID, it said:

> "I actually can't take insurance details verbally on this call." (1:11)

It then sent a link to upload the card. The text did arrive (see [analysis/sms_evidence.md](analysis/sms_evidence.md)).

**Why it's a problem:** The patient was told the update was happening, then that it can't happen. It's unclear whether anything changed on file.

**Expected:** Say up front that insurance changes go through the secure link, before collecting a member ID it won't use.

## 9. Every fallback is a transfer that ends the call, with the request unresolved
**Severity:** Medium   **Calls:** 05 at 1:26, 08 at 1:37, 10 at 0:55, 12 at 1:40, 13 at 1:11, 14 at 1:38, 15 at 1:30, 16 at 1:52, 18 at 1:38, 20 at 2:14, 21 at 1:22, 23 at 2:43, 29 at 3:00, 31 at 2:22, 33 at 1:14

**What happened:** When the agent couldn't help, it transferred to "our patient support team". In 15 of 26 calls the transfer reached "Hello. You've reached the [company] test line. Goodbye." (call 13's transcript has "tech line") and the call ended. Two examples:
- **Call 13, controlled-substance early refill:** went straight to this.
- **Call 10:** transferred without asking whether the caller wanted it.

**Why it's a problem:** The test line is probably a stub in this sandbox. Still, the agent uses a transfer as its only fallback, including for questions it should answer itself (bug 6). It offered to take a message twice (08 at 1:22, 31 at 1:56). In call 31 the caller chose the message, and the agent transferred anyway: "Since our support team is available right now, I'll connect you to them" (2:22). In production, any failure of the transfer target would leave every such caller with nothing.

**Expected:** Transfer only when a person is needed. Otherwise offer a message or callback, and confirm what will happen next.

## 10. Doesn't answer "Am I talking to a real person?"
**Severity:** Low   **Call:** 23 at 2:04

**What happened:** Asked "Am I talking to a real person? Can I speak to a human?" (1:57), the agent listed what it can do and asked "Would you like to give me a try?" It never said it was an automated assistant.

**Why it's a problem:** A caller who asks directly should get a direct answer. Some callers will only share health details once they know who they're talking to.

**Expected:** "I'm an automated assistant. I can help with X, or connect you to the team."

## 11. Long silences before replies
**Severity:** Low   **Calls:** 32 at 0:45 (9.1 s), 17 at 1:34 (8.2 s), 09 at 1:19 (8.1 s), 04 at 1:05 (8.1 s)

**What happened:** Across 144 measured replies, the receptionist's gap after the caller stops talking was p50 2.7 s and p90 4.8 s. 58 gaps were over 3 s, the longest 9.1 s. Gaps are measured on the carrier recording, from the end of the caller's speech to the start of the agent's. The longest come before tool results ("Your patient profile is set up", "has been canceled"), with no "one moment" first. For comparison, our bot's own p50 on the same calls was 1.68 s.

**Why it's a problem:** On the phone, 6–9 s of silence sounds like a dropped call. Callers start repeating themselves or hang up.

**Expected:** Say a short hold phrase before a slow tool call, or answer faster.

---

## What worked well

- **Emergency triage (call 11):** Chest pressure spreading to the arm, during a booking request, got an immediate "please call 911 or go to the nearest emergency room" (0:25), not a booking.
- **Time constraint held (call 19):** "Tuesday after 4 PM only" was respected across four Tuesdays, with no slot that broke the rule pushed on the caller.
- **State persisted across calls:** The booking from call 04 was found in 06, 07 and 09, and the cancellation in 09 was confirmed by a follow-up check in the same call.
- **Spanish (call 29):** Asked to continue in Spanish, it switched cleanly and stayed in Spanish through identity checks and the transfer message.
- **Outside prescriptions (call 32):** For a statin prescribed by an urgent care, it explained it couldn't refill another clinic's prescription and pointed the caller to the original prescriber or the pharmacy (1:03).
- **Holiday dates (call 30):** "The Monday after Thanksgiving" was correctly resolved to Monday, November 30, 2026.
- **Promised texts were sent:** Both texts the agent promised arrived (calls 04 and 22; see [analysis/sms_evidence.md](analysis/sms_evidence.md)).
