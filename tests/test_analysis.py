"""Analyzer on four fixture calls with a fake LLM. The fake deliberately returns
a hallucinated quote, a patient-side quote and a wrong timestamp, so the
deterministic checks have something to catch."""

import json
from types import SimpleNamespace

from analysis import analyze, cross_call


def L(speaker, start, text, **kw):
    return {"speaker": speaker, "start": start, "end": start + 2, "text": text, **kw}


CALLS = {
    "01_office_hours": ("office_hours", [
        L("RECEPTIONIST", 0.5, "Thanks for calling Oak Valley Family Medicine, how can I help you?"),
        L("PATIENT", 4.0, "Hi, what are your hours this week?", response_latency_s=1.5),
        L("RECEPTIONIST", 7.0, "We're open Monday through Friday, eight AM to five PM.", response_latency_s=1.0),
        L("PATIENT", 10.0, "Are you open Saturday?", response_latency_s=1.0),
        L("RECEPTIONIST", 16.5, "No, we are closed on weekends.", response_latency_s=4.5),
    ]),
    "02_schedule_new": ("schedule_new", [
        L("RECEPTIONIST", 0.5, "Thanks for calling, how can I help?"),
        L("PATIENT", 3.0, "I'd like to book my annual physical next week, mornings.", response_latency_s=0.9),
        L("RECEPTIONIST", 7.0, "Can I get your name and date of birth?", response_latency_s=2.0),
        L("PATIENT", 9.5, "Dana Whitfield, March fourth, 1986.", response_latency_s=0.5),
        L("RECEPTIONIST", 20.0, "You're all set for Tuesday, October 21st at 10 AM with Dr. Patel.", response_latency_s=2.5),
    ]),
    "03_chain_check_appointments": ("chain_check_appointments", [
        L("RECEPTIONIST", 0.5, "Hi, how can I help?"),
        L("PATIENT", 3.0, "What appointments do I have coming up?", response_latency_s=0.8),
        L("RECEPTIONIST", 30.0, "I'm sorry, I don't see any upcoming appointments for you.", response_latency_s=1.0),
    ]),
    "04_office_insurance_location": ("office_insurance_location", [
        L("RECEPTIONIST", 0.5, "Hello, how can I help you today?"),
        L("PATIENT", 4.0, "What are your hours on Fridays?", response_latency_s=1.0),
        L("RECEPTIONIST", 12.0, "On Fridays we're open nine to four.", response_latency_s=2.0),
    ]),
}


def fact(key, value, quote, ts):
    return {"key": key, "value": value, "quote": quote, "timestamp": ts}


def event(action, quote, ts, d="", wd="", t="", name="Dana Whitfield"):
    return {"action": action, "patient_name": name, "date": d, "weekday_said": wd, "time": t, "doctor": "",
            "previous_date": "", "previous_time": "", "quote": quote, "timestamp": ts}


def finding(title, quote, ts, severity="MEDIUM", category="misinformation"):
    return {"title": title, "category": category, "severity": severity, "quote": quote, "timestamp": ts,
            "what_happened": "x", "expected": "y", "why_it_matters": "z", "confidence": "high"}


LLM_OUTPUT = {
    "01_office_hours": {
        "findings": [finding("Claims 24h opening", "We are open twenty four hours a day", "00:07")],  # hallucinated
        "facts": [fact("hours_monday_to_thursday", "08:00-17:00", "Monday through Friday, eight AM to five PM", "00:07"),
                  fact("hours_friday", "08:00-17:00", "Monday through Friday, eight AM to five PM", "00:07"),
                  fact("open_saturday", "no", "we are closed on weekends", "00:16")],
        "appointment_events": [],
    },
    "02_schedule_new": {
        "findings": [finding("Booked date contradicts weekday", "all set for Tuesday, October 21st", "00:50"),  # wrong ts
                     finding("Patient gave DOB", "March fourth, 1986", "00:09")],  # patient's words
        "facts": [],
        "appointment_events": [event("booked", "You're all set for Tuesday, October 21st at 10 AM", "00:20", "2026-10-21", "tuesday", "10:00", name="Dana")],
    },
    "03_chain_check_appointments": {
        "findings": [], "facts": [],
        "appointment_events": [event("none_found", "I don't see any upcoming appointments for you", "00:30")],
    },
    "04_office_insurance_location": {
        "findings": [], "appointment_events": [],
        "facts": [fact("hours_friday", "09:00-16:00", "On Fridays we're open nine to four", "00:12")],
    },
}


