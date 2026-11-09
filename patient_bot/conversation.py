"""Turn-level rules that sit outside the LLM: the hold-phrase gate and the
repeated-question (loop) detector. Pure functions so they are unit tested."""

import re
from difflib import SequenceMatcher

_CLAUSES = re.compile(r"[.,!;:—–]+|\s-\s")
_FILLER = re.compile(
    r"^(?:ok|okay|sure|sure thing|alright|all right|great|perfect|got it|no problem|of course|absolutely"
    r"|certainly|mm hmm|mhm|um|uh|so|right|yes|yeah|sounds good|wonderful|noted"
    # "thanks", "thank you so much", "thanks for confirming", "thank you for waiting"
    r"|thanks?(?: you)?(?: so much| for (?:\w+ ?){1,2})?)$"
)
# A turn that ENDS in a plain wait phrase is a hold, whatever came before it:
# "Let me check for openings this weekend or after 5PM on weekdays. One moment."
_WAIT_TAIL = re.compile(
    r"^(?:(?:please|just|ok(?:ay)?|so)\s+)*(?:one moment|just a moment|one sec(?:ond)?|one minute"
    r"|bear with me|please hold|hold on|please wait)(?: please)?$"
)
_HOLD = [
    # "one moment", "just a sec", "give me a minute", "hold on", "bear with me", "please hold"
    re.compile(
        r"^(?:(?:please|just|ok(?:ay)?|so)\s+)*(?:hold on|one (?:moment|sec(?:ond)?|minute)"
        r"|just a (?:moment|sec(?:ond)?|minute)|give me (?:a|one|just a) (?:moment|sec(?:ond)?|minute)"
        r"|bear with me|wait a (?:moment|sec(?:ond)?)|please (?:hold|wait))\b"
    ),
    # "let me check ...", "I'll look that up", "I'm pulling up your chart"
    re.compile(
        r"^(?:let me|i(?:'ll| will| am|'m))\s+(?:just |going to |gonna )?"
        r"(?:double check|check|look|see|pull|search|find|take a look)\w*\b"
    ),
    # "checking the schedule now"
    re.compile(r"^(?:checking|looking|searching|pulling)\b"),
    # transfers: "transferring you now", "let me transfer you", "I'll connect you to billing"
    re.compile(
        r"^(?:(?:i'll|i will|i'm|i am|let me|please hold while i|one moment while i)\s+)?"
        r"(?:transferr?(?:ing)?|connect(?:ing)?|put(?:ting)? you through)\b"
    ),
]
MAX_HOLD_CLAUSE_WORDS = 12  # a long clause is probably carrying real content
# Announcing a transfer ends their turn: the next voice is someone new, so wait for it.
_TRANSFER_NOW = re.compile(r"\b(?:transfer(?:ring)?|connecting|putting) you (?:now|through|over)\b|\b(?:transferring|connecting) you\b", re.I)


# The patient asking to be put through: "please connect me to the support team".
_ASKS_TRANSFER = re.compile(r"\b(?:connect|transfer|put)\s+me\b", re.I)
# Right after that, their short reply is the transfer itself even when STT garbles it
# ("Transferring now. Thank you." heard as "Chest ringing now. Thank you.", call 33),
# unless it's a refusal.
MAX_TRANSFER_REPLY_WORDS = 8
_REFUSAL = re.compile(r"\b(?:can't|cannot|can not|unable|not able|sorry)\b", re.I)


def asks_transfer(text: str) -> bool:
    return bool(_ASKS_TRANSFER.search(text or ""))


def _clauses(text: str) -> list[str]:
    parts = [re.sub(r"[^a-z' ]+", " ", c.lower()).strip() for c in _CLAUSES.split(text)]
    return [re.sub(r"\s+", " ", p) for p in parts if p.strip()]


def is_hold(text: str, transfer_pending: bool = False) -> bool:
    """True when the receptionist's whole turn is "please wait" and nothing else,
    e.g. "Sure, one moment while I pull up your chart." The patient must stay
    silent then. Anything with a question or real content is not a hold.
    transfer_pending: the patient's last line asked to be transferred, so a short
    reply that isn't a refusal is the transfer happening, whatever STT made of it."""
    if not text or "?" in text:
        return False
    if _TRANSFER_NOW.search(text):  # "...I can connect you to support. Transferring you now."
        return True
    if transfer_pending and len(text.split()) <= MAX_TRANSFER_REPLY_WORDS and not _REFUSAL.search(text):
        return True
    clauses = _clauses(text)
    if clauses and _WAIT_TAIL.match(clauses[-1]):
        return True
    holds = 0
    for clause in clauses:
        # filler, or a one-word scrap: "October" left over from "Tuesday, October 27",
        # or "I'm" when their speech was cut off mid-sentence
        if _FILLER.match(clause) or len(clause.split()) == 1:
            continue
        if len(clause.split()) <= MAX_HOLD_CLAUSE_WORDS and any(p.search(clause) for p in _HOLD):
            holds += 1
            continue
        return False
    return holds > 0


