"""World profile schema (validated with pydantic). Domain-agnostic: no client words here."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

UNKNOWN = "unknown"


class Persona(BaseModel):
    id: str
    name: str = ""
    title: str = ""
    role: str = ""
    description: str = ""
    suggested_questions: list[str] = Field(default_factory=list)


class Sourced(BaseModel):
    """A value read from the world, with where it came from; 'unknown' when not stated."""
    value: Any = UNKNOWN
    source: str = ""


class Timing(BaseModel):
    clock_origin: str = UNKNOWN
    duration_ms: int | None = None
    run_deadline_clock: str = UNKNOWN
    phase: str = UNKNOWN
    phase_clock: str = UNKNOWN
    real_limit_s: int | None = None
    timezone: Sourced = Field(default_factory=Sourced)
    delivery_deadline_s: Sourced = Field(default_factory=Sourced)


class KindRef(BaseModel):
    name: str
    channel: Literal["delivery", "webhook", "schedule"]
    context: str = ""


class ViewInfo(BaseModel):
    scenario_id: str = UNKNOWN
    title: str = ""
    brief: str = ""
    personas: list[Persona] = Field(default_factory=list)
    components: list[dict[str, str]] = Field(default_factory=list)
    timing: Timing = Field(default_factory=Timing)
    kinds: list[KindRef] = Field(default_factory=list)
    payload_fields: list[str] = Field(default_factory=list)   # delivery payload keys the brief names


class ToolProfile(BaseModel):
    name: str
    description: str = ""
    system: str = ""
    verb: str = ""
    entity: str = ""
    access: Literal["read", "write", "harness", "unknown"]
    confidence: Literal["high", "inferred", "model", "none"] = "none"
    roles: list[str] = Field(default_factory=list)
    money: bool = False
    irreversible: bool = False
    idempotency_arg: str | None = None
    required: list[str] = Field(default_factory=list)
    id_args: dict[str, str] = Field(default_factory=dict)      # arg -> entity
    money_args: list[str] = Field(default_factory=list)
    enum_args: dict[str, list[str]] = Field(default_factory=dict)
    text_args: list[str] = Field(default_factory=list)          # free text: templates only
    available_to: list[Literal["factory", "app"]] = Field(default_factory=list)
    why: list[str] = Field(default_factory=list)                 # classification evidence
    input_schema: dict[str, Any] = Field(default_factory=dict)


class Observation(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    response: Any = None
    source: Literal["sample", "probe"] = "sample"


class FieldInfo(BaseModel):
    entity: str
    path: str
    type: str
    tool: str
    concept: str | None = None
    examples: list[Any] = Field(default_factory=list)
    seen: int = 0


class ProbeReport(BaseModel):
    calls: int = 0
    seconds: float = 0.0
    skipped: list[dict[str, str]] = Field(default_factory=list)
    errors: list[dict[str, str]] = Field(default_factory=list)


class WorldProfile(BaseModel):
    profile_version: int = 1
    order_id: str
    built_at: str
    view: ViewInfo
    tools: list[ToolProfile]
    schema_map: list[FieldInfo]
    policy_pages: list[dict[str, Any]] = Field(default_factory=list)
    probe: ProbeReport = Field(default_factory=ProbeReport)
    notes: list[str] = Field(default_factory=list)

    def tool(self, name: str) -> ToolProfile | None:
        return next((t for t in self.tools if t.name == name), None)

    def tools_with_role(self, role: str) -> list[ToolProfile]:
        return [t for t in self.tools if role in t.roles]