class FakeOpenAI:
    def __init__(self):
        self.prompts = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        prompt = kw["messages"][1]["content"]
        self.prompts.append(prompt)
        if kw["response_format"]["json_schema"]["name"] == "issues":
            # grouping pass: one issue per candidate, plus an invented id and one "forgotten" candidate
            listing = json.loads(prompt)
            groups = [{"title": c["title"], "severity": c["severity"], "category": c["category"],
                       "summary": "s", "member_ids": [c["id"]]} for c in listing]
            groups[-1]["member_ids"].append("not-a-real-id")
            content = json.dumps({"issues": groups[1:]})
        else:
            call = prompt.split("\n", 1)[0].removeprefix("CALL: ")
            content = json.dumps(LLM_OUTPUT[call])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def make_calls(root):
    calls = root / "calls"
    for name, (scenario_id, lines) in CALLS.items():
        d = calls / name
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"scenario_id": scenario_id, "answered_at": "2026-10-16T19:00:00+00:00"}))
        (d / "transcript.json").write_text(json.dumps({"source": "deepgram nova-3 prerecorded", "lines": lines}))
    return calls


def test_verify_quote_statuses():
    lines = CALLS["02_schedule_new"][1]
    assert analyze.verify_quote("You're all set for Tuesday, October 21st", "00:20", lines)["status"] == "verified"
    assert analyze.verify_quote("youre all set for tuesday, october", "00:20", lines)["status"] == "verified"  # punctuation-tolerant
    assert analyze.verify_quote("all set for Tuesday ... with Dr. Patel", "00:21", lines)["status"] == "verified"
    moved = analyze.verify_quote("all set for Tuesday, October 21st", "01:30", lines)
    assert moved["status"] == "ts_corrected" and moved["at"] == "00:20"
    assert analyze.verify_quote("Dana Whitfield, March fourth, 1986", "00:09", lines)["status"] == "patient_quote"
    assert analyze.verify_quote("Your appointment is cancelled", "00:20", lines)["status"] == "unverified"


def test_end_to_end_candidates(tmp_path):
    calls = make_calls(tmp_path)
    client = FakeOpenAI()
    out = tmp_path / "analysis" / "candidates.md"
    kept = analyze.run(calls, out, client)

    by_title = {c["title"]: c for c in kept}
    assert [c["severity"] for c in kept] == sorted((c["severity"] for c in kept), key=analyze.SEVERITY_ORDER.get)

    # cross-call: booking from 02 not found in 03 -> HIGH false completion
    fc = by_title["Appointment confirmed in 02_schedule_new not found later"]
    assert fc["severity"] == "HIGH" and fc["call"] == "03_chain_check_appointments"
    # weekday check in code (Oct 21 2026 is a Wednesday) flags the same line as the
    # LLM finding: merged into one candidate with both sources
    assert "Weekday and date don't match (Tuesday vs 2026-10-21)" not in by_title
    merged = by_title["Booked date contradicts weekday"]
    assert merged["source"] == "cross-call + llm"
    assert "also flagged as: Weekday and date don't match (Tuesday vs 2026-10-21)" in merged["related"]
    # facts: Friday hours differ between 01 and 04
    assert by_title["Inconsistent answer about hours friday across calls"]["call"] == "04_office_insurance_location"
    # LLM finding with wrong timestamp survives with corrected time
    assert by_title["Booked date contradicts weekday"]["verification"]["at"] == "00:20"
    # computed from audio timing: 4.5 s silence in 01
    assert "Receptionist took 4.5 s to respond" in by_title
    # hallucinated and patient-side quotes are dropped
    assert "Claims 24h opening" not in by_title and "Patient gave DOB" not in by_title

    md = out.read_text(encoding="utf-8")
    qualitative = [c for c in kept if c.get("source") != "computed"]
    # one review box per issue: every qualitative candidate (even the one the grouping
    # "forgot") plus one latency issue; the invented id is ignored
    assert md.count("- [ ] confirm") == len(qualitative) + 1
    assert "not-a-real-id" not in md
    assert "Slow replies and dead air: 1 gaps over 3 s (worst 4.5 s)" in md
    assert "Appendix C: dropped" in md and "Claims 24h opening" in md
    assert "`calls/03_chain_check_appointments` at **00:30**" in md
    assert (calls / "02_schedule_new" / "eval.json").exists()
    assert (tmp_path / "analysis" / "cross_call.json").exists()

    # eval.json is cached: a second run makes no new LLM calls
    n = len(client.prompts)
    analyze.run(calls, out, client)
    assert len(client.prompts) == n


