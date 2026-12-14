"""Extraction evaluation harness (gap #19: LLM gold set, OCR stage, pinning).

An extractor (rules, OCR + LLM, anything) pre-fills structured fields from referral text for a HUMAN to verify. It never completes
a verification and never fills a gap silently, so this harness measures the thing that matters: how often a filled value is
wrong or invented (unsafe) versus abstained (safe but costly). No model is called here; extractors implement `Extractor`.

Reproducibility rules enforced before any number is reported: the model id is pinned (no `latest`), the prompt is hashed, the OCR
stage and version are declared (or the corpus is declared born-digital), and every gold value is checked to appear in its source
text so the gold set is itself verifiable. Synthetic and fictional text only."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

FIELDS = ("service", "language", "interpreter_needed", "start_of_care_date")
UNPINNED = re.compile(r"(^|[-_:/ ])(latest|default|stable|preview)$", re.I)


@dataclass(frozen=True)
class Doc:
    doc_id: str
    text: str
    gold: dict[str, str | None]  # None = the field is genuinely absent from the document
    born_digital: bool = True


@dataclass(frozen=True)
class Prediction:
    value: str | None  # None = abstain
    confidence: float = 1.0


class Extractor(Protocol):
    def extract(self, text: str) -> dict[str, Prediction]: ...


@dataclass(frozen=True)
class RunMeta:
    model_id: str
    model_pin: str  # immutable version/snapshot identifier
    prompt: str
    ocr_stage: str | None = None
    ocr_version: str | None = None

    def validate(self, docs: Sequence[Doc]) -> None:
        if not self.model_id or not self.model_pin or UNPINNED.search(self.model_id) or UNPINNED.search(self.model_pin):
            raise ValueError("model must be pinned to an immutable version (not latest/default/stable/preview)")
        if not self.prompt.strip():
            raise ValueError("the prompt must be recorded")
        if any(not d.born_digital for d in docs) and not (self.ocr_stage and self.ocr_version):
            raise ValueError("scanned documents require a declared OCR stage and version")


def validate_gold(docs: Sequence[Doc]) -> None:
    """Every non-null gold value must be findable in its document, or the label cannot be audited."""
    for d in docs:
        if set(d.gold) - set(FIELDS):
            raise ValueError(f"{d.doc_id}: unknown field in gold set")
        for f, v in d.gold.items():
            if v is not None and v.lower() not in d.text.lower():
                raise ValueError(f"{d.doc_id}.{f}: gold value is not present in the source text")


@dataclass
class FieldStats:
    present: int = 0
    absent: int = 0
    correct: int = 0
    wrong: int = 0
    invented: int = 0  # filled a field that is absent from the document
    abstained_present: int = 0
    low_confidence: int = 0
    notes: list[str] = field(default_factory=list)


def evaluate(extractor: Extractor, docs: Sequence[Doc], meta: RunMeta, confidence_floor: float = 0.8,
             max_unsafe_rate: float = 0.02) -> dict:
    meta.validate(docs)
    validate_gold(docs)
    stats = {f: FieldStats() for f in FIELDS}
    for d in docs:
        out = extractor.extract(d.text)
        for f in FIELDS:
            s, gold = stats[f], d.gold.get(f)
            p = out.get(f, Prediction(None, 0.0))
            filled = p.value is not None and p.confidence >= confidence_floor
            if p.value is not None and not filled:
                s.low_confidence += 1  # below the floor: treated as an abstention, routed to a human
            if gold is None:
                s.absent += 1
                if filled:
                    s.invented += 1
                continue
            s.present += 1
            if not filled:
                s.abstained_present += 1
            elif p.value is not None and p.value.strip().lower() == gold.strip().lower():
                s.correct += 1
            else:
                s.wrong += 1
    fields = {}
    made = unsafe = 0
    for f, s in stats.items():
        n_made = s.correct + s.wrong + s.invented
        made += n_made
        unsafe += s.wrong + s.invented
        fields[f] = {
            "present": s.present, "absent": s.absent, "correct": s.correct, "wrong": s.wrong, "invented": s.invented,
            "abstained_when_present": s.abstained_present, "low_confidence_routed_to_human": s.low_confidence,
            "precision": None if n_made == 0 else round(s.correct / n_made, 4),
            "recall": None if s.present == 0 else round(s.correct / s.present, 4),
        }
    rate = (unsafe / made) if made else 0.0
    return {
        "run": {"model_id": meta.model_id, "model_pin": meta.model_pin, "prompt_sha256": hashlib.sha256(meta.prompt.encode()).hexdigest(),
                "ocr_stage": meta.ocr_stage, "ocr_version": meta.ocr_version, "documents": len(docs),
                "confidence_floor": confidence_floor},
        "fields": fields,
        "unsafe_fill_rate": round(rate, 4),
        "unsafe_fill_limit": max_unsafe_rate,
        "meets_unsafe_limit": rate <= max_unsafe_rate,
        "policy": "Extracted values only pre-fill a form for human verification. An extraction never completes a verification, "
                  "and a low-confidence or missing value stays blank and routes to a person.",
    }


_GOLD_DOCS: tuple[Doc, ...] = (
    Doc("d1", "Referral for skilled nursing. Language: Spanish. Interpreter needed: yes. Start of care 2026-10-21.",
        {"service": "skilled nursing", "language": "Spanish", "interpreter_needed": "yes", "start_of_care_date": "2026-10-21"}),
    Doc("d2", "Referral for wound care. Language: English. Interpreter needed: no.",
        {"service": "wound care", "language": "English", "interpreter_needed": "no", "start_of_care_date": None}),
    Doc("d3", "Referral for physical therapy. Language: English. Start of care 2026-10-25.",
        {"service": "physical therapy", "language": "English", "interpreter_needed": None, "start_of_care_date": "2026-10-25"}),
)


class _Rules:
    """A pinned rules extractor for the fictional gold set. It is not an OCR model and not an accepted extractor."""

    def extract(self, text: str) -> dict[str, Prediction]:
        def grab(pat: str) -> Prediction:
            found = re.search(pat, text, re.I)
            return Prediction(found.group(1).strip(), 0.95) if found else Prediction(None, 0.0)

        return {
            "service": grab(r"for ([a-z ]+?)\."),
            "language": grab(r"Language: (\w+)"),
            "interpreter_needed": grab(r"Interpreter needed: (\w+)"),
            "start_of_care_date": grab(r"Start of care (\d{4}-\d{2}-\d{2})"),
        }


def synthetic_gold_report() -> dict:
    """Accuracy on fictional documents. `accepted` stays false. A person has not signed this set (INT-8)."""
    report = evaluate(
        _Rules(), _GOLD_DOCS,
        RunMeta("rules-fictional", "2026-10-27", "Copy a span that is already in the fictional text. Abstain otherwise."),
    )
    report["accepted"] = False
    report["acceptance"] = "A person has not accepted this fictional gold set."
    report["ocr_connected"] = False
    return report
