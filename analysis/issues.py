"""Turn the raw, quote-verified candidates into a reviewable list of ISSUES.

The same receptionist bug shows up in many calls, and per-turn latency flags
swamp everything else. So:
  - an LLM groups the qualitative candidates into distinct issues; code then
    checks the grouping (every candidate accounted for once, no invented ids)
  - computed slow replies collapse into one latency issue (worst examples)
  - computed overlaps go to an appendix with a caveat (some were caused by our
    own bot speaking into holds before I-17)
  - reviewer notes from analysis/notes.yaml are attached to matching occurrences
Candidates matched by a deterministic pattern check ("pattern": True) form fixed
issues by title; the LLM sees one entry per fixed issue and may attach related
findings to it, but can't split or drop its members.
The grouping is cached in analysis/issues.json, keyed by the candidate set.
"""

import hashlib
import json
import re
from pathlib import Path

import yaml

SEVERITY_ORDER = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
GROUP_MODEL_PROMPT = """You get candidate findings about ONE AI medical receptionist, collected across many test calls. Group them into distinct underlying ISSUES: the same root behavior seen in different calls (or several times in one call) is ONE issue. Do not merge different behaviors just because they share a category. For each issue give a short, specific, neutral title describing what the receptionist does wrong, a severity (HIGH: could harm a patient, wrong action, PHI/identity failure, false completion; MEDIUM: task fails or patient misled; LOW: UX problem), a category, a 1-2 sentence summary, and the member candidate ids. Every candidate id must appear in exactly one issue. Ids starting with "pattern:" are issues already counted in code: keep each as its own issue (reuse its title) and add to it only candidates describing the same behavior."""

GROUP_SCHEMA = {
    "name": "issues",
    "strict": True,
    "schema": {
        "type": "object", "additionalProperties": False, "required": ["issues"],
        "properties": {"issues": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["title", "severity", "category", "summary", "member_ids"],
            "properties": {
                "title": {"type": "string"},
                "severity": {"type": "string", "enum": ["HIGH", "MEDIUM", "LOW"]},
                "category": {"type": "string"},
                "summary": {"type": "string"},
                "member_ids": {"type": "array", "items": {"type": "string"}},
            },
        }}},
    },
}


def _key(c: dict) -> str:
    return f"{c['call']}|{c['verification'].get('at') or c['timestamp']}|{c['title']}"


def _cid(c: dict) -> str:
    return hashlib.sha1(_key(c).encode()).hexdigest()[:8]


def group(client, model: str, candidates: list[dict], cache: Path, regroup: bool = False) -> list[dict]:
    """Returns issues: {title, severity, category, summary, members: [candidate]}."""
    pinned: dict[str, list[dict]] = {}
    for c in candidates:
        if c.get("pattern"):
            pinned.setdefault("pattern:" + hashlib.sha1(c["title"].encode()).hexdigest()[:6], []).append(c)
    by_id = {_cid(c): c for c in candidates if not c.get("pattern")}
    by_id.update({pid: members[0] for pid, members in pinned.items()})
    fingerprint = hashlib.sha1("\n".join(sorted(by_id)).encode()).hexdigest()
    raw = None
    if cache.exists() and not regroup:
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("fingerprint") == fingerprint:
            raw = cached["issues"]
    if raw is None:
        listing = [{"id": cid, "call": ", ".join(m["call"][:2] for m in pinned[cid]) if cid in pinned else c["call"],
                    "severity": c["severity"], "category": c["category"],
                    "title": c["title"], "what_happened": c["what_happened"][:300]} for cid, c in by_id.items()]
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": GROUP_MODEL_PROMPT}, {"role": "user", "content": json.dumps(listing, indent=1)}],
            response_format={"type": "json_schema", "json_schema": GROUP_SCHEMA},
        )
        raw = json.loads(resp.choices[0].message.content)["issues"]
        cache.write_text(json.dumps({"fingerprint": fingerprint, "issues": raw}, indent=1), encoding="utf-8")

    issues, seen = [], set()
    for i in raw:  # validate: drop unknown ids, keep each candidate once
        ids = [m for m in i["member_ids"] if m in by_id and m not in seen]
        seen.update(ids)
        pins = [m for m in ids if m in pinned]
        members = [x for m in ids for x in pinned.get(m, [by_id[m]])]
        if members:
            head = by_id[pins[0]] if pins else None  # a pinned issue keeps its code-given title and severity
            issues.append({"title": head["title"] if head else i["title"],
                           "severity": min((head["severity"], i["severity"]), key=SEVERITY_ORDER.get) if head else i["severity"],
                           "category": head["category"] if head else i["category"],
                           "summary": i["summary"], "members": members})
    for cid, c in by_id.items():  # anything the grouping forgot stays as its own issue
        if cid not in seen:
            issues.append({"title": c["title"], "severity": c["severity"], "category": c["category"],
                           "summary": c["what_happened"], "members": pinned.get(cid, [c])})
    for i in issues:
        i["members"].sort(key=lambda c: (c["call"], c["verification"].get("at") or c["timestamp"]))
    issues.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], -len({m["call"] for m in i["members"]}), i["title"]))
    return issues


