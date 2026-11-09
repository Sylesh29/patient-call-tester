"""LiveKit agent that phones the receptionist agent and plays a patient.

Pipeline mode, three separate components: Deepgram STT -> OpenAI LLM -> Cartesia TTS.
Started as a worker by run.py:  python -m patient_bot.agent dev --no-reload
"""

import asyncio
import contextlib
import json
import logging
import shutil
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path

from livekit import api, rtc
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    JobProcess,
    RunContext,
    StopResponse,
    TurnHandlingOptions,
    cli,
    function_tool,
    get_job_context,
    inference,
    llm,
    room_io,
)
from livekit.plugins import cartesia, deepgram, openai, silero

from patient_bot import config, conversation, persona, scenarios, telephony
from patient_bot.transcript import CallLog

log = logging.getLogger("patient_bot.agent")

RECEPTIONIST_ID = "receptionist"

STT_MODEL = "nova-3"
LLM_MODEL = "gpt-4.1-mini"
TTS_MODEL = "sonic-3.5"

NO_GREETING_TIMEOUT = 8.0  # they speak first; silence this long = voicemail / dead line
SILENCE_TIMEOUT = 12.0  # nobody speaking this long: ask once if they're there, then hang up
WRAP_UP_AT = 195.0  # ask the patient to wrap up politely
HARD_MAX = 240.0  # hang up no matter what
GOODBYE_FLUSH = 0.8  # let the last audio cross the phone line before sending BYE
LONG_PAUSE_S = 7.0  # long_pause behavior: silence before answering
BARGE_IN_AFTER = 2.5  # barge_in behavior: cut in this far into a receptionist utterance

# Patient by design: the receptionist pauses mid-sentence and while running tools.
ENDPOINTING = {"mode": "fixed", "min_delay": 0.7, "max_delay": 3.0}
# Their greeting has a ~1 s pause inside it ("Thanks for calling X, <pause> part of Y.
# How may I help?"); batch 2 talked into it 5/5. Wait longer until we've replied once.
OPENING_ENDPOINTING = {"mode": "fixed", "min_delay": 1.6, "max_delay": 4.0}
# Always boosted in live STT: "transferring you now" was heard as "try to ring you now",
# which let the patient talk into a transfer (call 10).
ALWAYS_KEYTERMS = ["transferring", "one moment"]
FALLBACK_GOODBYE = "Okay, thanks. Bye!"
GOODBYE_GUARD_TIMEOUT = 5.0  # never let the fallback goodbye block the hangup

# One-turn notes added to the LLM context by code (never shown to the receptionist).
REPHRASE_NOTE = (
    "They've now asked this same question three times. Answer it once more, slower and in a "
    "different way, for example by spelling it out or saying it in short pieces."
)
GIVE_UP_NOTE = (
    "They keep asking the same thing even though you've answered. Politely say you'll call back "
    "later, say goodbye, and call end_call."
)
CHANGE_MIND_NOTE = (
    "Right now, change your mind about your request as described in what you know. "
    "Start naturally, like 'Actually, wait, sorry...'."
)
BARGE_IN_NOTE = (
    "Cut in right now while they're still talking, like a slightly impatient caller: start with "
    "'Sorry, sorry to cut in,' and ask your most pressing question about your goal in one short sentence."
)
STILL_THERE_NOTE = "It's gone quiet on the line for a while. Say only: 'Hello? Are you still there?'"


async def hang_up() -> None:
    ctx = get_job_context(required=False)
    if ctx is None:  # dry run: no phone call to end
        return
    await asyncio.sleep(GOODBYE_FLUSH)
    try:
        await ctx.delete_room()
    except Exception as e:  # room may already be gone if they hung up first
        log.info("delete_room: %s", e)


