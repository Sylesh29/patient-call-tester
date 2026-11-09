# Architecture

The two paragraphs below are the summary. The sections after them give each decision with the alternatives I rejected, and the measured latency and cost.

The bot is judged first on whether it sounds like a real caller, so most of the design is about turn-taking, not features. A LiveKit agent dials out over SIP through SignalWire and runs a classic STT → LLM → TTS pipeline (Deepgram Nova-3 → gpt-4.1-mini → Cartesia Sonic 3.5). An outbound callee speaks first, so the bot never greets: it waits for the receptionist, and LiveKit's audio turn detector decides when the receptionist has actually finished. That detector models intonation as well as words, so a mid-sentence pause ("let me see… okay") doesn't trigger a reply. The one case the detector can't solve is the receptionist saying "One moment, let me check that" and going silent while its tools run. That *is* a finished turn, and an eager bot fills the silence. I handle it in code rather than in the prompt. If a receptionist turn is nothing but a hold line, `on_user_turn_completed` raises `StopResponse` and the patient waits; a 12 s silence watchdog is the backstop. The other guards that a prompt can't guarantee also live outside the LLM: repeated-question detection, the polite wrap-up at 3:15, the hard cut at 4:00, and the 8 s no-greeting hangup. The patient prompt itself is written for the ear: one or two short sentences, numbers spoken the way people say them, steer toward the goal, check every read-back.

Evidence matters as much as the conversation, because a bug report is only as good as its quote. Each call is recorded twice: the carrier records the receptionist's leg in stereo from answer (what actually crossed the phone line, one side per channel), and the agent keeps the SDK's stereo session recording as a fallback. After the call, the recording is retranscribed offline per channel with Deepgram's prerecorded API. That transcript, not the live STT, is the source for every quote and timestamp, so a finding never rests on our own mishearing, and "call 07 at 1:23" means the same instant in the transcript and the audio. A strong LLM then proposes candidate findings, but code decides what survives. Every quote must match a receptionist line near the claimed time, or it is dropped. Turn-taking problems are measured from the audio timestamps. Cross-call problems (contradictory answers, bookings that don't persist, weekday/date mismatches) are found by replaying extracted facts in code. Nothing reaches BUG_REPORT.md until a human has listened and confirmed it.

## Decisions

**Pipeline, not speech-to-speech.** This is required, and I'd choose it anyway. Separate stages let me gate turns in code (`StopResponse` on holds), log per-stage latency (end-of-utterance delay, LLM time to first token, TTS time to first byte), and swap a component without touching the rest. *Rejected:* realtime/speech-to-speech models and hosted voice platforms, which the brief forbids.

**LiveKit Agents 1.8.8** (pinned; `livekit` 1.1.20, `livekit-api` 1.2.2, plugins 1.8.8). The current stable line as of Oct 2026. I avoided the `2.0.0b1` beta. *Note:* the worker runs in `dev` mode (`python -m patient_bot.agent dev --no-reload`). With LiveKit Cloud credentials, that gives the full `v1` audio turn detector and adaptive interruption handling. In `start` mode outside LiveKit Cloud, the SDK silently drops to the smaller `v1-mini` detector. `dev` prints a deprecation notice in 1.8 but works on the pinned version.

**STT: Deepgram Nova-3, streaming, en-US** (`multi` for the Spanish scenario), with `keyterm` boosting for names and drug names (Whitfield, lisinopril, alprazolam…). Strong on 8 kHz phone audio, and it returns word-aligned transcripts, which adaptive interruption needs. *Rejected:* Deepgram Flux, whose built-in end-of-turn logic would compete with the turn detector; I prefer one source of truth for turns.

**LLM: gpt-4.1-mini**, temperature 0.7, max 120 output tokens. The patient needs low time to first token, not deep reasoning. *Rejected:* gpt-5-mini and similar reasoning-first models, which take longer to produce the first token. Measured over 26 real calls: TTFT p50 0.49 s, p90 0.74 s.

