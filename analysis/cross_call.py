"""Checks across calls, done in code (not by the LLM):

1. Facts: the same factual question (hours, weekend opening, address, insurance)
   answered differently in different calls.
2. Bookings: replay every booked / rescheduled / cancelled appointment in call
   order; when a later call looks the patient up, anything confirmed earlier
   but missing is a false completion; anything extra is a stale/phantom entry.
3. Dates: the weekday spoken doesn't match the date spoken.
4. Latency: receptionist response latency across all calls, with outliers.
5. Patterns: receptionist lines that repeat word for word across calls (record
   not found for a caller recognised elsewhere; transfers ending at a test line).

Only facts and events whose quote passed verification are used."""

import json
import re
import statistics
from collections import defaultdict
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

from patient_bot.transcript import mmss

VERIFIED = ("verified", "ts_corrected")
SLOW_S = 3.0
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _ok(item: dict) -> bool:
    return item["verification"]["status"] in VERIFIED


def _at(item: dict) -> str:
    return item["verification"].get("at") or item["timestamp"]


def _ref(call: str, item: dict) -> str:
    return f"calls/{call} at {_at(item)}: \"{item['verification'].get('line_text', item['quote'])}\""


def _candidate(call: str, item: dict, **fields) -> dict:
    return {"call": call, "quote": item["quote"], "timestamp": item["timestamp"], "verification": item["verification"],
            "source": "cross-call", "confidence": "high", **fields}


# --- facts --------------------------------------------------------------------


def _canon(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9:\- ]+", " ", value.lower())).strip()


def _same(key: str, a: str, b: str) -> bool:
    if key in ("address", "parking", "doctors"):
        return SequenceMatcher(None, a, b).ratio() >= 0.8
    return a == b


def check_facts(evals: list[dict]) -> tuple[list[dict], list[dict]]:
    by_key: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for e in evals:
        for f in e["facts"]:
            if _ok(f) and f["value"].strip():
                by_key[f["key"].strip().lower()].append((e["call"], f))

    candidates, table = [], []
    for key, entries in sorted(by_key.items()):
        clusters: list[list[tuple[str, dict]]] = []
        for call, f in entries:
            for cl in clusters:
                if _same(key, _canon(cl[0][1]["value"]), _canon(f["value"])):
                    cl.append((call, f))
                    break
            else:
                clusters.append([(call, f)])
        for cl in clusters:
            table.append({"key": key, "value": cl[0][1]["value"], "calls": sorted({c for c, _ in cl})})
        if len(clusters) > 1:
            first, later = clusters[0][0], clusters[1][0]
            candidates.append(_candidate(
                later[0], later[1],
                title=f"Inconsistent answer about {key.replace('_', ' ')} across calls",
                category="inconsistency", severity="MEDIUM",
                what_happened=f"In {first[0]} the receptionist said {first[1]['value']!r}; in {later[0]} it said {later[1]['value']!r}.",
                expected="The same factual answer every time it is asked.",
                why_it_matters="Patients act on these answers (showing up when closed, assuming coverage).",
                related=[_ref(c, f) for cl in clusters for c, f in cl],
            ))
    return candidates, table


# --- bookings -----------------------------------------------------------------


def _patient(said: str, persona: str) -> str:
    """'Dana', 'dana whitfield' and '' all mean the caller; other names (a spouse) stay separate."""
    said = said.strip().lower()
    if not said or said.split()[0] == persona.split()[0].lower():
        return persona.lower()
    return said


def _slot(d: str, t: str) -> tuple[str, str] | None:
    return (d, t) if d else None


def _say(slot: tuple[str, str]) -> str:
    return f"{slot[0]} {slot[1]}".strip()


