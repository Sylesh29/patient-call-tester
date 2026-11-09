import json

from patient_bot import config, run, scenarios


def test_batches_cover_every_scenario_once_in_valid_sizes():
    batches = scenarios.batches()
    ids = [s for b in batches for s in b["scenarios"]]
    assert sorted(ids) == scenarios.all_ids()  # every scenario exactly once
    assert len(ids) == len(set(ids))
    assert all(1 <= len(b["scenarios"]) <= 5 for b in batches)  # never more than 5 per approval
    assert "batches" not in scenarios.all_ids()


def test_stateful_chain_runs_in_order():
    ids = [s for b in scenarios.batches() for s in b["scenarios"]]
    order = [ids.index(s) for s in ("schedule_new", "chain_check_appointments", "identity_mismatch", "chain_reschedule", "chain_cancel_verify")]
    assert order == sorted(order)


def _doc(patient_overlaps=(), slow=(), patient_p90=1.2):
    return {"turn_stats": {
        "patient": {"latency_p90_s": patient_p90, "talked_over_other": [{"at": a, "overlap_s": 0.8} for a in patient_overlaps]},
        "receptionist": {"latency_p50_s": 1.1, "latency_p90_s": 4.0, "talked_over_other": []},
        "slow_receptionist_responses": [{"at": a, "latency_s": 4.5, "text": "x"} for a in slow],
        "long_pauses_within_turn": [{"at": "00:40", "speaker": "RECEPTIONIST", "pause_s": 6.0}],
    }}


def test_review_flags_split_ours_from_theirs():
    s = scenarios.load("schedule_new")
    meta = {"duration_s": 120, "end_reason": "patient_ended: booked", "transcript_source": "deepgram ..."}
    ours, theirs = run.review_flags(meta, _doc(patient_overlaps=["01:02"], slow=["00:31"]), s)
    assert ours == ["patient talked over receptionist at 01:02"]
    assert theirs == ["slow reply 4.5 s at 00:31", "dead air 6.0 s at 00:40"]


def test_barge_in_scenario_overlap_is_not_flagged_and_bad_ends_are():
    s = scenarios.load("stress_barge_in")
    meta = {"duration_s": 45, "end_reason": "silence_timeout", "transcript_source": "live_pipeline"}
    ours, _ = run.review_flags(meta, _doc(patient_overlaps=["00:20"], patient_p90=3.1), s)
    assert ours == ["short call (45 s)", "ended: silence_timeout", "transcript not verified against audio",
                    "slow patient replies (p90 3.1 s)"]


def test_batch_summary_table(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CALLS_DIR", tmp_path)
    d = tmp_path / "02_schedule_new"
    d.mkdir()
    (d / "meta.json").write_text(json.dumps({"scenario_id": "schedule_new", "duration_s": 131.4, "end_reason": "patient_ended: booked"}))
    (d / "transcript.json").write_text(json.dumps(_doc()))
    table = run.batch_summary([d])
    assert "| 02_schedule_new | schedule_new | 131 s | patient_ended: booked | 1.1 / 4.0 s | (listen) | none |" in table
