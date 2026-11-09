"""Environment settings. Every variable is documented in .env.example."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

AGENT_NAME = "patient-caller"
CALLS_DIR = ROOT / "calls"
SCENARIOS_DIR = ROOT / "scenarios"


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        raise SystemExit(f"missing env var {name} (see .env.example)")
    return value


def check(*names: str) -> None:
    """Fail fast, listing every missing variable at once."""
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise SystemExit(f"missing env vars: {', '.join(missing)} (see .env.example)")


LIVEKIT_VARS = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
CALL_VARS = LIVEKIT_VARS + ("LIVEKIT_SIP_OUTBOUND_TRUNK_ID", "CALLER_ID")
TRUNK_VARS = ("SIP_TRUNK_ADDRESS", "SIP_AUTH_USERNAME", "SIP_AUTH_PASSWORD", "CALLER_ID")
RECORDING_VARS = ("SIGNALWIRE_SPACE", "SIGNALWIRE_PROJECT_ID", "SIGNALWIRE_API_TOKEN")
PIPELINE_VARS = ("DEEPGRAM_API_KEY", "OPENAI_API_KEY", "CARTESIA_API_KEY")