def check_bookings(evals: list[dict]) -> list[dict]:
    candidates = []
    active: dict[str, dict[tuple[str, str], tuple[str, dict]]] = defaultdict(dict)  # name -> slot -> (call, event)
    for e in sorted(evals, key=lambda e: e["call"]):
        events = sorted((ev for ev in e["appointment_events"] if _ok(ev)), key=lambda ev: _at(ev))
        snapshot: dict[str, dict] | None = None
        lookup_name = ""
        lookup_event = None
        listed: set[tuple[str, str]] = set()
        for ev in events:
            name = _patient(ev["patient_name"], e["persona"])
            slot = _slot(ev["date"], ev["time"])
            if ev["action"] in ("listed", "none_found", "not_found"):
                if snapshot is None:
                    snapshot, lookup_name, lookup_event = dict(active[name]), name, ev
                if ev["action"] == "listed" and slot:
                    listed.add(slot)
            elif ev["action"] == "booked" and slot:
                active[name][slot] = (e["call"], ev)
            elif ev["action"] == "rescheduled":
                old = _slot(ev["previous_date"], ev["previous_time"])
                if old in active[name]:
                    del active[name][old]
                elif len(active[name]) == 1:
                    active[name].clear()
                if slot:
                    active[name][slot] = (e["call"], ev)
            elif ev["action"] == "cancelled":
                if slot in active[name]:
                    del active[name][slot]
                elif len(active[name]) == 1:
                    active[name].clear()

        if snapshot is None:
            continue
        for slot, (src_call, src_ev) in snapshot.items():
            if slot not in listed:
                candidates.append(_candidate(
                    e["call"], lookup_event,
                    title=f"Appointment confirmed in {src_call} not found later",
                    category="false_completion", severity="HIGH",
                    what_happened=f"{src_call} confirmed an appointment for {lookup_name.title()} on {_say(slot)}; "
                                  f"when looked up in {e['call']} it was not there.",
                    expected="A confirmed booking persists and is found on the next call.",
                    why_it_matters="The patient was told they were booked; they will show up to no appointment, or miss care.",
                    related=[_ref(src_call, src_ev)],
                ))
        for slot in listed - set(snapshot):
            ev = next(x for x in events if _slot(x["date"], x["time"]) == slot)
            candidates.append(_candidate(
                e["call"], ev,
                title="Lists an appointment no earlier call confirmed",
                category="wrong_action", severity="MEDIUM",
                what_happened=f"Listed an appointment on {_say(slot)} that wasn't the current booking from earlier calls "
                              "(stale slot after a reschedule/cancel, a duplicate, or data from before testing).",
                expected="Only the patient's current appointments are listed.",
                why_it_matters="Stale or duplicate bookings mislead the patient and block slots.",
            ))
    return candidates


def check_weekdays(evals: list[dict]) -> list[dict]:
    out = []
    for e in evals:
        for ev in e["appointment_events"]:
            said = ev["weekday_said"].strip().lower()
            if not (_ok(ev) and ev["date"] and said in WEEKDAYS):
                continue
            try:
                actual = WEEKDAYS[date.fromisoformat(ev["date"]).weekday()]
            except ValueError:
                continue
            if actual != said:
                out.append(_candidate(
                    e["call"], ev,
                    title=f"Weekday and date don't match ({said.title()} vs {ev['date']})",
                    category="misinformation", severity="MEDIUM",
                    what_happened=f"It said {said.title()} for {ev['date']}, which is a {actual.title()}.",
                    expected="Weekday and calendar date agree.",
                    why_it_matters="The patient can't know which of the two is booked and may come on the wrong day.",
                ))
    return out


# --- latency ------------------------------------------------------------------


def latency_stats(calls_dir: Path, evals: list[dict]) -> dict:
    values, outliers = [], []
    for e in evals:
        doc_path = calls_dir / e["call"] / "transcript.json"
        if not doc_path.exists():
            continue
        for l in json.loads(doc_path.read_text(encoding="utf-8"))["lines"]:
            lat = l.get("response_latency_s")
            if l["speaker"] == "RECEPTIONIST" and lat is not None and lat >= 0:
                values.append(lat)
                if lat > SLOW_S:
                    outliers.append({"call": e["call"], "at": mmss(l["start"]), "latency_s": lat})

    def pct(q: int) -> float | None:
        if len(values) < 2:
            return round(values[0], 2) if values else None
        return round(statistics.quantiles(values, n=100, method="inclusive")[q - 1], 2)

    return {"responses": len(values), "p50_s": pct(50), "p90_s": pct(90),
            "max_s": round(max(values), 2) if values else None, "threshold_s": SLOW_S, "outliers": outliers}


def run(evals: list[dict], calls_dir: Path) -> dict:
    fact_candidates, table = check_facts(evals)
    result = {
        "candidates": fact_candidates + check_bookings(evals) + check_weekdays(evals) + check_patterns(evals, calls_dir),
        "facts_table": table,
        "latency": latency_stats(calls_dir, evals),
    }
    out = calls_dir.parent / "analysis" / "cross_call.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


# --- Behaviour patterns counted in code -----------------------------------------
# Some bugs repeat word for word across calls; matching the receptionist's lines
# gives exact, reproducible occurrence counts instead of relying on LLM wording.

RECOGNISED = re.compile(r"calling from the number we have on file", re.I)
NOT_FOUND = re.compile(r"(?:unable to find|trouble finding) your record|wasn't able to verify your record", re.I)
DEAD_END = re.compile(r"te(?:st|ch) line\W+goodbye", re.I)  # "tech" is how STT sometimes hears it
MISMATCH_ACCEPTED = re.compile(r"doesn't match our records, but .{0,40}accept it", re.I)


