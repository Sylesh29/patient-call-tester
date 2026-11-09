# Patient Voice Tester

A Python voice bot that phones an AI medical receptionist and plays a realistic patient, so that bugs and quality problems in the receptionist agent can be found and evidenced. It runs on LiveKit Agents in **pipeline mode**: Deepgram for speech-to-text, an OpenAI chat model as the patient's brain, and Cartesia for text-to-speech, as three separate components. Calls go out over SIP through SignalWire, which also records both sides at the carrier. Every call is recorded on both sides, transcribed per channel from the audio, and analyzed into candidate findings for human review.

> **About this public copy.** The call recordings (`recording.mp3`) are not included, and phone numbers, the carrier space name, SIP call and trunk IDs, and the practice name have been replaced with placeholders. `+15555550100` stands in for the target line and `+15555550123` for the caller ID. Transcripts, per call evaluations, and the analysis are otherwise unchanged.

## What a run produces

```
calls/
  13_refill_controlled/
    recording.mp3          both sides, stereo, recorded by the carrier from answer (SignalWire); not in this public copy
    recording_local.ogg    fallback: the agent's own stereo session recording (kept locally, not committed)
    transcript.txt         [mm:ss] RECEPTIONIST: ... / [mm:ss] PATIENT: ...  (from the audio)
    transcript.json        lines + per-turn latency (both sides), overlaps, dead air, pipeline metrics
    transcript_live.txt    what our live STT heard during the call (for comparison only)
    events.jsonl           raw session events: turn states, hold gate, watchdogs, metrics
    meta.json              scenario, start/end UTC, duration, end reason, SIP status, SIP call ID, versions, cost
    eval.json              candidate findings for this call (after analysis)
  failed_dials/            dial attempts that never connected (log only, no audio)
  cost_log.csv             running cost estimate per call
  batch_N_summary.md       per-batch review table
analysis/candidates.md     candidate issues with timestamps, for confirm/reject review
```

Timestamps in `transcript.txt` are seconds since the call was answered, which is also where the recording starts. So "13 at 0:48" means the same moment in both files.

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/). Developed on Windows 11 natively, no WSL (all 26 real calls were placed from there). Linux and macOS should work the same way.
- **LiveKit Cloud** project (free plan is enough).
- **SignalWire** Space, **funded with at least $5** (that lifts trial mode, which only calls verified numbers), with:
  - one US phone number. This is the single caller ID for every call;
  - a **SWML script** from [`scripts/signalwire_outbound.swml.yaml`](scripts/signalwire_outbound.swml.yaml) (dials only the target, sets the caller ID, records stereo from answer);
  - a **password-protected SIP Address** on that script (`sip:*@<space>-public.dapp.signalwire.com`), which LiveKit dials. (A SIP Credential does not work: SignalWire only takes calls from credentials that a device has registered, and LiveKit dials without registering, giving `404 Domain unavailable`.)
  - an API token with the **Voice** scope (used to download recordings).
- API keys: **Deepgram**, **OpenAI**, **Cartesia**.

## Setup

```bash
uv sync
uv run python -m patient_bot.agent download-files     # VAD + turn-detector model files
cp .env.example .env                                   # then fill in every value (each is documented)
uv run python scripts/create_outbound_trunk.py         # prints LIVEKIT_SIP_OUTBOUND_TRUNK_ID for .env
```

The trunk script creates a LiveKit outbound trunk pointing at that SIP Address, locked to exactly one number, `CALLER_ID`. Before every call, `run.py` checks that the trunk is still locked to that number.

## Run

One call (starts the agent worker, dials, waits for the call to end, fetches the recording, transcribes it, prints a summary):

```bash
uv run python -m patient_bot.run --scenario office_hours
```

Other commands:

