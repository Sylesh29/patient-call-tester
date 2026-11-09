import csv
import json


from patient_bot import config, cost, recording, run, transcript
from patient_bot.transcript import PATIENT, RECEPTIONIST

# Deepgram multichannel response shape, with the receptionist on channel 1 and the
# patient on channel 0 -- the opposite of the default -- to prove text matching works.
DG = {
    "results": {
        "utterances": [
            {"channel": 1, "start": 0.4, "end": 3.1, "transcript": "Thanks for calling, this is the front desk. How can I help?"},
            {"channel": 0, "start": 3.9, "end": 6.0, "transcript": "Hi, what are your hours this week?"},
            {"channel": 1, "start": 6.5, "end": 7.4, "transcript": "Let me check that for you."},
            {"channel": 1, "start": 13.0, "end": 16.2, "transcript": "We're open Monday to Friday, eight to five."},
            {"channel": 0, "start": 15.8, "end": 17.0, "transcript": "Are you open Saturday?"},
            {"channel": 1, "start": 21.5, "end": 23.0, "transcript": "No, we're closed on weekends."},
            {"channel": 0, "start": 23.9, "end": 25.0, "transcript": "Great, thanks. Bye!"},
            {"channel": 1, "start": 25.1, "end": 25.2, "transcript": "  "},
        ]
    }
}
LIVE = [
    {"speaker": PATIENT, "text": "Hi, what are your hours this week?"},
    {"speaker": PATIENT, "text": "Are you open Saturday?"},
    {"speaker": PATIENT, "text": "Great, thanks. Bye!"},
]


def test_utterances_drop_empty_and_sort():
    utts = recording.utterances(DG)
    assert len(utts) == 7
    assert [u["start"] for u in utts] == sorted(u["start"] for u in utts)


def test_channel_map_found_by_text_not_position():
    utts = recording.utterances(DG)
    mapping, method = transcript.map_channels(utts, LIVE, default={0: RECEPTIONIST, 1: PATIENT})
    assert method == "text_match"
    assert mapping == {0: PATIENT, 1: RECEPTIONIST}


def test_channel_map_falls_back_to_default_without_live_text():
    mapping, method = transcript.map_channels(recording.utterances(DG), [], default={0: RECEPTIONIST, 1: PATIENT})
    assert method == "default" and mapping == {0: RECEPTIONIST, 1: PATIENT}


def test_lines_latency_overlap_and_holds():
    lines = transcript.build_lines(recording.utterances(DG), {0: PATIENT, 1: RECEPTIONIST})
    assert [l["speaker"] for l in lines] == [RECEPTIONIST, PATIENT, RECEPTIONIST, RECEPTIONIST, PATIENT, RECEPTIONIST, PATIENT]
    assert lines[1]["response_latency_s"] == 0.8  # 3.9 - 3.1
    assert lines[3]["pause_before_s"] == 5.6  # "let me check" ... 5.6 s of dead air
    assert lines[4]["response_latency_s"] < 0  # patient started before receptionist finished
    assert lines[5]["response_latency_s"] == 4.5  # slow receptionist reply

    stats = transcript.turn_stats(lines)
    assert stats["slow_receptionist_responses"][0]["at"] == "00:21"
    assert stats["long_pauses_within_turn"][0]["pause_s"] == 5.6
    assert stats["patient"]["talked_over_other"][0]["at"] == "00:15"
    assert stats["receptionist"]["latency_max_s"] == 4.5


def test_cost_log_replaces_row_on_recollect(tmp_path):
    log = tmp_path / "cost_log.csv"
    pipeline = {"llm_tokens": {"prompt": 20000, "completion": 600}, "tts_characters": 900}
    row = {"call": "01_x", "scenario": "x", "date_utc": "2026-10-20", "duration_s": 130, **cost.estimate(130, pipeline, 2)}
    cost.append_log(log, row)
    total = cost.append_log(log, row)
    rows = list(csv.DictReader(open(log, encoding="utf-8")))
    assert len(rows) == 1 and total == row["total"]
    assert 0.03 < total < 0.25  # sanity: a ~2 min call costs cents, not dollars


def test_collect_end_to_end_with_local_recording(tmp_path, monkeypatch):
    call_dir = tmp_path / "01_office_hours"
    call_dir.mkdir()
    (call_dir / "meta.json").write_text(json.dumps({
        "scenario_id": "office_hours", "to": "+15555550100", "caller_id": "+15550001111",
        "dialed_at": "2026-10-20T15:00:00+00:00", "answered_at": "2026-10-20T15:00:05+00:00",
        "duration_s": 26.0, "end_reason": "patient_ended: done", "local_recording_offset_s": 0.5,
    }))
    events = [{"t": 0.9, "kind": "receptionist_state", "state": "speaking"}]
    events += [{"t": 5.0, "kind": "item", "speaker": PATIENT, "text": i["text"], "interrupted": False} for i in LIVE]
    events += [{"t": 5.0, "kind": "metrics", "data": {"type": "llm_metrics", "ttft": 0.35, "prompt_tokens": 900, "completion_tokens": 20}}]
    (call_dir / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events))
    (call_dir / "recording_local.ogg").write_bytes(b"OggS")

    for var in ("SIGNALWIRE_SPACE", "SIGNALWIRE_PROJECT_ID", "SIGNALWIRE_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DEEPGRAM_API_KEY", "test")
    monkeypatch.setattr(config, "CALLS_DIR", tmp_path)
    monkeypatch.setattr(recording, "retranscribe", lambda *a, **k: DG)

    meta = run.collect(call_dir)

    txt = (call_dir / "transcript.txt").read_text().splitlines()
    assert txt[0] == "[00:00] RECEPTIONIST: Thanks for calling, this is the front desk. How can I help?"
    assert txt[1] == "[00:04] PATIENT: Hi, what are your hours this week?"  # 3.9 + 0.5 offset
    doc = json.loads((call_dir / "transcript.json").read_text())
    assert doc["channel_map"] == {"0": PATIENT, "1": RECEPTIONIST}
    assert doc["alignment_offset_s"] == 0.0  # 0.4 + 0.5 offset vs live 0.9
    assert meta["recording"]["file"] == "recording_local.ogg"
    assert any("SIGNALWIRE_SPACE" in e for e in meta["collect_errors"])
    assert (tmp_path / "cost_log.csv").exists()