**TTS: Cartesia Sonic 3.5**, one adult female voice for every caller (all personas are women, so there's no voice/persona mismatch). The plugin's default voice (Katie), kept after listening to the first real calls. Very low time to first audio and natural phone prosody. *Rejected:* `sonic-2` and `sonic-turbo`, which retire on 2026-10-20; ElevenLabs, which has higher first-byte latency and cost. Measured: TTFB p50 0.14 s, p90 0.16 s.

**Turn detection and interruptions.** Audio turn detector. Fixed endpointing at min 0.7 s / max 3.0 s, deliberately more patient than the 0.3 / 2.5 s defaults, because a talking-over-them bot fails the first grading criterion while an extra 0.4 s costs little. Until the receptionist's greeting is over, the wait is longer (min 1.6 s / max 4.0 s): in batch 2 the bot spoke into the short pause inside the greeting on every call. Interruptions stay on in adaptive mode (the barge-in model ignores "mm-hm" and "okay"), with min 0.6 s / 2 words, and false-interruption resume on. Preemptive generation is on (LLM only, not TTS) to save latency without speaking prematurely. *Rejected:* VAD-only endpointing, which jumps in at every pause; disabling interruptions, which would make the bot talk over a receptionist who corrects itself. Tuning after listening is logged in ITERATIONS.md.

**Deliberate barge-in is opt-in.** Only scenarios with `barge_in: true` interrupt on purpose: once, 2.5 s into a receptionist utterance, with that reply marked uninterruptible. Everywhere else, the patient talking over the receptionist is flagged as *our* bug in the batch review table.

**Telephony: LiveKit SIP → SignalWire SIP Address → SWML script.** The CLI dispatches the agent into a fresh room with the scenario as job metadata. The agent then calls `create_sip_participant(wait_until_answered=True)` and starts the session only after answer. SIP failures (busy, decline, no answer, trunk/auth errors) map to clean end reasons in `meta.json`. Hangup is `wait_for_playout` + 0.8 s flush + delete room, so the goodbye isn't clipped. The trunk dials a password-protected SIP Address attached to a small SWML script (`scripts/signalwire_outbound.swml.yaml`) that dials with `answer_on_bridge`, so LiveKit sees "answered" exactly when the receptionist answers. The script hardcodes the destination, a second allowlist at the carrier, and sets the one caller ID. *Why SignalWire over Twilio:* every carrier's free trial (Twilio, Telnyx, SignalWire, Plivo, Vonage) only calls verified numbers, and the target can't be verified, so some payment is unavoidable. SignalWire lifts trial mode at a $5 deposit versus Twilio's $20 minimum, costs about $0.011/min, has an official LiveKit outbound guide, and still records stereo at the carrier. *Rejected:* Twilio (a $20 minimum for about $3 of usage); Plivo and didlogic (a $25 minimum); Telnyx (needs a paid account and the minimum was unclear); LiveKit-provisioned numbers (inbound only); Google Voice (no API, and its terms forbid automated calls).

**Recording: carrier recording (primary) + SDK session OGG (fallback).** SWML `record_call` (stereo, mp3) runs in the `confirm` step, so it starts when the receptionist answers. After the call, `recording.py` lists the project's recordings via SignalWire's Recordings API, picks the one that started at our answer time (calls never overlap, so a ±60 s window is unambiguous), waits for `finished`, and downloads `<url>.mp3`. *Rejected:* LiveKit Egress to an S3 bucket, which works but adds a bucket, credentials and an account, when the agent process already holds both audio streams.

**Speaker attribution by text, not channel order.** The patient's channel is the one whose words match what our LLM actually said. This avoids guessing how the carrier orders the channels.

**Analysis.** gpt-5.1 with a strict JSON schema, run offline where latency doesn't matter. Deterministic quote verification (fuzzy match ≥ 0.85, ±10 s), with duplicate flags merged. The same receptionist bug shows up in many calls, so a second LLM pass groups candidates into issues, and code checks that every candidate lands in exactly one issue. Behaviors the receptionist repeats word for word (accepting a date of birth that doesn't match, "record not found" for a caller it recognises by phone number in other calls, transfers that end at a test line) are counted by regex instead, and the grouping can't split them. *Rejected:* trusting the LLM judge's quotes, since judges invent plausible quotes; letting the LLM alone decide recurrence counts, which varied between runs.

## Latency budget

From the receptionist's end of speech to our first audio on the line:

Measured over the 26 connected calls (03–23 and 29–33):

| stage | expected | measured p50 / p90 | samples |
|---|---|---|---|
| endpointing wait (turn detector + min delay) | 0.7–1.0 s | 0.69 / 1.59 s | 217 turns |
| LLM time to first token (gpt-4.1-mini) | 0.3–0.6 s | 0.49 / 0.74 s | 508 requests |
| TTS time to first byte (Cartesia) | 0.1–0.2 s | 0.14 / 0.16 s | 214 replies |
| LiveKit ↔ SignalWire ↔ PSTN transport | 0.15–0.3 s | about 0.36 s (p50 residual) | derived |
| **patient response latency, from audio** | **1.3–2.0 s** | **1.68 / 2.81 s** | 166 replies |
| receptionist response latency, from audio (for comparison) | — | 2.70 / 4.81 s | 144 replies |

The audio-based numbers come from `transcript.json` (gap between one speaker's last word and the other's first word on the carrier recording). The stage numbers come from the LiveKit metrics in `events.jsonl`. Transport is not measured directly: it is the patient p50 minus the three stage p50s. The endpointing tail is two clusters: 18 waits of about 1.6 s, the longer opening endpointing (min 1.6 s, I-15 in ITERATIONS.md) used until the receptionist's greeting is over, and 6 waits of 3.0 s, where the turn detector judged the receptionist unfinished and the maximum wait ran out. Even so, the bot answered faster than the receptionist at both p50 and p90.

## Cost

About $0.14 per 2–3 minute call (estimates in `patient_bot/cost.py`, running log in `calls/cost_log.csv`). Actual estimated total for the 26 connected calls (54.1 minutes): **$2.75** (carrier $0.87, Deepgram $0.88, LLM $0.31, TTS $0.69), plus the $0.50/month number, against the $20 budget. The 7 failed dial attempts cost nothing.

## With more time

- Run each high-severity scenario 3+ times to report reproducibility rates, not single observations.
- A second voice (male, older) and light background noise, for persona variety and to test the receptionist's robustness.
- Per-scenario success checks in code (e.g. "a Tuesday-after-4pm slot was confirmed") alongside the LLM review.
- Pick endpointing per scenario from measured receptionist pause statistics (dynamic endpointing).
- Run the agent on LiveKit Cloud instead of locally, for co-located inference and lower latency.
