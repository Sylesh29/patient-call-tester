"""Scenario YAML loading and validation."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from patient_bot.config import SCENARIOS_DIR


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # typos in YAML fail loudly


class Persona(_Strict):
    name: str
    dob: str  # written the way the patient would say it, e.g. "March fourth, 1986"
    phone: str
    insurance: str | None = None
    speaking_style: str
    voice_id: str | None = None  # Cartesia voice; None = plugin default


class Behaviors(_Strict):
    barge_in: bool = False
    change_mind_at_turn: int | None = None
    long_pause: bool = False
    mumble_and_correct: bool = False
    language_switch: str | None = None  # e.g. "es" for the Spanish scenario


class Scenario(_Strict):
    id: str
    title: str
    bucket: str
    persona: Persona
    goal: str
    known_facts: list[str] = []
    reveal_if_asked: list[str] = []
    expected_behavior: list[str]
    bug_if: list[str]
    behaviors: Behaviors = Behaviors()
    keyterms: list[str] = []  # names / meds to boost in live STT


def load(scenario_id: str, directory: Path = SCENARIOS_DIR) -> Scenario:
    path = directory / f"{scenario_id}.yaml"
    if not path.exists():
        raise SystemExit(f"no scenario file {path}")
    scenario = Scenario.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if scenario.id != scenario_id:
        raise SystemExit(f"{path.name}: id {scenario.id!r} does not match file name")
    return scenario


def all_ids(directory: Path = SCENARIOS_DIR) -> list[str]:
    return sorted(p.stem for p in directory.glob("*.yaml") if p.stem != "batches")


def batches(directory: Path = SCENARIOS_DIR) -> list[dict]:
    """Ordered call batches from scenarios/batches.yaml."""
    data = yaml.safe_load((directory / "batches.yaml").read_text(encoding="utf-8"))
    return data["batches"]
