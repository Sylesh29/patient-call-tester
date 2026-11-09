import json

from patient_bot import scenarios
from patient_bot.transcript import CallLog


def test_every_scenario_file_validates():
    ids = scenarios.all_ids()
    assert ids
    for scenario_id in ids:
        scenarios.load(scenario_id)


def test_call_log_writes_transcript_and_meta(tmp_path):
    log = CallLog(tmp_path / "01_x", {"scenario_id": "x"})
    log.answered({"sip.callStatus": "active", "sip.callIDFull": "abc123@carrier"})
    t0 = log.t0
    log.item("user", "Thanks for calling, how can I help?", t0 + 1.2, False)
    log.item("assistant", "Hi, what are your hours?", t0 + 65.0, False)
    log.item("system", "ignored", t0 + 66.0, False)
    log.end_reason("patient_ended: done")
    log.end_reason("session_closed: x")  # later, generic reasons don't overwrite
    log.finish()
    log.finish()  # idempotent

    meta = json.loads((tmp_path / "01_x" / "meta.json").read_text())
    assert meta["end_reason"] == "patient_ended: done"
    assert meta["sip_call_id_full"] == "abc123@carrier"
    assert (tmp_path / "01_x" / "transcript_live.txt").read_text().splitlines() == [
        "[00:01] RECEPTIONIST: Thanks for calling, how can I help?",
        "[01:05] PATIENT: Hi, what are your hours?",
    ]