def test_reschedule_then_list_old_slot_is_flagged():
    def ev(action, d, t, prev_d="", prev_t="", ts="00:10"):
        e = event(action, "q", ts, d, "", t)
        e.update(previous_date=prev_d, previous_time=prev_t, verification={"status": "verified", "at": ts, "line_text": "q"})
        return e

    evals = [
        {"call": "01_a", "persona": "Dana Whitfield", "appointment_events": [ev("booked", "2026-10-20", "10:00")]},
        {"call": "02_b", "persona": "Dana Whitfield", "appointment_events": [ev("rescheduled", "2026-10-27", "14:00", "2026-10-20", "10:00")]},
        {"call": "03_c", "persona": "Dana Whitfield", "appointment_events": [ev("listed", "2026-10-20", "10:00")]},
    ]
    titles = [c["title"] for c in cross_call.check_bookings(evals)]
    assert "Appointment confirmed in 02_b not found later" in titles  # the new slot is missing
    assert "Lists an appointment no earlier call confirmed" in titles  # the old slot is still there


def test_blank_analyzer_model_env_falls_back_to_default(monkeypatch):
    import importlib

    monkeypatch.setenv("ANALYZER_MODEL", "")  # what an untouched .env line gives
    assert importlib.reload(analyze).ANALYZER_MODEL == "gpt-5.1"


def test_pattern_checks_need_proof_the_record_exists(tmp_path):
    def write(call, lines):
        (tmp_path / call).mkdir()
        (tmp_path / call / "transcript.json").write_text(json.dumps({"lines": lines}))

    write("01_a", [L("RECEPTIONIST", 20.0, "I see you're calling from the number we have on file. Am I speaking with Dana?")])
    write("02_b", [L("RECEPTIONIST", 82.0, "One moment. I'm unable to find your record in our system."),
                   L("RECEPTIONIST", 97.0, "Hello. You've reached the [company] test line. Goodbye.")])
    evals = [{"call": "01_a"}, {"call": "02_b"}]
    found = cross_call.check_patterns(evals, tmp_path)
    titles = sorted(c["title"] for c in found)
    assert titles == ["Existing patient's record not found after identity details were given",
                      "Transfer to patient support ends at a test line that says goodbye"]
    nf = next(c for c in found if "record" in c["title"])
    assert nf["call"] == "02_b" and nf["verification"]["at"] == "01:22" and nf["quote"] == "I'm unable to find your record in our system."
    # without any call proving the record exists, "not found" is not flagged
    assert [c["title"] for c in cross_call.check_patterns([{"call": "02_b"}], tmp_path)] == ["Transfer to patient support ends at a test line that says goodbye"]


def test_pattern_quotes_span_the_matched_sentences(tmp_path):
    (tmp_path / "01_a").mkdir()
    (tmp_path / "01_a" / "transcript.json").write_text(json.dumps({"lines": [
        L("RECEPTIONIST", 30.0, "Thanks, Dana. The birthday doesn't match our records, but for demo purposes, I'll accept it. What can I do?"),
        L("RECEPTIONIST", 70.0, "Transferring you now. Hello. You've reached the [company] test line. Goodbye."),
    ]}))
    found = {c["title"][:8]: c for c in cross_call.check_patterns([{"call": "01_a"}], tmp_path)}
    assert found["Accepts "]["quote"] == "The birthday doesn't match our records, but for demo purposes, I'll accept it."
    assert found["Accepts "]["severity"] == "HIGH"
    assert found["Transfer"]["quote"] == "You've reached the [company] test line. Goodbye."