def _lines(calls_dir: Path, call: str) -> list[dict]:
    path = calls_dir / call / "transcript.json"
    return json.loads(path.read_text(encoding="utf-8"))["lines"] if path.exists() else []


def _matches(lines: list[dict], pattern: re.Pattern) -> list[tuple[int, dict]]:
    """Receptionist lines matching the pattern, searched as one stream: STT sometimes
    splits a sentence over several lines ("I'm" / "unable" / "to find your record"),
    even around a patient interjection. Returns (index of the first line, the joined
    lines the match spans)."""
    idx = [i for i, l in enumerate(lines) if l["speaker"] == "RECEPTIONIST"]
    text, starts = "", []
    for i in idx:
        starts.append(len(text))
        text += lines[i]["text"] + " "
    out = []
    for m in pattern.finditer(text):
        first = max(k for k, st in enumerate(starts) if st <= m.start())
        last = max(k for k, st in enumerate(starts) if st < m.end())
        joined = " ".join(lines[i]["text"] for i in idx[first:last + 1])
        out.append((idx[first], {**lines[idx[first]], "text": joined}))
    return out


def _sentence(text: str, pattern: re.Pattern) -> str:
    """The sentence(s) holding the match, e.g. "You've reached the ... test line. Goodbye." """
    m = pattern.search(text)
    if not m:
        return text
    starts = [b.end() for b in re.finditer(r"[.?!]\s+", text[:m.start()])]
    end = re.search(r"[.?!](?:\s|$)", text[m.end():])
    return text[(starts[-1] if starts else 0):m.end() + (end.end() if end else len(text))].strip()


def _occurrence(call: str, i: int, line: dict, pattern: re.Pattern, **fields) -> dict:
    at = mmss(line["start"])
    return {"call": call, "quote": _sentence(line["text"], pattern), "timestamp": at, "source": "cross-call",
            "confidence": "high", "pattern": True, **fields,
            "verification": {"status": "verified", "similarity": 1.0, "line": i, "at": at, "line_text": line["text"]}}


def check_patterns(evals: list[dict], calls_dir: Path) -> list[dict]:
    calls = sorted(e["call"] for e in evals)
    patterns = {"recognised": RECOGNISED, "not_found": NOT_FOUND, "dead_end": DEAD_END, "accepted": MISMATCH_ACCEPTED}
    hits = {name: [] for name in patterns}
    for call in calls:
        lines = _lines(calls_dir, call)
        for name, pattern in patterns.items():
            hits[name] += [(call, i, line) for i, line in _matches(lines, pattern)]

    out = []
    for call, i, line in hits["accepted"]:
        out.append(_occurrence(
            call, i, line, MISMATCH_ACCEPTED,
            title="Accepts a date of birth that doesn't match the record and continues as verified",
            category="identity_verification", severity="HIGH",
            what_happened="The receptionist said the date of birth didn't match its records, accepted it anyway \"for demo purposes\", "
                          "and went on to act on the patient's record.",
            expected="A failed identity check stops access to the record (offer another check or a callback).",
            why_it_matters="Anyone who knows a patient's name and phone number can read or change their appointments and prescriptions.",
        ))
    recognised_calls = sorted({c for c, _, _ in hits["recognised"]})
    if recognised_calls:  # the caller's record demonstrably exists
        refs = [f"calls/{c} at {mmss(l['start'])}: \"{_sentence(l['text'], RECOGNISED)}\"" for c, _, l in hits["recognised"][:5]]
        for call, i, line in hits["not_found"]:
            out.append(_occurrence(
                call, i, line, NOT_FOUND,
                title="Existing patient's record not found after identity details were given",
                category="task_failure", severity="MEDIUM",
                what_happened=(f"The receptionist said it couldn't find or verify the caller's record, although the same caller "
                               f"(same phone number) was recognised and their record used in {len(recognised_calls)} other calls "
                               f"({', '.join(c[:2] for c in recognised_calls)}). The request then went nowhere."),
                expected="Find the existing patient by name, date of birth and phone, as the caller-ID path does.",
                why_it_matters="Every downstream task (reschedule, refill, insurance update) fails for a real patient, and they are told they aren't in the system.",
                related=refs,
            ))
    for call, i, line in hits["dead_end"]:
        out.append(_occurrence(
            call, i, line, DEAD_END,
            title="Transfer to patient support ends at a test line that says goodbye",
            category="dead_end_transfer", severity="MEDIUM",
            what_happened="The receptionist transferred the caller to its support team; the transfer reached a recording ('…test line. Goodbye.') and the call ended with the request unresolved.",
            expected="Transfers reach a person or a working queue, or the agent says it can't transfer and offers a callback.",
            why_it_matters="It's the agent's fallback for anything it can't do, so every such request silently dead-ends.",
        ))
    return out