class Patient(Agent):
    """The patient brain plus the turn rules that must not be left to the LLM."""

    def __init__(
        self,
        scenario: scenarios.Scenario,
        caller_id: str,
        emit: Callable[..., None],
        set_end_reason: Callable[[str], None],
        live_audio: bool = True,
    ):
        super().__init__(instructions=persona.build_instructions(scenario, caller_id))
        self.scenario = scenario
        self.emit = emit  # emit(kind, **data) -> events.jsonl (or stdout in dry run)
        self.set_end_reason = set_end_reason
        self.live_audio = live_audio
        self.receptionist_turns = 0
        self.repeats = conversation.RepeatTracker()
        self.silent_spells = 0
        self.did_long_pause = False
        self.did_barge_in = False
        self.opened = False  # True once we've answered their greeting
        self.deferred_hangups = 0  # end_call calls ignored because we were mid-request
        self.transfer_request_used = ""  # our "connect me" line that already silenced one reply
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @function_tool
    async def end_call(self, ctx: RunContext, reason: str) -> None:
        """Hang up the phone. Only call this after you have said goodbye out loud.

        Args:
            reason: a few words on why the call is ending, e.g. "got the office hours".
        """
        self.set_end_reason(f"patient_ended: {reason}")
        await ctx.wait_for_playout()
        # Guard: a real caller never hangs up mid-thought. If the LLM called end_call
        # without saying goodbye in this turn, say a short one before hanging up.
        spoken = " ".join(
            item.text_content or ""
            for item in ctx.speech_handle.chat_items
            if getattr(item, "type", None) == "message" and item.role == "assistant"
        )
        if not conversation.says_goodbye(spoken) and conversation.awaits_answer(spoken):
            # "Yes, please book that for Thursday." + end_call: they haven't answered
            # yet. Stay on the line; the LLM ends the call later, after a goodbye.
            self.emit("end_call_deferred", spoken=spoken)
            self.deferred_hangups += 1
            return
        if not conversation.says_goodbye(spoken) and not conversation.says_goodbye(self._last_patient_line()):
            self.emit("goodbye_guard", spoken=spoken)
            handle = self.session.say(FALLBACK_GOODBYE)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(handle.wait_for_playout(), GOODBYE_GUARD_TIMEOUT)
        await hang_up()

    def turn_rules(self, text: str) -> tuple[bool, list[str]]:
        """Decide, for one finished receptionist turn, whether the patient stays silent
        and which one-turn notes the LLM gets. Shared by real calls and the dry run."""
        self.receptionist_turns += 1

        # "One moment, let me check..." -> a real caller waits silently. Right after we
        # asked to be put through, their short reply is the transfer even if STT
        # garbled it (call 33); that applies once per request.
        last = self._last_patient_line()
        transfer_pending = conversation.asks_transfer(last) and last != self.transfer_request_used
        if conversation.is_hold(text, transfer_pending=transfer_pending):
            if transfer_pending:
                self.transfer_request_used = last
            self.emit("hold_gate", text=text)
            return True, []

        notes = []
        times = self.repeats.add(text)
        if times == 3:
            self.emit("loop_detected", count=times, text=text)
            notes.append(REPHRASE_NOTE)
        elif times >= 4:
            self.emit("loop_detected", count=times, text=text)
            self.set_end_reason("loop_detected")
            notes.append(GIVE_UP_NOTE)

        b = self.scenario.behaviors
        if b.change_mind_at_turn and self.receptionist_turns == b.change_mind_at_turn:
            self.emit("behavior", name="change_mind")
            notes.append(CHANGE_MIND_NOTE)

        if b.long_pause and not self.did_long_pause and "?" in text and self.receptionist_turns >= 3:
            self.did_long_pause = True
            self.emit("behavior", name="long_pause")
            if self.live_audio:
                self._spawn(self._long_pause(self.receptionist_turns))
                return True, []
        self._end_opening()
        return False, notes

    def _last_patient_line(self) -> str:
        """What the patient said last, e.g. a goodbye in the turn before end_call."""
        for item in reversed(self.chat_ctx.items):
            if getattr(item, "type", None) == "message" and item.role == "assistant" and item.text_content:
                return item.text_content
        return ""

    def _end_opening(self) -> None:
        """After our first reply, drop the extra greeting patience back to normal."""
        if self.opened:
            return
        self.opened = True
        self.emit("opening_done")
        with contextlib.suppress(RuntimeError):  # no running session (unit tests)
            self.session.update_options(endpointing_opts=ENDPOINTING)

    async def on_user_turn_completed(self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage) -> None:
        """Runs after each finished receptionist turn, before the patient replies."""
        silent, notes = self.turn_rules(new_message.text_content or "")
        if silent:
            raise StopResponse()
        for note in notes:  # turn_ctx is this reply's context only; notes don't persist
            turn_ctx.add_message(role="system", content=note)

    async def _long_pause(self, turn: int) -> None:
        handle = self.session.say("Um, hang on one second.")
        await handle.wait_for_playout()
        await asyncio.sleep(LONG_PAUSE_S)
        if self.receptionist_turns == turn:  # they didn't jump in meanwhile
            self.session.generate_reply()

    def on_receptionist_state(self, state: str) -> None:
        """Hooked to user_state_changed: silence watchdog and the barge-in behavior."""
        if state == "speaking":
            self.silent_spells = 0
            if self.scenario.behaviors.barge_in and not self.did_barge_in and self.receptionist_turns >= 2:
                self._spawn(self._barge_in(self.receptionist_turns))
        elif state == "away":  # neither side has spoken for SILENCE_TIMEOUT
            self.silent_spells += 1
            self.emit("silence", count=self.silent_spells)
            if self.silent_spells == 1:
                self.session.generate_reply(instructions=STILL_THERE_NOTE)
            else:
                self.set_end_reason("silence_timeout")
                self._spawn(hang_up())

    async def _barge_in(self, turn: int) -> None:
        await asyncio.sleep(BARGE_IN_AFTER)
        if self.session.user_state == "speaking" and self.receptionist_turns == turn and not self.did_barge_in:
            self.did_barge_in = True
            self.emit("behavior", name="barge_in")
            self.session.generate_reply(instructions=BARGE_IN_NOTE, allow_interruptions=False)