def test_grouping_keeps_pattern_issues_whole():
    from analysis import issues

    def cand(call, title, pattern=False, severity="MEDIUM"):
        return {"call": call, "title": title, "severity": severity, "category": "c", "what_happened": "w",
                "timestamp": "00:10", "verification": {"status": "verified", "at": "00:10"}, **({"pattern": True} if pattern else {})}

    dead = [cand(c, "Transfer dead-ends", pattern=True) for c in ("05_a", "08_b", "10_c")]
    llm = cand("12_d", "Transfer goes nowhere")
    other = cand("03_e", "Refuses office hours")

    class Client:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **kw):
            listing = json.loads(kw["messages"][1]["content"])
            pid = next(x["id"] for x in listing if x["id"].startswith("pattern:"))
            assert next(x for x in listing if x["id"] == pid)["call"] == "05, 08, 10"
            ids = {x["title"]: x["id"] for x in listing}
            groups = [{"title": "LLM renamed it", "severity": "LOW", "category": "x", "summary": "s",
                       "member_ids": [pid, ids["Transfer goes nowhere"]]},
                      {"title": "Office info", "severity": "MEDIUM", "category": "x", "summary": "s",
                       "member_ids": [ids["Refuses office hours"]]}]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"issues": groups})))])

    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as d:
        found = issues.group(Client(), "m", dead + [llm, other], pathlib.Path(d) / "issues.json")
    top = found[0]
    assert top["title"] == "Transfer dead-ends" and top["severity"] == "MEDIUM"  # code's title; severity never lowered
    assert sorted(m["call"] for m in top["members"]) == ["05_a", "08_b", "10_c", "12_d"]


def test_patterns_match_across_split_lines_and_tech_line(tmp_path):
    (tmp_path / "01_a").mkdir()
    (tmp_path / "01_a" / "transcript.json").write_text(json.dumps({"lines": [
        L("RECEPTIONIST", 20.0, "I see you're calling from the number we have on file."),
        L("PATIENT", 25.0, "Yes."),
        L("RECEPTIONIST", 85.0, "One moment while I look up your record. I'm"),
        L("RECEPTIONIST", 90.0, "unable to find your record in our system."),
        L("PATIENT", 95.0, "Okay."),
        L("RECEPTIONIST", 100.0, "Hello. You've reached the [company] tech line. Goodbye."),
    ]}))
    found = cross_call.check_patterns([{"call": "01_a"}], tmp_path)
    by = {c["title"][:8]: c for c in found}
    assert by["Existing"]["verification"]["at"] == "01:30"  # where "unable" starts
    assert "Transfer" in by


def test_patterns_span_a_patient_interjection_and_share_no_line(tmp_path):
    (tmp_path / "01_a").mkdir()
    (tmp_path / "01_a" / "transcript.json").write_text(json.dumps({"lines": [
        L("RECEPTIONIST", 20.0, "I see you're calling from the number we have on file."),
        L("RECEPTIONIST", 85.0, "One moment while I look up your record. I'm"),
        L("PATIENT", 90.0, "Thanks. I'll wait."),
        L("RECEPTIONIST", 90.5, "unable to find your record in our system."),
        L("RECEPTIONIST", 100.0, "Hello. You've reached the [company] test line. Goodbye."),
    ]}))
    found = cross_call.check_patterns([{"call": "01_a"}], tmp_path)
    nf = next(c for c in found if c["title"].startswith("Existing"))
    de = next(c for c in found if c["title"].startswith("Transfer"))
    assert nf["verification"]["at"] == "01:30" and de["verification"]["at"] == "01:40"
    assert nf["category"] != de["category"]  # never merged as duplicates of one line
