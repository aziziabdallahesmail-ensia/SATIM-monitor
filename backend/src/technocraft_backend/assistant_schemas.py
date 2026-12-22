"""Bounded, card-free contracts for the conversational dashboard."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Language = Literal["en", "fr", "dz"]


class HistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=6000)


class AssistantQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=12)

    @field_validator("question")
    @classmethod
    def trim_question(cls, value):
        if not value.strip():
            raise ValueError("Enter a question")
        return value.strip()

    @model_validator(mode="after")
    def bounded_history(self):
        encoded = json.dumps(
            [m.model_dump() for m in self.history], ensure_ascii=False, separators=(",", ":")
        ).encode()
        if len(encoded) > 24576:
            raise ValueError("Conversation context is too large; start a new chat")
        for i, message in enumerate(self.history):
            if message.role != ("user" if i % 2 == 0 else "assistant"):
                raise ValueError("History must contain user/assistant exchanges")
        if len(self.history) % 2:
            raise ValueError("History must contain complete exchanges")
        return self


class Intent(BaseModel):
    decision: Literal["allow", "refuse", "clarify"]
    language: Language
    reason: Literal["supported", "restricted", "privacy", "out_of_scope", "read_only", "ambiguous"]
    clarification: str = Field(default="", max_length=1000)


class AgentAnswer(BaseModel):
    status: Literal["answered", "clarification", "no_data", "refused"]
    answer: str = Field(max_length=6000)
    scope: str = Field(max_length=1000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=3)


class Evidence(BaseModel):
    id: str
    sql: str
    columns: list[str]
    rows: list[list[str | int | float | bool | None]]
    truncated: bool = False


class AssistantFreshness(BaseModel):
    version: str | None = None
    coverage_start: str | None = None
    coverage_end: str | None = None
    latest_transaction_at: str | None = None
    last_published_at: str | None = None
    pending_publications: int | None = None
    last_processed_at: str | None = None
    worker_heartbeat_at: str | None = None
    worker_state: str | None = None
    detection_run_id: str | None = None
    detection_completed_through: str | None = None
    detection_completed_at: str | None = None


class EvidenceLink(BaseModel):
    label: str
    href: str


class AssistantReply(BaseModel):
    status: Literal["answered", "refused", "clarification", "no_data"]
    language: Language
    answer: str
    scope: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    freshness: AssistantFreshness = Field(default_factory=AssistantFreshness)
    links: list[EvidenceLink] = Field(default_factory=list)


class AssistantStatus(BaseModel):
    available: bool
    message: str
    languages: list[str] = ["en", "fr", "dz"]
