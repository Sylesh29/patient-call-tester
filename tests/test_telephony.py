import asyncio

import pytest

from patient_bot import telephony
from patient_bot.telephony import NumberNotAllowed, assert_allowed, assert_caller_id


@pytest.mark.parametrize(
    "number",
    ["+15555550100", "+1 555 555 0100", "+1 (555) 555-0100", "+1.555.555.0100"],
)
def test_target_number_allowed_in_common_formats(number):
    assert assert_allowed(number) == "+15555550100"


@pytest.mark.parametrize(
    "number",
    [
        "+15555550101",      # off by one digit
        "+15105550123",      # any other US number
        "+915555550100",     # same digits, other country
        "15555550100",       # missing + (ambiguous, rejected)
        "5555550100",        # national format
        "+15555550100;ext=1",
        "+155555501000",     # trailing extra digit
        "sip:+15555550100@evil.example",
        "",
        "   ",
    ],
)
def test_everything_else_refused(number):
    with pytest.raises(NumberNotAllowed):
        assert_allowed(number)


def test_allowlist_is_exactly_one_number_and_immutable():
    assert telephony.ALLOWED_DESTINATIONS == frozenset({"+15555550100"})
    assert isinstance(telephony.ALLOWED_DESTINATIONS, frozenset)


def test_dial_refuses_before_touching_the_api():
    class ExplodingAPI:
        @property
        def sip(self):
            raise AssertionError("API must not be called for a disallowed number")

    with pytest.raises(NumberNotAllowed):
        asyncio.run(
            telephony.dial(
                ExplodingAPI(),
                room_name="r",
                to_number="+15105550123",
                trunk_id="ST_x",
                caller_id="+15550001111",
                identity="receptionist",
            )
        )


def test_caller_id_must_match_trunk_exactly():
    assert assert_caller_id("+1 555 000 1111", ["+15550001111"]) == "+15550001111"
    with pytest.raises(NumberNotAllowed):
        assert_caller_id("+15550001111", ["+15550002222"])
    with pytest.raises(NumberNotAllowed):
        assert_caller_id("+15550001111", ["+15550001111", "+15550002222"])
    with pytest.raises(NumberNotAllowed):
        assert_caller_id("+15550001111", ["*"])  # wildcard trunk not allowed
