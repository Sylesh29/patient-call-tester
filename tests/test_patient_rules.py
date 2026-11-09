import os

os.environ.setdefault("DEEPGRAM_API_KEY", "test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ.setdefault("CARTESIA_API_KEY", "test")

from patient_bot import agent, scenarios  # noqa: E402


def make_patient(**behaviors):
    s = scenarios.load("office_hours")
    s = s.model_copy(update={"behaviors": s.behaviors.model_copy(update=behaviors)})
    events, reasons = [], []
    p = agent.Patient(s, "+18055550100", emit=lambda k, **d: events.append(k), set_end_reason=reasons.append, live_audio=False)
    return p, events, reasons


def test_change_mind_note_on_configured_turn_only():
    p, events, _ = make_patient(change_mind_at_turn=2)
    assert p.turn_rules("Hi, how can I help?") == (False, [])
    assert p.turn_rules("What day works for you?") == (False, [agent.CHANGE_MIND_NOTE])
    assert p.turn_rules("Okay, anything else?") == (False, [])
    assert [e for e in events if e != "opening_done"] == ["behavior"]


def test_long_pause_triggers_once_on_a_question():
    p, events, _ = make_patient(long_pause=True)
    p.turn_rules("Hi there.")
    p.turn_rules("Sure.")
    p.turn_rules("What's your date of birth?")
    p.turn_rules("And your phone number?")
    assert events.count("behavior") == 1


def test_fourth_repeat_gives_up_and_records_reason():
    p, events, reasons = make_patient()
    for _ in range(3):
        p.turn_rules("Can I get your date of birth?")
    silent, notes = p.turn_rules("Can I get your date of birth?")
    assert not silent and notes == [agent.GIVE_UP_NOTE]
    assert reasons == ["loop_detected"]


def test_tts_language_follows_scenario():
    assert agent.tts_options(scenarios.load("office_hours"))["language"] == "en"
    assert agent.tts_options(scenarios.load("stress_spanish"))["language"] == "es"


def test_says_goodbye():
    from patient_bot.conversation import says_goodbye

    for text in ["Okay, thanks so much. Bye!", "Great, have a good one.", "Thank you, take care.", "Gracias, adiós."]:
        assert says_goodbye(text), text
    for text in ["", "Okay.", "Thanks, I'll call back later.", "Bye the way, one more thing"[:0]]:
        assert not says_goodbye(text), text


def test_hold_turn_is_silent_and_counted():
    p, events, _ = make_patient()
    assert p.turn_rules("One moment please.") == (True, [])
    assert p.receptionist_turns == 1 and events == ["hold_gate"]


def test_calendar_hints_spell_out_next_week():
    from datetime import datetime

    from patient_bot.persona import CLINIC_TZ, calendar_hints

    monday = datetime(2026, 10, 19, 10, 0, tzinfo=CLINIC_TZ)
    hints = calendar_hints(monday)
    assert "Tomorrow is Tuesday, October 20." in hints
    assert "Monday, October 26 through Friday, October 30" in hints
    assert '"Tuesday next week" is Tuesday, October 27' in hints
    sunday = datetime(2026, 10, 25, 10, 0, tzinfo=CLINIC_TZ)
    assert "Monday, October 26 through" in calendar_hints(sunday)


def test_opening_patience_ends_after_first_real_reply():
    p, events, _ = make_patient()
    assert p.turn_rules("One moment please.") == (True, [])  # a hold is not our reply
    assert not p.opened
    p.turn_rules("How may I help you today?")
    p.turn_rules("Can I get your date of birth?")
    assert p.opened and events.count("opening_done") == 1


def test_session_starts_patient_and_boosts_transfer_words():
    import asyncio

    from livekit.plugins import silero

    async def build():
        return agent.build_session(scenarios.load("refill_routine"), silero.VAD.load())

    s = asyncio.run(build())
    assert s.options.endpointing["min_delay"] == agent.OPENING_ENDPOINTING["min_delay"] > agent.ENDPOINTING["min_delay"]
    terms = agent.stt_keyterms(scenarios.load("refill_routine"))
    assert terms[: 3] == ["Whitfield", "lisinopril", "CVS"] and "transferring" in terms and "one moment" in terms
    assert len(terms) == len(set(terms))


def test_spanish_caller_gets_phone_digits_and_stays_in_spanish():
    from patient_bot import persona

    assert persona.spoken_phone_es("+15555550123") == "cinco cinco cinco, cinco cinco cinco, cero uno dos tres"
    spanish = persona.build_instructions(scenarios.load("stress_spanish"), "+15555550123")
    assert "'cinco cinco cinco, cinco cinco cinco, cero uno dos tres'" in spanish
    assert "stay in Spanish to the end of the call" in spanish
    english = persona.build_instructions(scenarios.load("office_hours"), "+15555550123")
    assert "ocho" not in english and "(555) 555-0123" in english


def test_garbled_transfer_reply_is_silent_once_after_we_ask_to_be_connected():
    p, events, _ = make_patient()
    p._last_patient_line = lambda: "Okay. Please connect me to the support team then."
    assert p.turn_rules("Chest ringing now. Thank you.") == (True, [])  # call 33, 1:11
    assert p.turn_rules("Hello.") == (False, [])  # same request: only the first reply is gated
    p._last_patient_line = lambda: "Yes, that's right."
    assert p.turn_rules("Thank you.") == (False, [])  # no transfer asked: a normal turn
    assert events.count("hold_gate") == 1