_GOODBYE = re.compile(r"\b(?:bye|goodbye|take care|have a (?:good|great|nice|lovely)\b|talk (?:to you )?(?:soon|later)|adi[oó]s|hasta luego)", re.I)


def says_goodbye(text: str) -> bool:
    return bool(_GOODBYE.search(text or ""))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", text.lower())).strip()


class RepeatTracker:
    """Counts how often the receptionist asks essentially the same question."""

    SIMILAR = 0.8

    def __init__(self) -> None:
        self.questions: list[str] = []

    def add(self, text: str) -> int:
        """Record a receptionist turn; return how many times this question has now
        been asked (1 = first time). Non-questions return 0."""
        if "?" not in text:
            return 0
        q = _norm(text)
        count = 1 + sum(SequenceMatcher(None, q, prev).ratio() >= self.SIMILAR for prev in self.questions)
        self.questions.append(q)
        return count


# --- Dates for the ear ------------------------------------------------------------
# Safety net under the prompt rule: if the LLM still writes "03/04/1986", the voice
# says "March fourth, nineteen eighty-six" instead of reading digits and slashes.

_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"]
_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
         "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
        "nine": "ninth", "twelve": "twelfth", "twenty": "twentieth", "thirty": "thirtieth"}
_NUMERIC_DATE = re.compile(r"\b(0?[1-9]|1[0-2])[/-](0?[1-9]|[12]\d|3[01])[/-]((?:19|20)\d{2})\b")


def _words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")


def _ordinal(n: int) -> str:
    words = _words(n)
    head, _, last = words.rpartition("-")
    last = _ORD.get(last, last + "th")
    return f"{head}-{last}" if head else last


def _year(y: int) -> str:
    hi, lo = divmod(y, 100)
    if y == 2000:
        return "two thousand"
    if 2001 <= y <= 2009:
        return f"two thousand {_ONES[lo]}"
    if lo == 0:
        return f"{_words(hi)} hundred"
    return f"{_words(hi)} {'oh ' + _ONES[lo] if lo < 10 else _words(lo)}"


def spoken_date(text: str) -> str:
    """Rewrite numeric US dates (MM/DD/YYYY) as spoken words."""
    return _NUMERIC_DATE.sub(lambda m: f"{_MONTHS[int(m[1]) - 1]} {_ordinal(int(m[2]))}, {_year(int(m[3]))}", text)


# The LLM occasionally writes its tool call as text ("functions.end_call({...})")
# instead of calling the tool. It must never be spoken, and it still means "hang up".
_TOOL_TEXT = re.compile(r"\bfunctions\.|\bend_call\s*\(", re.I)


def tool_text_start(text: str) -> int:
    """Index where a written-out tool call begins, or -1."""
    m = _TOOL_TEXT.search(text or "")
    return m.start() if m else -1


def strip_tool_text(text: str) -> str:
    i = tool_text_start(text)
    return text if i < 0 else text[:i].rstrip()


async def speak_dates(chunks):
    """TTS text transform for AgentSession(tts_text_transforms=...): numeric dates
    become words, and a written-out tool call is cut so it is never spoken. Text
    arrives in streamed pieces, so the trailing partial word is held back."""
    pending, muted = "", False
    async for chunk in chunks:
        if not isinstance(chunk, str):  # control items pass through untouched
            if pending and not muted:
                yield spoken_date(pending)
            pending = ""
            yield chunk
            continue
        if muted:
            continue
        pending += chunk
        if (i := tool_text_start(pending)) >= 0:
            if pending[:i].strip():
                yield spoken_date(pending[:i])
            pending, muted = "", True
            continue
        cut = max(pending.rfind(" "), pending.rfind("\n"))
        if cut >= 0:
            yield spoken_date(pending[: cut + 1])
            pending = pending[cut + 1:]
    if pending and not muted:
        yield spoken_date(pending)


_REQUEST = re.compile(r"\?|\b(?:please|can you|could you|would you|book|schedule|cancel|send|confirm|check)\b", re.I)


def awaits_answer(text: str) -> bool:
    """The patient just asked for something, so hanging up now would cut off the
    answer (seen in a dry run: "Yes, please book that for Thursday." + end_call)."""
    return bool(_REQUEST.search(text or ""))