def latency_issue(slow: list[dict], stats: dict) -> dict | None:
    if not slow:
        return None
    def secs(c: dict) -> float:  # "took 8.1 s to respond" / "8.1 s of dead air ..."
        return float(re.search(r"(\d+(?:\.\d+)?) s\b", c["title"])[1])

    worst = sorted(slow, key=lambda c: -secs(c))[:8]
    return {
        "title": f"Slow replies and dead air: {len(slow)} gaps over 3 s (worst {secs(worst[0]):.1f} s)",
        "severity": "LOW", "category": "dead_air",
        "summary": (f"Across {stats['responses']} measured receptionist responses: p50 {stats['p50_s']} s, p90 {stats['p90_s']} s, "
                    f"max {stats['max_s']} s. Gaps are measured on the carrier recording (end of patient speech to start of "
                    f"receptionist speech). Worst examples below; all are in analysis/cross_call.json."),
        "members": worst,
    }


def load_notes(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or [] if path.exists() else []


def notes_for(c: dict, notes: list[dict]) -> list[str]:
    return [n["note"] for n in notes if n["call"] == c["call"] and n["title_contains"].lower() in c["title"].lower()]


def render(issues: list[dict], overlaps: list[dict], cross: dict, dropped: list[dict], notes: list[dict], n_calls: int, n_raw: int) -> str:
    counts = {s: sum(1 for i in issues if i["severity"] == s) for s in SEVERITY_ORDER}
    out = [
        "# Candidate findings (for review)",
        "",
        "Generated by `analysis/analyze.py` from the audio-verified transcripts. **Nothing here is a confirmed bug.**",
        "For each issue: listen to the recording at the listed timestamps (`transcript.txt` and `recording.mp3` share one timeline),",
        "tick confirm or reject, and add notes. Only confirmed issues go into BUG_REPORT.md.",
        "",
        f"Calls analyzed: {n_calls}    Issues: {len(issues)} (HIGH {counts['HIGH']}, MEDIUM {counts['MEDIUM']}, LOW {counts['LOW']}), "
        f"grouped from {n_raw} raw candidates    Dropped by the quote check: {len(dropped)}",
        "",
        "| ID | severity | issue | seen in |",
        "|---|---|---|---|",
    ]
    for n, i in enumerate(issues, 1):
        calls = sorted({m["call"][:2] for m in i["members"]})
        out.append(f"| I{n:02d} | {i['severity']} | {i['title']} | {len(calls)} call(s): {', '.join(calls)} |")
    out.append("")
    for n, i in enumerate(issues, 1):
        calls = sorted({m["call"] for m in i["members"]})
        out += [f"### I{n:02d}: {i['title']}",
                f"Severity: {i['severity']}    Category: {i['category']}    Seen in {len(calls)} call(s)", "",
                i["summary"], "", "Occurrences:"]
        for m in i["members"]:
            v = m["verification"]
            at = v.get("at") or m["timestamp"]
            out.append(f"- `calls/{m['call']}` at **{at}**: \"{v.get('line_text', m['quote'])}\"")
            out.append(f"  - {m['what_happened']}")
            out.append(f"  - source: {m.get('source')}, confidence {m.get('confidence', '-')}, quote check {v['status']}")
            for note in notes_for(m, notes):
                out.append(f"  - **Reviewer note (Claude):** {note}")
        first = i["members"][0]
        out += ["", f"Expected: {first.get('expected', '')}", f"Why it matters: {first.get('why_it_matters', '')}", "",
                "- [ ] confirm   - [ ] reject   notes:", ""]

    out += ["## Appendix A: overlapping speech (computed, needs care)", "",
            "These are moments where the receptionist started speaking before the patient finished. Some were caused by our own bot "
            "speaking into the receptionist's hold pauses before the I-17 fix (calls 17 to 20), so treat them as leads, not findings.", ""]
    out += [f"- `calls/{c['call']}` at {c['verification'].get('at')}: \"{c['verification'].get('line_text', c['quote'])[:120]}\"" for c in overlaps] or ["- none"]
    out += ["", "## Appendix B: facts compared across calls", ""]
    if cross["facts_table"]:
        out += ["| fact | value | calls |", "|---|---|---|"]
        out += [f"| {r['key']} | {r['value']} | {', '.join(r['calls'])} |" for r in cross["facts_table"]]
    else:
        out.append("No comparable facts extracted.")
    out += ["", "## Appendix C: dropped because the quote was not found in the transcript", ""]
    out += [f"- {d['call']} @ {d['timestamp']}: {d['title']} ({d['verification']['status']}, best match "
            f"{d['verification'].get('similarity')}) quote: \"{d['quote']}\"" for d in dropped] or ["- none"]
    return "\n".join(out) + "\n"
