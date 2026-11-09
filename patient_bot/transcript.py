"""Per-call event capture. Everything is timestamped in seconds since the call
was answered, which is also where the carrier's record-from-answer audio starts.

Files written into the call folder:
  events.jsonl          raw session events (state changes, transcripts, metrics)
  transcript_live.txt   both sides from the live pipeline, "[mm:ss] SPEAKER: text"
  meta.json             written last; its presence means the call is finished
"""

import json
import os
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

SPEAKER = {"user": "RECEPTIONIST", "assistant": "PATIENT"}
RECEPTIONIST, PATIENT = "RECEPTIONIST", "PATIENT"

LINE_SPLIT_GAP = 2.0  # same-speaker pause longer than this starts a new transcript line
SLOW_RESPONSE = 3.0  # receptionist taking longer than this to answer is flagged
OVERLAP = -0.3  # starting this far before the other side finished counts as talking over


def utc(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def mmss(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class CallLog:
    def __init__(self, call_dir: Path, meta: dict):
        self.dir = call_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta = {**meta, "dialed_at": utc(time.time())}
        self.t0: float | None = None  # wall clock at answer
        self.items: list[dict] = []
        self._events = open(self.dir / "events.jsonl", "a", encoding="utf-8")
        self._finished = False

    def rel(self, ts: float | None = None) -> float:
        ts = ts or time.time()
        return round(ts - self.t0, 3) if self.t0 else 0.0

    def event(self, kind: str, ts: float | None = None, **data) -> None:
        if self._finished:
            return
        self._events.write(json.dumps({"t": self.rel(ts), "kind": kind, **data}) + "\n")
        self._events.flush()

    def answered(self, attributes: dict[str, str]) -> None:
        self.t0 = time.time()
        self.meta["answered_at"] = utc(self.t0)
        self.meta["sip_call_status"] = attributes.get("sip.callStatus")
        self.meta["sip_call_id"] = attributes.get("sip.callID")
        self.meta["sip_call_id_full"] = attributes.get("sip.callIDFull")  # the carrier's SIP Call-ID
        self.event("answered", sip_attributes=attributes)

    def item(self, role: str, text: str, created_at: float, interrupted: bool) -> None:
        if role not in SPEAKER or not text:
            return
        entry = {"t": self.rel(created_at), "speaker": SPEAKER[role], "text": text, "interrupted": interrupted}
        self.items.append(entry)
        self.event("item", **entry)

    def end_reason(self, reason: str) -> None:
        """First caller wins: the most specific reason is recorded before generic ones."""
        self.meta.setdefault("end_reason", reason)

    def finish(self, **extra) -> None:
        if self._finished:
            return
        ended = time.time()
        self.meta.update(extra)
        self.meta.setdefault("end_reason", "unknown")
        self.meta["ended_at"] = utc(ended)
        self.meta["duration_s"] = round(ended - self.t0, 1) if self.t0 else 0.0
        self.event("finished", end_reason=self.meta["end_reason"])
        self._finished = True
        self._events.close()

        lines = [f"[{mmss(i['t'])}] {i['speaker']}: {i['text']}" for i in self.items]
        (self.dir / "transcript_live.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

        tmp = self.dir / "meta.json.tmp"
        tmp.write_text(json.dumps(self.meta, indent=2), encoding="utf-8")
        os.replace(tmp, self.dir / "meta.json")


# --- Offline transcript: speaker mapping, lines, latency -------------------


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z']+", text.lower()))


def map_channels(utts: list[dict], live_items: list[dict], default: dict[int, str]) -> tuple[dict[int, str], str]:
    """Decide which channel is the patient by comparing each channel's words with
    what our bot actually said (the LLM text we sent to TTS). No guessing about
    how the carrier orders the legs."""
    patient_words = _words(" ".join(i["text"] for i in live_items if i["speaker"] == PATIENT))
    channels = sorted({u["channel"] for u in utts})
    if len(channels) != 2 or not patient_words:
        return default, "default"

    def score(ch: int) -> float:
        words = _words(" ".join(u["text"] for u in utts if u["channel"] == ch))
        return len(words & patient_words) / max(1, len(words | patient_words))

    a, b = channels
    patient_ch = a if score(a) >= score(b) else b
    return {patient_ch: PATIENT, (b if patient_ch == a else a): RECEPTIONIST}, "text_match"


def build_lines(utts: list[dict], channel_map: dict[int, str]) -> list[dict]:
    """Merge utterances into transcript lines and annotate turn-taking:
    response_latency_s  gap since the OTHER side stopped (negative = talked over them)
    pause_before_s      silence inside the same speaker's turn (e.g. "one moment ... okay")"""
    lines: list[dict] = []
    last_end = {RECEPTIONIST: None, PATIENT: None}
    for u in sorted(utts, key=lambda u: u["start"]):
        speaker = channel_map.get(u["channel"], f"CH{u['channel']}")
        prev = lines[-1] if lines else None
        if prev and prev["speaker"] == speaker and u["start"] - prev["end"] <= LINE_SPLIT_GAP:
            prev["text"] += " " + u["text"]
            prev["end"] = max(prev["end"], u["end"])
        else:
            line = {"speaker": speaker, "start": round(u["start"], 2), "end": round(u["end"], 2), "text": u["text"]}
            other = PATIENT if speaker == RECEPTIONIST else RECEPTIONIST
            if prev and prev["speaker"] != speaker and last_end.get(other) is not None:
                line["response_latency_s"] = round(u["start"] - last_end[other], 2)
            elif prev and prev["speaker"] == speaker:
                line["pause_before_s"] = round(u["start"] - prev["end"], 2)
            lines.append(line)
        lines[-1]["end"] = round(lines[-1]["end"], 2)
        last_end[speaker] = max(last_end.get(speaker) or 0.0, u["end"])
    return lines


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 2)
    return round(statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1], 2)


def turn_stats(lines: list[dict]) -> dict:
    stats = {}
    for speaker in (RECEPTIONIST, PATIENT):
        lat = [l["response_latency_s"] for l in lines if l["speaker"] == speaker and "response_latency_s" in l]
        positive = [x for x in lat if x >= 0]
        stats[speaker.lower()] = {
            "responses": len(lat),
            "latency_p50_s": _pct(positive, 50),
            "latency_p90_s": _pct(positive, 90),
            "latency_max_s": round(max(positive), 2) if positive else None,
            "talked_over_other": [
                {"at": mmss(l["start"]), "overlap_s": -l["response_latency_s"]}
                for l in lines if l["speaker"] == speaker and l.get("response_latency_s", 0) < OVERLAP
            ],
        }
    stats["slow_receptionist_responses"] = [
        {"at": mmss(l["start"]), "latency_s": l["response_latency_s"], "text": l["text"][:80]}
        for l in lines if l["speaker"] == RECEPTIONIST and l.get("response_latency_s", 0) > SLOW_RESPONSE
    ]
    stats["long_pauses_within_turn"] = [
        {"at": mmss(l["start"]), "speaker": l["speaker"], "pause_s": l["pause_before_s"]}
        for l in lines if l.get("pause_before_s", 0) > SLOW_RESPONSE
    ]
    return stats


def live_pipeline_stats(events_path: Path) -> dict:
    """Our own pipeline latency breakdown from the live metrics events."""
    eou, ttft, ttfb = [], [], []
    tokens = {"prompt": 0, "completion": 0}
    tts_chars = 0
    stt_audio_s = 0.0
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            ev = json.loads(line)
            if ev.get("kind") != "metrics":
                continue
            m = ev["data"]
            t = m.get("type")
            if t == "eou_metrics":
                eou.append(m["end_of_utterance_delay"])
            elif t == "llm_metrics" and not m.get("cancelled"):
                ttft.append(m["ttft"])
                tokens["prompt"] += m.get("prompt_tokens") or 0
                tokens["completion"] += m.get("completion_tokens") or 0
            elif t == "tts_metrics" and not m.get("cancelled"):
                ttfb.append(m["ttfb"])
                tts_chars += m.get("characters_count") or 0
            elif t == "stt_metrics":
                stt_audio_s += m.get("audio_duration") or 0.0
    return {
        "end_of_utterance_delay_p50_s": _pct(eou, 50),
        "llm_ttft_p50_s": _pct(ttft, 50),
        "tts_ttfb_p50_s": _pct(ttfb, 50),
        "llm_tokens": tokens,
        "tts_characters": tts_chars,
        "stt_audio_s": round(stt_audio_s, 1),
    }


def alignment_offset(lines: list[dict], events_path: Path) -> float | None:
    """Seconds to add to live (answer-relative) times to land on the recording
    timeline: first receptionist speech in the audio vs the first time our VAD
    heard them. Near zero for the carrier file; a sanity check, not a correction."""
    first_audio = next((l["start"] for l in lines if l["speaker"] == RECEPTIONIST), None)
    first_live = None
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            ev = json.loads(line)
            if ev.get("kind") == "receptionist_state" and ev.get("state") == "speaking":
                first_live = ev["t"]
                break
    if first_audio is None or first_live is None:
        return None
    return round(first_audio - first_live, 2)


def write_transcripts(call_dir: Path, lines: list[dict], doc: dict) -> None:
    text = "\n".join(f"[{mmss(l['start'])}] {l['speaker']}: {l['text']}" for l in lines)
    (call_dir / "transcript.txt").write_text(text + "\n", encoding="utf-8")
    (call_dir / "transcript.json").write_text(json.dumps({**doc, "lines": lines}, indent=2), encoding="utf-8")


def live_lines(call_dir: Path) -> list[dict]:
    """Live transcript items from events.jsonl (used for speaker mapping, and as
    the transcript of last resort when no recording could be retranscribed)."""
    events = call_dir / "events.jsonl"
    if not events.exists():
        return []
    items = [json.loads(l) for l in events.read_text(encoding="utf-8").splitlines()]
    return [{"speaker": e["speaker"], "start": e["t"], "end": e["t"], "text": e["text"]} for e in items if e.get("kind") == "item"]


# --- Redaction -----------------------------------------------------------------
# The target company's name and acronym are kept out of the repo. The
# receptionist says its company name on calls, so every text artifact is
# redacted after collection (the audio itself is left untouched). This public
# copy ships a placeholder pattern ("Acme Health" / "AHAI"); point _NAME and the
# acronym pattern at the real target before running new calls.

_NAME = r"a\W*c\W*m\W*e\W*h\W*e\W*a\W*l\W*t\W*h"
_REDACTIONS = [
    (re.compile(_NAME + r"(?:\W*a\W*i\b)?", re.I), "[company]"),
    (re.compile(r"\ba\W?h\W?a\W?i\b", re.I), "[company]"),
]
TEXT_SUFFIXES = {".txt", ".json", ".jsonl", ".md"}


def redact_text(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def redact_call_dir(call_dir: Path) -> list[str]:
    """Rewrite every text file in a call folder with the company name redacted.
    Returns the names of files that changed."""
    changed = []
    for path in sorted(call_dir.iterdir()):
        if path.suffix in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8")
            clean = redact_text(text)
            if clean != text:
                path.write_text(clean, encoding="utf-8")
                changed.append(path.name)
    return changed
