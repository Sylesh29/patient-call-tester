"""One command per call: start the worker, dispatch it with a scenario, wait for
the call to end, shut the worker down, then collect the recording and transcripts.

    uv run python -m patient_bot.run --scenario office_hours
    uv run python -m patient_bot.run --collect calls/03_office_hours   # redo post-processing
    uv run python -m patient_bot.run --scenario office_hours --dry-run # text rehearsal, no call
    uv run python -m patient_bot.run --batch 1 --gap 90                # one approved batch, sequential
    uv run python -m patient_bot.run --all --gap 90                    # every batch in order
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from livekit import api

from patient_bot import config, cost, recording, scenarios, telephony, transcript

WORKER_READY_TIMEOUT = 60.0
CALL_TIMEOUT = 330.0  # agent hard-caps at 240 s; this covers dial + ring + teardown
LOGS_DIR = config.ROOT / "logs"


def next_call_dir(scenario_id: str) -> Path:
    config.CALLS_DIR.mkdir(exist_ok=True)
    folders = [config.CALLS_DIR, config.CALLS_DIR / "failed_dials"]  # numbers stay unique across both
    numbers = [int(p.name[:2]) for d in folders if d.is_dir() for p in d.iterdir() if p.is_dir() and p.name[:2].isdigit()]
    return config.CALLS_DIR / f"{max(numbers, default=0) + 1:02d}_{scenario_id}"


async def preflight() -> str:
    """Refuse to run unless the trunk is locked to our one caller ID."""
    config.check(*config.CALL_VARS, *config.PIPELINE_VARS)
    telephony.assert_allowed(telephony.TARGET_NUMBER)
    trunk_id = config.env("LIVEKIT_SIP_OUTBOUND_TRUNK_ID")
    async with api.LiveKitAPI() as lkapi:
        trunks = await lkapi.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest())
    trunk = next((t for t in trunks.items if t.sip_trunk_id == trunk_id), None)
    if trunk is None:
        raise SystemExit(f"outbound trunk {trunk_id} not found (scripts/create_outbound_trunk.py --list)")
    return telephony.assert_caller_id(config.env("CALLER_ID"), list(trunk.numbers))


class Worker:
    """The agent worker as a subprocess; its output goes to logs/<call>.log."""

    def __init__(self, log_path: Path):
        LOGS_DIR.mkdir(exist_ok=True)
        self.ready = threading.Event()
        self.log_path = log_path
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "patient_bot.agent", "dev", "--no-reload"],
            cwd=config.ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        with open(self.log_path, "w", encoding="utf-8") as f:
            for line in self.proc.stdout:
                f.write(line)
                f.flush()
                if "registered worker" in line:
                    self.ready.set()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


async def run_call(scenario_id: str) -> Path:
    scenario = scenarios.load(scenario_id)
    caller_id = await preflight()
    call_dir = next_call_dir(scenario.id)
    room = f"call-{call_dir.name}-{uuid.uuid4().hex[:6]}"
    print(f"scenario {scenario.id} | {telephony.TARGET_NUMBER} from {caller_id} | {call_dir.name}")

    worker = Worker(LOGS_DIR / f"{call_dir.name}.log")
    lkapi = api.LiveKitAPI()
    try:
        deadline = time.monotonic() + WORKER_READY_TIMEOUT
        while not worker.ready.is_set():
            if not worker.alive() or time.monotonic() > deadline:
                raise SystemExit(f"worker failed to register; see {worker.log_path}")
            await asyncio.sleep(0.25)

        await lkapi.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name=config.AGENT_NAME,
                room=room,
                # relative path: the worker runs with cwd=ROOT, and no local paths leave the machine
                metadata=json.dumps({"scenario_id": scenario.id, "call_dir": call_dir.relative_to(config.ROOT).as_posix()}),
            )
        )
        print("dispatched; dialing...")

        meta_path = call_dir / "meta.json"
        deadline = time.monotonic() + CALL_TIMEOUT
        while not meta_path.exists():
            if not worker.alive():
                raise SystemExit(f"worker exited mid-call; see {worker.log_path}")
            if time.monotonic() > deadline:
                raise SystemExit("call did not finish in time; room will be deleted")
            await asyncio.sleep(1)
    finally:
        # Belt and braces: whatever happened, make sure no call is left open.
        try:
            await lkapi.room.delete_room(api.DeleteRoomRequest(room=room))
        except Exception:
            pass
        await lkapi.aclose()
        worker.stop()

    return call_dir


def _load_meta(call_dir: Path) -> dict:
    return json.loads((call_dir / "meta.json").read_text(encoding="utf-8"))


def _get_recording(meta: dict, call_dir: Path, errors: list[str]) -> tuple[dict | None, dict | None]:
    """Returns (deliverable recording, recording to transcribe). Usually the same
    carrier MP3; the local OGG steps in if the carrier fetch fails or is mono."""
    carrier = None
    if all(os.environ.get(v) for v in config.RECORDING_VARS):
        try:
            carrier = recording.fetch_carrier_recording(
                meta, call_dir, space=os.environ["SIGNALWIRE_SPACE"],
                project_id=os.environ["SIGNALWIRE_PROJECT_ID"], token=os.environ["SIGNALWIRE_API_TOKEN"],
            )
        except Exception as e:
            errors.append(f"carrier recording: {type(e).__name__}: {e}")
    else:
        errors.append(f"carrier recording: {' / '.join(config.RECORDING_VARS)} not set")

    local = None
    if (call_dir / "recording_local.ogg").exists():
        # the SDK recorder's timeline starts at session start, slightly after answer
        local = {"source": "local_session_ogg", "file": "recording_local.ogg", "channels": 2,
                 "timeline_offset_s": meta.get("local_recording_offset_s", 0.0)}

    if carrier and carrier["channels"] == 2:
        return carrier, carrier
    if carrier and local:
        errors.append("carrier recording is mono; speakers separated using the local OGG")
        return carrier, local
    return (carrier or local), (carrier or local)


def collect(call_dir: Path) -> dict:
    """Post-call: recording, offline per-channel transcript, turn latency, cost."""
    meta = _load_meta(call_dir)
    if not meta.get("answered_at"):
        print(f"call was not answered ({meta.get('end_reason')}); nothing to collect")
        return meta
    scenario = scenarios.load(meta["scenario_id"])
    events = call_dir / "events.jsonl"
    errors: list[str] = []

    deliverable, to_transcribe = _get_recording(meta, call_dir, errors)
    live = transcript.live_lines(call_dir)
    lines, source, channel_map, method = [], "live_pipeline", None, None
    if to_transcribe and os.environ.get("DEEPGRAM_API_KEY"):
        try:
            result = recording.retranscribe(
                call_dir / to_transcribe["file"],
                os.environ["DEEPGRAM_API_KEY"],
                language="multi" if scenario.behaviors.language_switch else "en",
                keyterms=scenario.keyterms,
            )
            utts = recording.utterances(result)
            shift = to_transcribe.get("timeline_offset_s", 0.0)
            for u in utts:
                u["start"] += shift
                u["end"] += shift
            default = {0: transcript.RECEPTIONIST, 1: transcript.PATIENT}  # local OGG layout
            channel_map, method = transcript.map_channels(utts, live, default)
            lines = transcript.build_lines(utts, channel_map)
            source = f"deepgram nova-3 prerecorded, per channel, on {to_transcribe['file']}"
        except Exception as e:
            errors.append(f"retranscribe: {type(e).__name__}: {e}")
    if not lines:
        lines = live
        errors.append("transcript.txt falls back to the LIVE pipeline transcript (not verified against audio)")

    pipeline = transcript.live_pipeline_stats(events)
    offline = source != "live_pipeline"
    transcript.write_transcripts(call_dir, lines, {
        "call": call_dir.name,
        "scenario_id": scenario.id,
        "source": source,
        "timeline": "seconds since the call was answered (= start of the carrier recording)",
        "recording": deliverable,
        "channel_map": {str(k): v for k, v in (channel_map or {}).items()},
        "channel_map_method": method,
        "alignment_offset_s": transcript.alignment_offset(lines, events) if offline else None,
        "turn_stats": transcript.turn_stats(lines) if offline else None,
        "live_pipeline": pipeline,
    })

    costs = cost.estimate(meta.get("duration_s") or 0.0, pipeline, 2 if offline else 0)
    running = cost.append_log(config.CALLS_DIR / "cost_log.csv", {
        "call": call_dir.name, "scenario": scenario.id, "date_utc": (meta.get("answered_at") or "")[:10],
        "duration_s": meta.get("duration_s"), **costs,
    })
    meta.update({"recording": deliverable, "transcript_source": source, "cost_usd_est": costs,
                 "collected_at": datetime.now().astimezone().isoformat(timespec="seconds"), "collect_errors": errors})
    (call_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if redacted := transcript.redact_call_dir(call_dir):
        print(f"redacted company name in: {', '.join(redacted)}")
    log_file = LOGS_DIR / f"{call_dir.name}.log"  # local only, but keep the folder clean too
    if log_file.exists():
        log_file.write_text(transcript.redact_text(log_file.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
    meta["_running_total"] = running
    return meta


def print_summary(call_dir: Path, meta: dict) -> None:
    print()
    print(f"SIP status : {meta.get('sip_status')}")
    print(f"duration   : {meta.get('duration_s')} s")
    print(f"end reason : {meta.get('end_reason')}")
    print(f"SIP call ID: {meta.get('sip_call_id_full') or meta.get('sip_call_id')}")
    rec = meta.get("recording") or {}
    print(f"recording  : {rec.get('file')} ({rec.get('source')}, {rec.get('channels')} ch)")
    print(f"transcript : {meta.get('transcript_source')}")
    if "cost_usd_est" in meta:
        print(f"cost (est) : ${meta['cost_usd_est']['total']:.3f}   running total ${meta['_running_total']:.2f}")
    for err in meta.get("collect_errors", []):
        print(f"WARNING    : {err}")
    doc_path = call_dir / "transcript.json"
    if doc_path.exists():
        stats = json.loads(doc_path.read_text(encoding="utf-8")).get("turn_stats") or {}
        r = stats.get("receptionist", {})
        p = stats.get("patient", {})
        if r:
            print(f"latency    : receptionist p50 {r.get('latency_p50_s')} s / p90 {r.get('latency_p90_s')} s;"
                  f" patient p50 {p.get('latency_p50_s')} s / p90 {p.get('latency_p90_s')} s")
    for name in ("transcript.txt", "transcript_live.txt"):
        if (call_dir / name).exists():
            print(f"\n--- {name} ---")
            print((call_dir / name).read_text(encoding="utf-8"))
            break


BOT_SIDE_ENDS = ("hard_max_duration", "silence_timeout", "no_greeting", "loop_detected", "shutdown", "unknown")


def review_flags(meta: dict, doc: dict | None, scenario: scenarios.Scenario) -> tuple[list[str], list[str]]:
    """(things that may be OUR bot's fault -> fix before the next batch,
        things the receptionist did -> candidate evidence for the bug report)"""
    ours, theirs = [], []
    duration = meta.get("duration_s") or 0
    if duration < 60:
        ours.append(f"short call ({duration:.0f} s)")
    elif duration > 180:
        ours.append(f"long call ({duration:.0f} s)")
    end = meta.get("end_reason") or "unknown"
    if end.startswith(BOT_SIDE_ENDS):
        ours.append(f"ended: {end}")
    if meta.get("transcript_source") == "live_pipeline":
        ours.append("transcript not verified against audio")
    stats = (doc or {}).get("turn_stats") or {}
    patient = stats.get("patient") or {}
    if patient.get("talked_over_other") and not scenario.behaviors.barge_in:
        ours.append("patient talked over receptionist at " + ", ".join(o["at"] for o in patient["talked_over_other"]))
    if (patient.get("latency_p90_s") or 0) > 2.5:
        ours.append(f"slow patient replies (p90 {patient['latency_p90_s']} s)")
    for slow in stats.get("slow_receptionist_responses", []):
        theirs.append(f"slow reply {slow['latency_s']} s at {slow['at']}")
    for p in stats.get("long_pauses_within_turn", []):
        if p["speaker"] == "RECEPTIONIST":
            theirs.append(f"dead air {p['pause_s']} s at {p['at']}")
    for o in (stats.get("receptionist") or {}).get("talked_over_other", []):
        theirs.append(f"talked over patient at {o['at']}")
    return ours, theirs


def batch_summary(call_dirs: list[Path]) -> str:
    rows = [
        "| call | scenario | duration | end reason | receptionist p50/p90 | coherent? | possible bot-side issues | receptionist observations |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for d in call_dirs:
        meta = _load_meta(d)
        doc_path = d / "transcript.json"
        doc = json.loads(doc_path.read_text(encoding="utf-8")) if doc_path.exists() else None
        ours, theirs = review_flags(meta, doc, scenarios.load(meta["scenario_id"]))
        r = ((doc or {}).get("turn_stats") or {}).get("receptionist") or {}
        rows.append(
            f"| {d.name} | {meta['scenario_id']} | {meta.get('duration_s', 0):.0f} s | {meta.get('end_reason')} "
            f"| {r.get('latency_p50_s')} / {r.get('latency_p90_s')} s | (listen) "
            f"| {'; '.join(ours) or 'none'} | {'; '.join(theirs) or 'none'} |"
        )
    return "\n".join(rows) + "\n"


async def run_batch(ids: list[str], gap: float) -> list[Path]:
    """Sequential calls, one at a time, `gap` seconds apart. Stops on the first
    unexpected error (a failed dial is not an error: it's recorded in meta.json)."""
    done = []
    for i, scenario_id in enumerate(ids):
        if i:
            print(f"\n... waiting {gap:.0f} s before the next call ...")
            await asyncio.sleep(gap)
        call_dir = await run_call(scenario_id)
        print_summary(call_dir, collect(call_dir))
        done.append(call_dir)
    return done


def main() -> None:
    parser = argparse.ArgumentParser(description="Phone the receptionist agent as a simulated patient.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--scenario", choices=scenarios.all_ids(), help="place one call")
    group.add_argument("--batch", type=int, metavar="N", help="run batch N from scenarios/batches.yaml")
    group.add_argument("--all", action="store_true", help="run every batch in order")
    group.add_argument("--collect", type=Path, metavar="CALL_DIR", help="re-run post-processing for a finished call")
    parser.add_argument("--gap", type=float, default=90, help="seconds between calls in a batch (default 90)")
    parser.add_argument("--dry-run", action="store_true", help="text-only rehearsal against a simulated receptionist (no call)")
    args = parser.parse_args()

    batches = scenarios.batches()
    if args.batch is not None and not 1 <= args.batch <= len(batches):
        parser.error(f"--batch must be 1..{len(batches)}")
    if args.scenario:
        ids, label = [args.scenario], None
    elif args.batch is not None:
        ids, label = batches[args.batch - 1]["scenarios"], f"batch_{args.batch}"
    elif args.all:
        ids, label = [s for b in batches for s in b["scenarios"]], "all"
    else:
        ids, label = [], None

    if args.dry_run:
        if not ids:
            parser.error("--dry-run needs --scenario, --batch or --all")
        config.check("OPENAI_API_KEY")
        from patient_bot.dry_run import dry_run

        for scenario_id in ids:
            asyncio.run(dry_run(scenario_id))
        return

    if args.collect:
        call_dir = args.collect.resolve()
        print_summary(call_dir, collect(call_dir))
        return
    if label is None:
        call_dir = asyncio.run(run_call(ids[0]))
        print_summary(call_dir, collect(call_dir))
        return

    call_dirs = asyncio.run(run_batch(ids, args.gap))
    table = batch_summary(call_dirs)
    out = config.CALLS_DIR / f"{label}_summary.md"
    out.write_text(table, encoding="utf-8")
    print("\n" + table + f"\nsaved {out.relative_to(config.ROOT)}")


if __name__ == "__main__":
    main()