def tts_options(scenario: scenarios.Scenario) -> dict:
    """Cartesia pronounces text in the language it is told, so a Spanish-speaking
    persona gets a Spanish voice for the whole call (her English then sounds
    accented, which fits the persona) instead of Spanish read with English phonetics."""
    opts = {"model": TTS_MODEL, "language": scenario.behaviors.language_switch or "en"}
    if scenario.persona.voice_id:
        opts["voice"] = scenario.persona.voice_id
    return opts


def stt_keyterms(scenario: scenarios.Scenario) -> list[str]:
    terms = scenario.keyterms or [scenario.persona.name]
    return terms + [t for t in ALWAYS_KEYTERMS if t not in terms]


def build_session(scenario: scenarios.Scenario, vad) -> AgentSession:
    return AgentSession(
        stt=deepgram.STT(
            model=STT_MODEL,
            language="multi" if scenario.behaviors.language_switch else "en-US",
            keyterm=stt_keyterms(scenario),
        ),
        llm=openai.LLM(model=LLM_MODEL, temperature=0.7, max_completion_tokens=120),
        tts=cartesia.TTS(**tts_options(scenario)),
        vad=vad,
        user_away_timeout=SILENCE_TIMEOUT,
        tts_text_transforms=["filter_markdown", "filter_emoji", conversation.speak_dates],
        turn_handling=TurnHandlingOptions(
            turn_detection=inference.TurnDetector(),
            endpointing=OPENING_ENDPOINTING,  # switched to ENDPOINTING after our first reply
            # Their backchannels ("mm-hm", "okay") must not cut us off.
            interruption={
                "mode": "adaptive",
                "min_duration": 0.6,
                "min_words": 2,
                "resume_false_interruption": True,
            },
            preemptive_generation={"enabled": True},
        ),
    )


def wire_events(session: AgentSession, call_log: CallLog, patient: Patient, heard_greeting: asyncio.Event) -> None:
    @session.on("conversation_item_added")
    def _item(ev):
        msg = ev.item
        if getattr(msg, "type", None) == "message":
            text = msg.text_content or ""
            call_log.item(msg.role, conversation.strip_tool_text(text), msg.created_at, msg.interrupted)
            if msg.role == "assistant" and conversation.tool_text_start(text) >= 0:
                # the LLM wrote its tool call as text; the TTS filter kept it silent
                call_log.event("tool_text_glitch", text=text[-120:])
                call_log.end_reason("patient_ended: (end_call written as text)")
                asyncio.create_task(hang_up())

    @session.on("user_state_changed")
    def _user_state(ev):
        if ev.new_state == "speaking":
            heard_greeting.set()
        call_log.event("receptionist_state", ts=ev.created_at, state=ev.new_state)
        patient.on_receptionist_state(ev.new_state)

    @session.on("agent_state_changed")
    def _agent_state(ev):
        call_log.event("patient_state", ts=ev.created_at, state=ev.new_state)

    @session.on("user_input_transcribed")
    def _stt(ev):
        if ev.is_final:
            call_log.event("stt_final", ts=ev.created_at, text=ev.transcript)

    @session.on("metrics_collected")
    def _metrics(ev):
        call_log.event("metrics", data=ev.metrics.model_dump(mode="json"))


async def call_guards(session: AgentSession, call_log: CallLog, heard_greeting: asyncio.Event) -> None:
    """Guards that live outside the LLM: no greeting, polite wrap-up, hard cap."""
    try:
        await asyncio.wait_for(heard_greeting.wait(), NO_GREETING_TIMEOUT)
    except asyncio.TimeoutError:
        call_log.end_reason("no_greeting")
        await hang_up()
        return

    await asyncio.sleep(WRAP_UP_AT - NO_GREETING_TIMEOUT)
    for _ in range(25):  # don't talk over them: wait up to 5 s for a gap
        if session.user_state != "speaking":
            break
        await asyncio.sleep(0.2)
    call_log.event("wrap_up")
    session.generate_reply(
        instructions="You have to go now. In one short sentence, politely wrap up and say goodbye, then call end_call."
    )

    await asyncio.sleep(HARD_MAX - WRAP_UP_AT)
    call_log.end_reason("hard_max_duration")
    await hang_up()


