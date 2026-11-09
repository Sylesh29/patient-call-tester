import pytest

from patient_bot.conversation import RepeatTracker, is_hold


@pytest.mark.parametrize(
    "text",
    [
        "One moment.",
        "One moment please.",
        "Sure, one moment while I pull up your chart.",
        "Let me check that for you.",
        "Okay, let me see what we have available on Tuesday.",
        "I'll look that up.",
        "I'm checking the schedule now.",
        "Please hold.",
        "Bear with me.",
        "Give me just a second.",
        "Got it. Let me take a look.",
        "Thank you — one moment.",
        "Checking now.",
        "Let me double-check that for you. One moment please.",  # seen in a dry run, slipped through
        "Transferring you now. Thank you.",  # call 05: the patient talked into the transfer
        "Okay, let me transfer you to patient support.",
        "I'll connect you with billing.",
        "Please hold while I transfer you.",
        "I can connect you to our patient support team. Transferring you now.",  # verify run: slipped through
        # batch 4, all four slipped through:
        "Let me check for openings this weekend or after 5PM on weekdays. One moment.",  # call 17
        "I'll check for openings after 5PM on Tuesday, October 27. One moment.",  # call 17
        "Thank you for confirming. One moment while I look up your record. I'm",  # call 18, cut off
        "Thanks for confirming. Let me check the schedule for Thursday afternoon flu shot appointment.",  # call 20
        "I'll connect you to our patient support team for help. Please stay on the line. Transfer you now.",  # call 23
    ],
)
def test_hold_turns(text):
    assert is_hold(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Thanks for calling, how can I help you today?",
        "Let me check. You're all set for Tuesday at three.",  # content after the hold
        "Let me check, can you confirm your date of birth?",  # question
        "Let me get your date of birth.",  # a request, not a hold
        "Let me confirm, you're booked for Tuesday at three.",
        "We're open Monday through Friday, eight to five.",
        "Okay.",  # pure acknowledgement, not a hold
        "One moment, I see two appointments for you: Tuesday at three and Friday at ten.",
        "Let me check whether Doctor Patel has any openings on Saturday mornings next week because we sometimes add clinics.",
        "Would you like me to transfer you to patient support?",  # an offer is a question, not a hold
        "Thanks for confirming. Your appointment is Tuesday at three.",  # filler + real content
        "Thank you. I have you down for Thursday at ten with Doctor Noble.",
        "I can connect you with our billing team, or help you here. Which do you prefer?",
    ],
)
def test_not_hold_turns(text):
    assert not is_hold(text)


def test_call33_transfer_pickup_line_is_hold_when_transfer_was_requested():
    """call 33: patient said "please connect me to the support team then," and the
    transfer-confirmation line came back from STT as "Chest ringing now. Thank you."
    -- no recognizable hold/transfer vocabulary at all. It must still be gated, via
    the transfer_pending context (set right after the patient asks to be transferred),
    not by matching words in this particular sentence."""
    assert is_hold("Chest ringing now. Thank you.", transfer_pending=True)


def test_plain_thank_you_is_not_a_hold():
    """Without a transfer having just been requested, a short "Thank you." is an
    ordinary acknowledgement and must not silence the patient."""
    assert not is_hold("Thank you.")


def test_repeat_tracker_counts_rephrased_repeats():
    t = RepeatTracker()
    assert t.add("Can I get your date of birth?") == 1
    assert t.add("Sure, thanks.") == 0  # not a question
    assert t.add("Can I get your date of birth please?") == 2
    assert t.add("What is the reason for your visit?") == 1
    assert t.add("Could I get your date of birth?") == 3


def test_spoken_date():
    from patient_bot.conversation import spoken_date

    assert spoken_date("It's 03/04/1986.") == "It's March fourth, nineteen eighty-six."
    assert spoken_date("Born 07/04/2000 and 12/31/2009") == "Born July fourth, two thousand and December thirty-first, two thousand nine"
    assert spoken_date("on 10/20/2026 at 10") == "on October twentieth, twenty twenty-six at 10"
    assert spoken_date("1/2/1905") == "January second, nineteen oh five"
    assert spoken_date("13/45/1986 and 10:30 and 805-555-0100") == "13/45/1986 and 10:30 and 805-555-0100"


def test_speak_dates_handles_split_stream_chunks():
    import asyncio

    from patient_bot.conversation import speak_dates

    async def stream(parts):
        for p in parts:
            yield p

    async def collect(parts):
        return "".join([c async for c in speak_dates(stream(parts))])

    assert asyncio.run(collect(["It's 03", "/04/19", "86. Thanks"])) == "It's March fourth, nineteen eighty-six. Thanks"
    assert asyncio.run(collect(["Hello ", "there"])) == "Hello there"


def test_written_tool_call_is_stripped_and_never_spoken():
    import asyncio

    from patient_bot.conversation import speak_dates, strip_tool_text, tool_text_start

    glitch = 'Thanks, goodbye. functions.end_call({reason: "got info about refill timing"})'
    assert strip_tool_text(glitch) == "Thanks, goodbye."
    assert tool_text_start("Thanks, bye!") == -1

    async def stream(parts):
        for p in parts:
            yield p

    async def spoken(parts):
        return "".join([c async for c in speak_dates(stream(parts))])

    assert asyncio.run(spoken(["Thanks, good", "bye. functi", 'ons.end_call({reason: "x"})'])) == "Thanks, goodbye. "
    assert asyncio.run(spoken(["Okay. end_call(", "reason)"])) == "Okay. "


def test_transfer_pending_never_silences_a_refusal_question_or_long_turn():
    assert not is_hold("Sorry, I can't transfer you right now.", transfer_pending=True)
    assert not is_hold("Sure. Who would you like to speak with?", transfer_pending=True)
    assert not is_hold("Before I do that, I need to confirm your date of birth and your phone number.", transfer_pending=True)
