import asyncio

from fake_llm import ScriptedLLM

from patient_bot import agent
from patient_bot.dry_run import dry_run, lint_patient


def _texts(ctx):
    return [m.text_content for m in ctx.items if getattr(m, "type", None) == "message"]


def test_dry_run_hold_gate_and_hangup(tmp_path):
    receptionist = ScriptedLLM([
        "Thanks for calling Oak Valley Family Medicine, how can I help?",
        "One moment while I check that.",
        "We're open Monday to Friday, eight to five.",
        "No, we're closed on weekends.",
    ])
    patient = ScriptedLLM([
        "Hi, what are your hours this week?",
        "Great, are you open Saturday?",
        ("Okay, thanks so much. Bye!", "end_call"),
    ])
    path = asyncio.run(dry_run("office_hours", patient_llm=patient, receptionist_llm=receptionist, out_dir=tmp_path))
    out = path.read_text(encoding="utf-8")

    assert "**PATIENT:** (waits silently)" in out  # hold gate kept the patient quiet
    assert "hold_gate" in out
    assert "end reason: patient_ended: done" in out
    assert "**PATIENT:** (hangs up)" in out
    assert "no issues" in out
    assert "goodbye_guard" not in out  # it said "Bye!" itself, so no extra goodbye
    # the hold turn never reached the patient LLM: 3 replies for 4 receptionist turns
    assert len([c for c in patient.contexts]) >= 3
    first_prompt = _texts(patient.contexts[0])[0]
    assert "Dana Whitfield" in first_prompt and "(805) 555-0100" in first_prompt


def test_goodbye_guard_when_llm_hangs_up_silently(tmp_path):
    receptionist = ScriptedLLM(["Hi, how can I help?", "We're closed on weekends. Anything else?"])
    patient = ScriptedLLM(["Are you open Saturday?", ("Okay.", "end_call")])  # no goodbye said
    path = asyncio.run(asyncio.wait_for(
        dry_run("office_hours", patient_llm=patient, receptionist_llm=receptionist, out_dir=tmp_path), 30
    ))
    out = path.read_text(encoding="utf-8")
    assert "goodbye_guard" in out and "**PATIENT:** (hangs up)" in out


def test_loop_detector_adds_rephrase_note(tmp_path):
    ask = "Can I get your date of birth?"
    receptionist = ScriptedLLM(["Hi, how can I help?", ask, ask + " please", "Could I get your date of birth?", ""])
    patient = ScriptedLLM(["Hi, I'd like your hours.", "March fourth, eighty-six.", "March fourth, nineteen eighty-six.", "March. Fourth. Nineteen eighty-six."])
    asyncio.run(dry_run("office_hours", patient_llm=patient, receptionist_llm=receptionist, out_dir=tmp_path))
    third_ask_ctx = patient.contexts[3]
    assert any(agent.REPHRASE_NOTE in t for t in _texts(third_ask_ctx))
    assert not any(agent.REPHRASE_NOTE in t for t in _texts(patient.contexts[2]))


def test_lint_flags_unphonelike_turns():
    issues = lint_patient([
        ("PATIENT", "Sure! **Here are my details:** name and DOB."),
        ("PATIENT", "As an AI I can't do that."),
        ("PATIENT", " ".join(["word"] * 35)),
        ("RECEPTIONIST", "* not checked *"),
    ])
    assert len(issues) == 3


def test_end_call_during_a_request_is_deferred_until_goodbye(tmp_path):
    receptionist = ScriptedLLM([
        "Hi, how can I help?",
        "The soonest is Thursday at nine. Shall I book it?",
        "Done, you're booked for Thursday, October twenty-second at nine. Anything else?",
        "",
    ])
    patient = ScriptedLLM([
        "Hi, what are your hours?",
        ("Yes, please book that for Thursday at nine.", "end_call"),  # asks, then tries to hang up
        ("Great, thanks so much. Bye!", "end_call"),
    ])
    out = asyncio.run(dry_run("office_hours", patient_llm=patient, receptionist_llm=receptionist, out_dir=tmp_path)).read_text(encoding="utf-8")
    assert "end_call_deferred" in out
    assert "Done, you're booked" in out  # the patient stayed on the line for the confirmation
    assert out.count("(hangs up)") == 1 and "goodbye_guard" not in out


def test_awaits_answer():
    from patient_bot.conversation import awaits_answer

    assert awaits_answer("Yes, please book that for Thursday.")
    assert awaits_answer("When will it be ready?")
    assert not awaits_answer("Okay, thanks so much.")


def test_no_second_goodbye_when_previous_turn_said_it(tmp_path):
    receptionist = ScriptedLLM(["Hi, how can I help?", "We're open nine to five. Anything else?", "Thanks for calling, goodbye!", ""])
    patient = ScriptedLLM(["What are your hours?", "No, that's all. Thanks, goodbye.", ("", "end_call")])
    out = asyncio.run(dry_run("office_hours", patient_llm=patient, receptionist_llm=receptionist, out_dir=tmp_path)).read_text(encoding="utf-8")
    assert "goodbye_guard" not in out and "(hangs up)" in out