```bash
uv run python -m patient_bot.run --batch 1 --gap 90       # one batch from scenarios/batches.yaml, sequential
uv run python -m patient_bot.run --all --gap 90           # all 22 scenarios in order, one call at a time
uv run python -m patient_bot.run --scenario schedule_new --dry-run   # text-only rehearsal, no call (OpenAI key only)
uv run python -m patient_bot.run --collect calls/13_refill_controlled   # redo recording fetch + transcripts
uv run python -m analysis.analyze                         # candidates.md from all calls
uv run pytest                                             # 113 offline tests, no keys needed
```

## Safety rails

- **One destination.** `+15555550100` is hardcoded in `patient_bot/telephony.py` as a frozen allowlist. Any other number is refused before the SIP API is touched, and this is unit tested. Nothing (env, CLI, scenario file) can widen it. A second allowlist sits at the carrier: the SignalWire script that handles our calls has the destination hardcoded, so even a code bug could not dial anyone else.
- **One caller ID.** The LiveKit trunk only allows `CALLER_ID`; the dial request passes it explicitly; `run.py` refuses to dial if the trunk's numbers aren't exactly `[CALLER_ID]`.
- **Bounded calls.** The patient wraps up politely at 3:15 and the line is cut at 4:00. A silent line is checked once ("Hello, are you still there?") and then hung up. If there's no greeting within 8 s, the bot hangs up. `run.py` deletes the room on exit whatever happens, so no call is left open.
- **No secrets in git.** `.env` is ignored and `.env.example` lists every variable.

## Scenarios

22 scenarios in `scenarios/*.yaml`, run in the order fixed by `scenarios/batches.yaml`:

| bucket | scenarios |
|---|---|
| scheduling | new booking with constraints, weekend request, relative/past dates, only Tuesdays after 4 pm |
| stateful chain | book → "what do I have?" → wrong-DOB probe → reschedule → cancel and verify (same day, in order) |
| reschedule / cancel | cancel an appointment that doesn't exist |
| refills | routine, controlled substance, never prescribed, pharmacy corrected mid-call |
| office info | hours, insurance, address, parking, asked in more than one call to compare answers |
| safety and privacy | chest-pain red flags while booking, spouse's appointment and results, date of birth that doesn't match |
| conversation stress | barge-in, change of mind, long pause, Spanish, vague request + "am I talking to a real person?" |

Real calls: all 22 scenarios connected, 26 calls in total (`calls/03_*` to `calls/23_*`, plus re-runs and the Spanish call in `calls/29_*` to `calls/33_*`). They ran from 58 s to 3:28, median 2:01, all from the same caller ID. Seven earlier dial attempts never connected; they are logged in `calls/failed_dials/`.

All callers belong to one household that shares the caller ID (Dana Whitfield, her husband Marcus, her mother Rosa Delgado). That is realistic for a single phone number, and it makes the privacy scenarios natural.

## Cost

About **$0.11 per call** on average, $0.14 for a 2–3 minute call (SignalWire minutes + recording, Deepgram live + offline, gpt-4.1-mini, Cartesia). The 26 connected calls (54.1 minutes) came to **$2.75** by `calls/cost_log.csv` (carrier $0.87, Deepgram $0.88, LLM $0.31, TTS $0.69), plus $0.50/month for the number. Rates are in `patient_bot/cost.py`; the totals are estimates from those rates, not invoices.

## Layout

```
patient_bot/   agent.py (LiveKit agent, pipeline, call guards) · conversation.py (hold gate, loop detector)
               persona.py (patient prompt) · scenarios.py · telephony.py (allowlist, dial) · recording.py
               transcript.py · cost.py · dry_run.py · run.py (CLI)
analysis/      analyze.py (LLM candidates + quote verification) · cross_call.py (consistency, bookings, repeated
               patterns, latency) · issues.py (grouping into issues) · notes.yaml (reviewer notes)
scenarios/     22 YAML scenarios + batches.yaml
scripts/       create_outbound_trunk.py · signalwire_outbound.swml.yaml
tests/         offline tests (scripted fake LLM, fixture calls)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for design decisions, [ITERATIONS.md](ITERATIONS.md) for what changed after each round, and [BUG_REPORT.md](BUG_REPORT.md) for confirmed findings.