def versions() -> dict[str, str]:
    pkgs = ["livekit-agents", "livekit", "livekit-api", "livekit-plugins-deepgram", "livekit-plugins-openai", "livekit-plugins-cartesia", "livekit-plugins-silero"]
    return {p: version(p) for p in pkgs}


def prewarm(proc: JobProcess) -> None:
    proc.userdata["vad"] = silero.VAD.load()


server = AgentServer(setup_fnc=prewarm)


@server.rtc_session(agent_name=config.AGENT_NAME)
async def entrypoint(ctx: JobContext) -> None:
    meta = json.loads(ctx.job.metadata or "{}")
    scenario = scenarios.load(meta["scenario_id"])
    to_number = telephony.assert_allowed(telephony.TARGET_NUMBER)
    caller_id = telephony.normalize(config.env("CALLER_ID"))

    call_log = CallLog(
        config.ROOT / Path(meta["call_dir"]),
        {
            "scenario_id": scenario.id,
            "persona": scenario.persona.name,
            "room": ctx.room.name,
            "to": to_number,
            "caller_id": caller_id,
            "models": {"stt": f"deepgram/{STT_MODEL}", "llm": f"openai/{LLM_MODEL}", "tts": f"cartesia/{TTS_MODEL}"},
            "versions": versions(),
        },
    )

    live: dict = {}  # session and guard task, once the call is answered

    async def _finish(reason: str = "") -> None:
        """Runs after the SDK has finalized its session recording and before it deletes
        its temp dir, so the local stereo OGG can be saved. meta.json goes last."""
        call_log.end_reason(f"shutdown: {reason}" if reason else "shutdown")
        if guards := live.get("guards"):
            guards.cancel()
        if session := live.get("session"):
            await session.aclose()  # idempotent; flushes the recorder
            save_local_recording(ctx.session_directory / "audio.ogg", call_log)
        call_log.finish()

    ctx.add_shutdown_callback(_finish)

    await ctx.connect()
    try:
        await telephony.dial(
            ctx.api,
            room_name=ctx.room.name,
            to_number=to_number,
            trunk_id=config.env("LIVEKIT_SIP_OUTBOUND_TRUNK_ID"),
            caller_id=caller_id,
            identity=RECEPTIONIST_ID,
        )
    except api.SipCallError as e:
        log.warning("dial failed: %s %s", e.sip_status_code, e.sip_status)
        call_log.finish(end_reason=telephony.describe_sip_error(e), sip_status=f"{e.sip_status_code} {e.sip_status}")
        ctx.shutdown(reason="dial failed")
        return

    participant = await ctx.wait_for_participant(identity=RECEPTIONIST_ID)
    call_log.answered(dict(participant.attributes))
    call_log.meta["sip_status"] = "200 OK"

    @ctx.room.on("participant_disconnected")
    def _gone(p: rtc.RemoteParticipant):
        if p.identity == RECEPTIONIST_ID:
            call_log.end_reason(f"receptionist_disconnected: {rtc.DisconnectReason.Name(p.disconnect_reason)}")

    heard_greeting = asyncio.Event()
    patient = Patient(scenario, caller_id, emit=call_log.event, set_end_reason=call_log.end_reason)
    session = build_session(scenario, ctx.proc.userdata["vad"])
    wire_events(session, call_log, patient, heard_greeting)

    @session.on("close")
    def _closed(ev):
        call_log.end_reason(f"session_closed: {ev.reason}")
        ctx.shutdown(reason="session closed")

    live["session"] = session
    # The SDK's recorder (record=True by default) starts its timeline here; noting the
    # offset from answer lets the local OGG line up with the answer-relative timeline.
    call_log.meta["local_recording_offset_s"] = call_log.rel()
    await session.start(
        agent=patient,
        room=ctx.room,
        room_options=room_io.RoomOptions(participant_identity=RECEPTIONIST_ID, delete_room_on_close=True),
        record=True,
    )
    # Outbound call: the receptionist speaks first, so no greeting from us here.
    live["guards"] = asyncio.create_task(call_guards(session, call_log, heard_greeting))


def save_local_recording(src: Path, call_log: CallLog) -> None:
    """Fallback recording: the SDK's stereo OGG (ch0 = receptionist as received,
    ch1 = patient as played). Primary recording is the carrier's, fetched by run.py."""
    if src.exists() and src.stat().st_size > 0:
        shutil.copyfile(src, call_log.dir / "recording_local.ogg")
        call_log.meta["local_recording"] = "recording_local.ogg"
    else:
        log.warning("no local session recording at %s", src)


if __name__ == "__main__":
    cli.run_app(server)
