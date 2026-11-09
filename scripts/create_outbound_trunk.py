"""Create (or show) the LiveKit outbound SIP trunk that points at the carrier
(a SignalWire SIP Credential).

The trunk is locked to exactly one number, CALLER_ID, so LiveKit itself refuses
to originate from anything else.

    uv run python scripts/create_outbound_trunk.py           # create
    uv run python scripts/create_outbound_trunk.py --list    # show existing trunks
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from livekit import api  # noqa: E402

from patient_bot import config  # noqa: E402
from patient_bot.telephony import normalize  # noqa: E402

TRUNK_NAME = "patient-voice-tester"
TRANSPORTS = {
    "tls": api.SIPTransport.SIP_TRANSPORT_TLS,
    "tcp": api.SIPTransport.SIP_TRANSPORT_TCP,
    "udp": api.SIPTransport.SIP_TRANSPORT_UDP,
}


async def main(list_only: bool) -> None:
    config.check(*config.LIVEKIT_VARS)
    async with api.LiveKitAPI() as lkapi:
        existing = await lkapi.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest())
        for t in existing.items:
            print(f"{t.sip_trunk_id}  name={t.name!r}  address={t.address}  numbers={list(t.numbers)}")
        if list_only:
            return
        if any(t.name == TRUNK_NAME for t in existing.items):
            print(f"trunk {TRUNK_NAME!r} already exists; not creating another")
            return

        config.check(*config.TRUNK_VARS)
        address = config.env("SIP_TRUNK_ADDRESS")
        if address.startswith(("sip:", "sips:")) or "@" in address or ";" in address:
            raise SystemExit(f"SIP_TRUNK_ADDRESS must be the bare host (e.g. my-space.sip.signalwire.com), got {address!r}")
        transport = config.env("SIP_TRANSPORT", "tls").lower()
        if transport not in TRANSPORTS:
            raise SystemExit(f"SIP_TRANSPORT must be one of {', '.join(TRANSPORTS)}")
        trunk = await lkapi.sip.create_outbound_trunk(
            api.CreateSIPOutboundTrunkRequest(
                trunk=api.SIPOutboundTrunkInfo(
                    name=TRUNK_NAME,
                    address=address,
                    numbers=[normalize(config.env("CALLER_ID"))],
                    auth_username=config.env("SIP_AUTH_USERNAME"),
                    auth_password=config.env("SIP_AUTH_PASSWORD"),
                    transport=TRANSPORTS[transport],
                    destination_country="US",
                )
            )
        )
        print(f"created {trunk.sip_trunk_id}")
        print(f"add to .env:  LIVEKIT_SIP_OUTBOUND_TRUNK_ID={trunk.sip_trunk_id}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true", help="only list existing outbound trunks")
    asyncio.run(main(parser.parse_args().list))
