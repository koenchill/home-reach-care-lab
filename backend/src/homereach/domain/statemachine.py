"""Versioned transition-matrix engine (doc section 6 gap fill, F5 / appendix gap #33).

Every state documents its meaning, system of record, legal predecessors, authorised actor/command,
required evidence, side effects, audit event, owner and timeout. Illegal transitions raise stable codes.
Terminal states are corrected only through an append-only amendment event, never by overwriting history.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .errors import DomainError, ProblemCode

SYSTEM_ACTOR = "system"


@dataclass(frozen=True)
class StateSpec:
    name: str
    meaning: str
    system_of_record: str
    owner: str
    terminal: bool = False


@dataclass(frozen=True)
class Transition:
    from_state: str
    to_state: str
    command: str
    actors: frozenset[str]
    requires: tuple[str, ...] = ()
    side_effects: tuple[str, ...] = ()
    audit_event: str = ""
    timeout_seconds: int | None = None


@dataclass(frozen=True)
class StateEvent:
    """One immutable history entry. `amends` points at the sequence number it corrects, if any."""

    seq: int
    machine: str
    from_state: str | None
    to_state: str
    command: str
    actor: str
    at: datetime
    rationale: str
    evidence: Mapping[str, Any] = field(default_factory=dict)
    amends: int | None = None
    audit_event: str = ""


class StateMachine:
    def __init__(
        self,
        name: str,
        version: str,
        states: Iterable[StateSpec],
        transitions: Iterable[Transition],
        initial: str,
    ) -> None:
        self.name = name
        self.version = version
        self.states = {s.name: s for s in states}
        self.transitions = tuple(transitions)
        self.initial = initial
        self._validate()

    def _validate(self) -> None:
        if self.initial not in self.states:
            raise ValueError(f"{self.name}: unknown initial state {self.initial}")
        for t in self.transitions:
            if t.from_state not in self.states or t.to_state not in self.states:
                raise ValueError(f"{self.name}: transition references unknown state: {t}")
            if not t.audit_event:
                raise ValueError(f"{self.name}: transition {t.command} lacks an audit event")
            if not t.actors:
                raise ValueError(f"{self.name}: transition {t.command} lacks actors")

    # -- queries -------------------------------------------------------------------------------
    def predecessors(self, state: str) -> set[str]:
        return {t.from_state for t in self.transitions if t.to_state == state}

    def commands_from(self, state: str) -> list[Transition]:
        return [t for t in self.transitions if t.from_state == state]

    def is_terminal(self, state: str) -> bool:
        return self.states[state].terminal

    def describe(self) -> dict[str, Any]:
        """Matrix export used by docs and by the API contract tests."""
        return {
            "machine": self.name,
            "version": self.version,
            "states": {
                s.name: {
                    "meaning": s.meaning,
                    "system_of_record": s.system_of_record,
                    "owner": s.owner,
                    "terminal": s.terminal,
                    "legal_predecessors": sorted(self.predecessors(s.name)),
                }
                for s in self.states.values()
            },
            "transitions": [
                {
                    "from": t.from_state,
                    "to": t.to_state,
                    "command": t.command,
                    "actors": sorted(t.actors),
                    "requires": list(t.requires),
                    "side_effects": list(t.side_effects),
                    "audit_event": t.audit_event,
                    "timeout_seconds": t.timeout_seconds,
                }
                for t in self.transitions
            ],
        }

    # -- commands ------------------------------------------------------------------------------
    def find(self, state: str, command: str, to: str | None = None) -> Transition:
        """`to` disambiguates commands that legally lead to several states (e.g. resolving a reconciliation exception)."""
        if state not in self.states:
            raise DomainError(ProblemCode.ILLEGAL_TRANSITION, f"{self.name}: unknown state '{state}'")
        for t in self.transitions:
            if t.from_state == state and t.command == command and (to is None or t.to_state == to):
                return t
        raise DomainError(
            ProblemCode.ILLEGAL_TRANSITION,
            f"{self.name}: command '{command}' is not legal from state '{state}'",
            {"machine": self.name, "state": state, "command": command},
        )

    def apply(
        self,
        state: str,
        command: str,
        actor_role: str,
        evidence: Mapping[str, Any] | None = None,
        to: str | None = None,
    ) -> Transition:
        t = self.find(state, command, to)
        if actor_role not in t.actors:
            raise DomainError(
                ProblemCode.ACTOR_NOT_ALLOWED,
                f"{self.name}: role '{actor_role}' may not run '{command}'",
                {"machine": self.name, "command": command},
            )
        evidence = evidence or {}
        missing = [k for k in t.requires if evidence.get(k) in (None, "", [], {})]
        if missing:
            raise DomainError(
                ProblemCode.MISSING_EVIDENCE,
                f"{self.name}: '{command}' requires evidence: {', '.join(missing)}",
                {"missing": missing},
            )
        return t


class Ledger:
    """Append-only history. Current state is derived, so history can never be overwritten."""

    def __init__(self, machine: StateMachine) -> None:
        self.machine = machine
        self._events: list[StateEvent] = []

    @property
    def events(self) -> tuple[StateEvent, ...]:
        return tuple(self._events)

    @property
    def state(self) -> str:
        return self._events[-1].to_state if self._events else self.machine.initial

    def apply(
        self,
        command: str,
        actor_role: str,
        at: datetime,
        rationale: str,
        evidence: Mapping[str, Any] | None = None,
    ) -> StateEvent:
        if not rationale.strip():
            raise DomainError(ProblemCode.MISSING_EVIDENCE, "a rationale is required for every state change")
        t = self.machine.apply(self.state, command, actor_role, evidence)
        ev = StateEvent(
            seq=len(self._events) + 1,
            machine=self.machine.name,
            from_state=self.state,
            to_state=t.to_state,
            command=command,
            actor=actor_role,
            at=at,
            rationale=rationale,
            evidence=dict(evidence or {}),
            audit_event=t.audit_event,
        )
        self._events.append(ev)
        return ev

    def amend(
        self,
        corrected_state: str,
        actor_role: str,
        at: datetime,
        rationale: str,
        amends_seq: int,
        evidence: Mapping[str, Any] | None = None,
        allowed_actors: frozenset[str] = frozenset({"clinical_reviewer", "reconciliation_owner"}),
    ) -> StateEvent:
        """Correct a terminal state via a new event that references the original; the original stays."""
        if not self.machine.is_terminal(self.state):
            raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "only terminal states are corrected by amendment")
        if corrected_state not in self.machine.states or not self.machine.is_terminal(corrected_state):
            raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "amendment must target a terminal state")
        if actor_role not in allowed_actors:
            raise DomainError(ProblemCode.ACTOR_NOT_ALLOWED, "role may not amend terminal states")
        if not rationale.strip() or not (evidence or {}).get("evidence_ref"):
            raise DomainError(ProblemCode.MISSING_EVIDENCE, "amendment needs a rationale and evidence_ref")
        if not any(e.seq == amends_seq for e in self._events):
            raise DomainError(ProblemCode.VALIDATION_ERROR, "unknown amends_seq")
        ev = StateEvent(
            seq=len(self._events) + 1,
            machine=self.machine.name,
            from_state=self.state,
            to_state=corrected_state,
            command="amend",
            actor=actor_role,
            at=at,
            rationale=rationale,
            evidence=dict(evidence or {}),
            amends=amends_seq,
            audit_event=f"{self.machine.name}.amended",
        )
        self._events.append(ev)
        return ev
