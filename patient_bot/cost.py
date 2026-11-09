"""Per-call cost estimate, appended to calls/cost_log.csv.

Rates are list prices as of Oct 2026 and are ESTIMATES; they get checked against
the actual provider dashboards before the final report. Rounded up on purpose.
"""

import csv
import math
from pathlib import Path

RATES = {
    "carrier_per_min": 0.008 + 0.003,  # SignalWire: US outbound PSTN leg + inbound SIP leg from LiveKit
    "carrier_recording_per_min": 0.002,  # SignalWire cloud call recording
    "deepgram_live_per_min": 0.0077,  # Nova-3 streaming
    "deepgram_batch_per_channel_min": 0.0043,  # Nova-3 prerecorded, multichannel bills each channel
    "llm_input_per_mtok": 0.40,  # gpt-4.1-mini
    "llm_output_per_mtok": 1.60,
    "tts_per_1k_chars": 0.04,  # Cartesia Sonic, pay-as-you-go
}

COLUMNS = ["call", "scenario", "date_utc", "duration_s", "carrier", "deepgram", "llm", "tts", "total"]


def estimate(duration_s: float, pipeline: dict, retranscribed_channels: int) -> dict:
    minutes = duration_s / 60
    billed = math.ceil(minutes) if duration_s else 0
    r = RATES
    parts = {
        "carrier": billed * (r["carrier_per_min"] + r["carrier_recording_per_min"]),
        "deepgram": minutes * r["deepgram_live_per_min"] + minutes * retranscribed_channels * r["deepgram_batch_per_channel_min"],
        "llm": (pipeline["llm_tokens"]["prompt"] * r["llm_input_per_mtok"] + pipeline["llm_tokens"]["completion"] * r["llm_output_per_mtok"]) / 1e6,
        "tts": pipeline["tts_characters"] / 1000 * r["tts_per_1k_chars"],
    }
    parts = {k: round(v, 4) for k, v in parts.items()}
    parts["total"] = round(sum(parts.values()), 4)
    return parts


def append_log(log_path: Path, row: dict) -> float:
    """Append (or replace, on re-collect) this call's row; return the running total."""
    rows = []
    if log_path.exists():
        with open(log_path, newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["call"] != row["call"]]
    rows.append({k: row[k] for k in COLUMNS})
    rows.sort(key=lambda r: r["call"])
    with open(log_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return round(sum(float(r["total"]) for r in rows), 4)
