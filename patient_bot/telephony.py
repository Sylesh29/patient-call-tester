"""Outbound dialing: destination allowlist, caller ID guard, SIP error mapping, hangup."""

import logging
import re

from livekit import api

log = logging.getLogger("patient_bot.telephony")

# The ONLY number this bot may ever dial. Hardcoded on purpose: no env var,
# CLI flag or scenario file can widen it.
ALLOWED_DESTINATIONS = frozenset({"+15555550100"})
TARGET_NUMBER = "+15555550100"

_FORMATTING = re.compile(r"[\s\-().]")
_E164 = re.compile(r"\+[1-9]\d{6,14}")


class NumberNotAllowed(Exception):
    pass


def normalize(number: str) -> str:
    """Strip common formatting; require strict E.164 (leading +, digits only)."""
    cleaned = _FORMATTING.sub("", number or "")
    if not _E164.fullmatch(cleaned):
        raise NumberNotAllowed(f"not an E.164 number: {number!r}")
    return cleaned


def assert_allowed(number: str) -> str:
    """Return the normalized number, or raise if it is not on the allowlist."""
    normalized = normalize(number)
    if normalized not in ALLOWED_DESTINATIONS:
        raise NumberNotAllowed(f"refusing to dial {normalized}: not on the allowlist")
    return normalized


def assert_caller_id(caller_id: str, trunk_numbers: list[str]) -> str:
    """Every call must originate from the one configured caller ID, and the
    stored LiveKit trunk must be locked to exactly that number."""
    caller = normalize(caller_id)
    if [normalize(n) for n in trunk_numbers] != [caller]:
        raise NumberNotAllowed(
            f"trunk numbers {trunk_numbers} must be exactly [{caller}]"
        )
    return caller


def describe_sip_error(err: api.SipCallError) -> str:
    """Map a failed dial to a short end reason for meta.json."""
    code = err.sip_status_code or 0
    if code in (486, 600):
        return "busy"
    if code == 603:
        return "declined"
    if code in (408, 480, 487):
        return "no_answer"
    if 500 <= code < 600:
        return "trunk_failure"
    if code in (401, 403, 407):
        return "trunk_auth_failed"
    return f"sip_error_{code}" if code else "dial_failed"


async def dial(
    lkapi: api.LiveKitAPI,
    *,
    room_name: str,
    to_number: str,
    trunk_id: str,
    caller_id: str,
    identity: str,
) -> api.SIPParticipantInfo:
    """Place the call and block until answered. Raises SipCallError on failure."""
    to_number = assert_allowed(to_number)
    log.info("dialing %s from %s (room %s)", to_number, caller_id, room_name)
    return await lkapi.sip.create_sip_participant(
        api.CreateSIPParticipantRequest(
            room_name=room_name,
            sip_trunk_id=trunk_id,
            sip_number=caller_id,
            sip_call_to=to_number,
            participant_identity=identity,
            participant_name="Receptionist",
            wait_until_answered=True,
        )
    )
