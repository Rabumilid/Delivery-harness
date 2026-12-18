"""Plan and Effect: what a decision asks the executor to do. Domain-agnostic."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from decimal import Decimal
from typing import Any


@dataclass
class Effect:
    action: str                    # effect name from the mold's `effects` table
    line_id: str = "-"
    params: dict[str, Any] = field(default_factory=dict)
    role: str = ""                 # role from the mold (resolved to a world tool by the kernel)


@dataclass
class Plan:
    outcome: str                   # handled | deferred
    status: str
    effects: list[Effect]
    clauses: list[str]
    summary: str
    after_approval: list[Effect] = field(default_factory=list)
    on_reject: list[Effect] = field(default_factory=list)
    fallback: list[Effect] = field(default_factory=list)
    policy_version: str = "v1"
    rule_id: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Plan":
        names = {f.name for f in fields(Plan)}
        enames = {f.name for f in fields(Effect)}
        conv = lambda xs: [Effect(**{k: v for k, v in e.items() if k in enames})  # noqa: E731
                           for e in xs or []]
        kw = {k: v for k, v in d.items() if k in names}
        for k in ("effects", "after_approval", "on_reject", "fallback"):
            kw[k] = conv(d.get(k))
        return Plan(**kw)


def money(cents: int) -> str:
    return f"${Decimal(cents) / 100:.2f}"
