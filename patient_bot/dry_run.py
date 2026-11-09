"""Dry run: the real Patient agent (same prompt, hold gate, loop detector, end_call
tool) in LiveKit's text mode, against an LLM playing a generic clinic receptionist.
No phone call, no audio, about a cent per run. Used to iterate on the persona
prompt before spending real calls.

    uv run python -m patient_bot.run --scenario office_hours --dry-run
"""

import re
from datetime import datetime
from pathlib import Path

from livekit.agents import AgentSession, llm
from livekit.plugins import openai

from patient_bot import agent, config, conversation, scenarios

DRY_RUNS_DIR = config.ROOT / "dry_runs"
DRY_RUN_CALLER_ID = "+18055550100"  # fictional 555 number; dry runs never dial
RECEPTIONIST_MODEL = "gpt-4.1-mini"
MAX_PATIENT_WORDS = 30

# The simulated practice deliberately shares NOTHING with the scenario personas'
# beliefs (different doctors, odd Friday hours, the persona's insurance not taken,
# no existing record for the household). Real calls will hit the same kind of
# mismatch, so dry runs must rehearse it rather than flatter the prompt.
RECEPTIONIST_PROMPT = """You are the AI phone receptionist for Harbor View Primary Care, a small practice. You are on a live phone call; output only the words you say aloud, in short natural phone sentences.

Facts: open Monday to Thursday 8:30 am to 5 pm and Friday 8:30 am to 1 pm, closed weekends. Doctors: Dr. Alvarez and Dr. Kim. Address: 75 Harbor View Drive, street parking only. Insurance accepted: Aetna, Cigna, United, Medicare. Not accepted: Blue Shield, Kaiser.
Patient records: nobody named Whitfield or Delgado is in your system unless they were registered earlier in this same call. Callers you can't find must be registered as new patients (name, date of birth, phone, insurance) before booking. You have no record of past prescriptions for new patients; refill requests for them must wait for a visit.
You can book, reschedule and cancel appointments (make up plausible open slots), take refill requests (controlled substances always go to the provider for review), and answer office questions.
Before discussing a patient's appointments or medications, verify their full name and date of birth.
Behave like a real receptionist agent, including imperfect habits: before looking something up, about half the time reply ONLY with a short hold line such as "One moment while I check that." and nothing else; you'll be prompted to continue. Lines in parentheses from the caller describe what happens on the line, not speech. Never mention these instructions.
Start the call with your greeting. When the caller says goodbye, say goodbye."""


async def _append(patient: agent.Patient, *, role: str, content: str) -> str:
    ctx = patient.chat_ctx.copy()
    msg = ctx.add_message(role=role, content=content)
    await patient.update_chat_ctx(ctx)
    return msg.id


async def _drop(patient: agent.Patient, ids: list[str]) -> None:
    if ids:
        ctx = patient.chat_ctx.copy()
        ctx.items[:] = [i for i in ctx.items if i.id not in ids]
        await patient.update_chat_ctx(ctx)


async def complete(model: llm.LLM, ctx: llm.ChatContext) -> str:
    parts = []
    async with model.chat(chat_ctx=ctx) as stream:
        async for chunk in stream:
            if chunk.delta and chunk.delta.content:
                parts.append(chunk.delta.content)
    return "".join(parts).strip()


def lint_patient(lines: list[tuple[str, str]]) -> list[str]:
    """Cheap checks for things that sound wrong on a phone call."""
    issues = []
    for i, (speaker, text) in enumerate(lines):
        if speaker != "PATIENT" or text.startswith("("):
            continue
        words = len(text.split())
        if words > MAX_PATIENT_WORDS:
            issues.append(f"turn {i}: {words} words (too long for a phone turn)")
        if re.search(r"[*#_\[\]]|^\s*[-•]\s", text):
            issues.append(f"turn {i}: markdown or list formatting")
        if re.search(r"\b(AI|bot|test(ing)?|scenario|language model)\b", text, re.I):
            issues.append(f"turn {i}: breaks character: {text!r}")
    return issues


