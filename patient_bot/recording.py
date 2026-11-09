"""After a call: fetch the recording and retranscribe each channel offline.

Primary audio is the carrier's recording: SignalWire records the receptionist's
leg in stereo from the moment it answers (SWML `record_call` in the `confirm`
step), so it holds exactly what crossed the phone line, both sides on separate
channels, timeline starting at answer. Fallback is the SDK's local stereo OGG
saved by the agent.

The offline pass sends the file to Deepgram's prerecorded API with
multichannel=true, so each side is transcribed on its own. Bug quotes come from
this pass, never from our live STT, which can mishear the receptionist.
"""

import json
import logging
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

log = logging.getLogger("patient_bot.recording")

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
RECORDINGS_PATH = "/api/relay/rest/recordings"
RECORDING_READY_TIMEOUT = 180.0  # the carrier needs a little while to finish the file
MATCH_WINDOW = timedelta(seconds=60)  # recording must start within this of our answer time
MAX_PAGES = 5


# --- SignalWire ---------------------------------------------------------------


def _ts(value: str) -> datetime:
    """SignalWire's API returns RFC 2822 dates ("Mon, 19 Oct 2026 09:38:56 +0000"),
    not the ISO 8601 its docs suggest; accept both."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return parsedate_to_datetime(value)


def list_recordings(http: httpx.Client) -> list[dict]:
    """Newest recordings in the project (a few pages are plenty: calls run one at a time)."""
    out, url = [], RECORDINGS_PATH
    for _ in range(MAX_PAGES):
        resp = http.get(url)
        resp.raise_for_status()
        body = resp.json()
        out += body.get("data", [])
        url = (body.get("links") or {}).get("next")
        if not url:
            break
    return out


def pick_recording(recordings: list[dict], answered_at: str) -> dict | None:
    """The recording for this call: started closest to when the call was answered,
    within MATCH_WINDOW. Calls never overlap, so the time window is unambiguous."""
    answered = _ts(answered_at)
    near = [r for r in recordings if abs(_ts(r["created_at"]) - answered) <= MATCH_WINDOW]
    if not near:
        return None
    return min(near, key=lambda r: (not r.get("stereo"), abs(_ts(r["created_at"]) - answered)))


def wait_for_recording(http: httpx.Client, answered_at: str, timeout: float = RECORDING_READY_TIMEOUT, poll: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        rec = pick_recording(list_recordings(http), answered_at)
        if rec and rec["status"] == "finished":
            return rec
        if rec and rec["status"] == "no_input":
            raise RuntimeError(f"recording {rec['id']} captured no audio (status no_input)")
        if time.monotonic() > deadline:
            state = rec["status"] if rec else "none found near the answer time"
            raise TimeoutError(f"no finished recording for this call ({state})")
        time.sleep(poll)


def download_mp3(http: httpx.Client, rec: dict, dest: Path) -> int:
    """`url` is relative to the Space; adding .mp3 returns the audio."""
    resp = http.get(f"{rec['url']}.mp3")
    resp.raise_for_status()
    dest.write_bytes(resp.content)
    return 2 if rec.get("stereo") else 1


def fetch_carrier_recording(meta: dict, call_dir: Path, *, space: str, project_id: str, token: str) -> dict:
    with httpx.Client(base_url=f"https://{space}", auth=(project_id, token), timeout=60, follow_redirects=True) as http:
        rec = wait_for_recording(http, meta["answered_at"])
        channels = download_mp3(http, rec, call_dir / "recording.mp3")
    return {
        "source": "signalwire",
        "file": "recording.mp3",
        "channels": channels,
        "recording_id": rec["id"],
        "recording_start_utc": rec["created_at"],
        "recording_duration_s": rec.get("duration_in_seconds"),
        "price_usd": rec.get("price"),
    }


# --- Deepgram offline pass --------------------------------------------------

CONTENT_TYPES = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav"}


def retranscribe(audio: Path, api_key: str, *, language: str = "en", keyterms: list[str] = (), http: httpx.Client | None = None) -> dict:
    """Prerecorded Deepgram Nova-3, each channel transcribed separately. Saves the
    raw response next to the audio as deepgram.json and returns it."""
    params = [
        ("model", "nova-3"),
        ("language", language),
        ("multichannel", "true"),
        ("utterances", "true"),
        ("punctuate", "true"),
        ("smart_format", "true"),
        ("utt_split", "0.8"),
    ] + [("keyterm", k) for k in keyterms]
    headers = {"Authorization": f"Token {api_key}", "Content-Type": CONTENT_TYPES[audio.suffix]}
    own = http is None
    http = http or httpx.Client(timeout=120)
    try:
        resp = http.post(DEEPGRAM_URL, params=params, headers=headers, content=audio.read_bytes())
        resp.raise_for_status()
        result = resp.json()
    finally:
        if own:
            http.close()
    (audio.parent / "deepgram.json").write_text(json.dumps(slim(result), indent=1), encoding="utf-8")
    return result


def slim(result: dict) -> dict:
    """What we keep on disk: per-utterance text and timing, no per-word arrays
    (smaller, and lets redaction see whole phrases)."""
    res = result.get("results", {})
    return {
        "metadata": {k: result.get("metadata", {}).get(k) for k in ("request_id", "created", "duration", "channels", "models")},
        "utterances": [{k: u.get(k) for k in ("channel", "start", "end", "confidence", "transcript")} for u in res.get("utterances", [])],
        "channels": [(c.get("alternatives") or [{}])[0].get("transcript", "") for c in res.get("channels", [])],
    }


def utterances(result: dict) -> list[dict]:
    """Flatten Deepgram utterances to {channel, start, end, text}."""
    out = [
        {"channel": u.get("channel", 0), "start": float(u["start"]), "end": float(u["end"]), "text": u["transcript"].strip()}
        for u in result.get("results", {}).get("utterances", [])
        if u.get("transcript", "").strip()
    ]
    return sorted(out, key=lambda u: u["start"])
