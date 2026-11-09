"""The target's company name must never land in the repo. Test strings are
assembled from fragments so this file doesn't contain them either."""

import json

from patient_bot import recording
from patient_bot.transcript import redact_call_dir, redact_text

NAME = "Ac" + "me " + "Hea" + "lth"
ACRONYM = "A" + "H" + "A" + "I"


def test_spoken_forms_are_redacted():
    for text in [f"part of {NAME} AI.", f"the {NAME} A I test line", f"{NAME.upper()} AI", f"{NAME.replace(' ', '')}AI",
                 f"call {ACRONYM} now", f"{ACRONYM.lower()} test", "A.H.A.I"]:
        out = redact_text(text)
        assert "[company]" in out, text
        assert "acme" not in out.lower() and ACRONYM.lower() not in out.lower().replace(".", ""), out


def test_ordinary_words_survive():
    for text in ["Good morning, how can I help?", "page a nurse", "pretty busy today", "[practice]"]:
        assert redact_text(text) == text


def test_redact_call_dir_rewrites_text_files_only(tmp_path):
    (tmp_path / "transcript.txt").write_text(f"[00:00] RECEPTIONIST: Thanks for calling, part of {NAME} AI.\n", encoding="utf-8")
    (tmp_path / "events.jsonl").write_text(json.dumps({"text": f"{NAME} AI test line"}) + "\n", encoding="utf-8")
    (tmp_path / "recording.mp3").write_bytes(f"ID3 {NAME}".encode())
    changed = redact_call_dir(tmp_path)
    assert changed == ["events.jsonl", "transcript.txt"]
    assert "[company]" in (tmp_path / "transcript.txt").read_text(encoding="utf-8")
    assert (tmp_path / "recording.mp3").read_bytes() == f"ID3 {NAME}".encode()  # audio untouched


def test_slim_deepgram_drops_word_arrays():
    raw = {"metadata": {"request_id": "r", "duration": 3.0, "channels": 2},
           "results": {"utterances": [{"channel": 0, "start": 0.1, "end": 1.0, "confidence": 0.9, "transcript": "hi",
                                       "words": [{"word": "hi"}]}],
                       "channels": [{"alternatives": [{"transcript": "hi", "words": [{"word": "hi"}]}]}]}}
    slim = recording.slim(raw)
    assert "words" not in json.dumps(slim)
    assert slim["utterances"][0]["transcript"] == "hi" and slim["channels"] == ["hi"]