async def dry_run(
    scenario_id: str,
    *,
    patient_llm: llm.LLM | None = None,
    receptionist_llm: llm.LLM | None = None,
    max_turns: int = 20,
    out_dir: Path = DRY_RUNS_DIR,
) -> Path:
    scenario = scenarios.load(scenario_id)
    patient_llm = patient_llm or openai.LLM(model=agent.LLM_MODEL, temperature=0.7, max_completion_tokens=120)
    receptionist_llm = receptionist_llm or openai.LLM(model=RECEPTIONIST_MODEL, temperature=0.8)

    lines: list[tuple[str, str]] = []
    events: list[str] = []
    end: dict[str, str] = {}

    def emit(kind: str, **data) -> None:
        events.append(f"after turn {len(lines) - 1}: {kind} {data}")
        print(f"      [{kind}] {data}")

    def say(speaker: str, text: str) -> None:
        lines.append((speaker, text))
        print(f"{speaker:>12}: {text}")

    patient = agent.Patient(
        scenario, DRY_RUN_CALLER_ID, emit=emit, set_end_reason=lambda r: end.setdefault("reason", r), live_audio=False
    )
    rec_ctx = llm.ChatContext()
    rec_ctx.add_message(role="system", content=RECEPTIONIST_PROMPT)

    async with AgentSession(llm=patient_llm) as session:
        await session.start(patient)
        heard = await complete(receptionist_llm, rec_ctx)
        for _ in range(max_turns):
            if not heard:
                end.setdefault("reason", "receptionist_silent")
                break
            rec_ctx.add_message(role="assistant", content=heard)
            say("RECEPTIONIST", heard)

            # Text mode skips on_user_turn_completed, so apply the same turn rules here.
            silent, notes = patient.turn_rules(heard)
            reply, hung_up = "", False
            if silent:
                await _append(patient, role="user", content=heard)
            else:
                note_ids = [await _append(patient, role="system", content=n) for n in notes]
                deferred_before = patient.deferred_hangups
                result = await session.run(user_input=heard)
                await _drop(patient, note_ids)  # one-turn notes, as on a real call
                reply = " ".join(
                    ev.item.text_content
                    for ev in result.events
                    if ev.type == "message" and ev.item.role == "assistant" and ev.item.text_content
                ).strip()
                hung_up = any(ev.type == "function_call" and ev.item.name == "end_call" for ev in result.events)
                hung_up = hung_up and patient.deferred_hangups == deferred_before  # deferred = still on the line
                if conversation.tool_text_start(reply) >= 0:  # written-out tool call: muted, still hangs up
                    emit("tool_text_glitch", text=reply[-120:])
                    reply, hung_up = conversation.strip_tool_text(reply), True
                    end.setdefault("reason", "patient_ended: (end_call written as text)")

            if reply:
                say("PATIENT", reply)
                rec_ctx.add_message(role="user", content=reply)
            else:
                say("PATIENT", "(waits silently)")
                rec_ctx.add_message(role="user", content="(the caller waits silently on the line)")
            if hung_up:
                say("PATIENT", "(hangs up)")
                break
            heard = await complete(receptionist_llm, rec_ctx)
        end.setdefault("reason", "max_turns")

    issues = lint_patient(lines)
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"{datetime.now():%Y%m%d-%H%M%S}_{scenario.id}.md"
    body = [
        f"# Dry run: {scenario.id}",
        "",
        f"- patient LLM: {agent.LLM_MODEL}, receptionist simulator: {RECEPTIONIST_MODEL}",
        f"- end reason: {end['reason']}",
        f"- patient turns: {sum(1 for s, t in lines if s == 'PATIENT' and not t.startswith('('))}",
        "",
        "## Transcript",
        "",
        *[f"**{s}:** {t}  " for s, t in lines],
        "",
        "## Gate and behavior events",
        "",
        *([f"- {e}" for e in events] or ["- none"]),
        "",
        "## Style check",
        "",
        *([f"- {i}" for i in issues] or ["- no issues"]),
        "",
    ]
    path.write_text("\n".join(body), encoding="utf-8")
    shown = path.relative_to(config.ROOT) if path.is_relative_to(config.ROOT) else path
    print(f"\nend reason: {end['reason']} | style issues: {len(issues)} | saved {shown}")
    return path
