"""Pydantic request/response contracts.

Torque: every time value is an integer number of milliseconds.  Intervals are
always inclusive of both endpoints.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .domain import SyncPoint, Handover

Ms = Annotated[int, Field(strict=True, ge=-(2**53), le=2**53)]


class CloseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SyncPointIn(CloseModel):
    a_from_ms: Ms
    a_to_ms: Ms
    b_ms: Ms

    @model_validator(mode="after")
    def _ordered(self) -> "SyncPointIn":
        if self.a_from_ms > self.a_to_ms:
            raise ValueError("a_from_ms must be <= a_to_ms (inclusive interval)")
        return self

    def to_domain(self) -> SyncPoint:
        return SyncPoint(self.a_from_ms, self.a_to_ms, self.b_ms)


class HandoverIn(CloseModel):
    label: str = Field(default="", max_length=128)
    zone_a_from_ms: Ms
    zone_a_to_ms: Ms
    handover_b_ms: Ms

    @model_validator(mode="after")
    def _ordered(self) -> "HandoverIn":
        if self.zone_a_from_ms > self.zone_a_to_ms:
            raise ValueError("zone_a_from_ms must be <= zone_a_to_ms")
        return self

    def to_domain(self) -> Handover:
        return Handover(self.zone_a_from_ms, self.zone_a_to_ms, self.handover_b_ms)


class SyncPointsReplaceIn(CloseModel):
    """Whole-group correction: the submitted list replaces all sync points."""

    sync_points: list[SyncPointIn] = Field(min_length=1)

    def to_domain(self) -> list[SyncPoint]:
        return [point.to_domain() for point in self.sync_points]


class MaintenanceIn(CloseModel):
    reason: str = Field(default="", max_length=500)


class SyncPointOut(BaseModel):
    id: int
    position: int
    a_from_ms: int
    a_to_ms: int
    b_ms: int


class HandoverOut(BaseModel):
    id: int
    label: str
    zone_a_from_ms: int
    zone_a_to_ms: int
    handover_b_ms: int
    created_at: str


class EvidenceOut(BaseModel):
    sync_points: list[SyncPointOut]
    offset_from_ms: int
    offset_to_ms: int


class PublicationOut(BaseModel):
    handover_id: int
    revision: int
    status: Literal["active"]
    verdict: Literal["in_zone", "out_of_zone"]
    possible_from_ms: int
    possible_to_ms: int
    signed_at: str
    evidence: EvidenceOut


class PublicationVersionOut(BaseModel):
    handover_id: int
    revision: int
    status: Literal["active", "retracted"]
    verdict: Literal["in_zone", "out_of_zone"]
    possible_from_ms: int
    possible_to_ms: int
    signed_at: str
    evidence: EvidenceOut


class RetractionOut(BaseModel):
    handover_id: int
    revision: int
    status: Literal["retracted"]
    verdict: Literal["in_zone", "out_of_zone"]
    signed_at: str
    closed_at: str
    close_reason: str | None


class HandoverJudgementOut(BaseModel):
    """Referee-facing live view: the evidence and what it currently supports."""

    handover: HandoverOut
    sync_points_recorded: int
    offset: OffsetOut | None
    publishable: bool
    verdict: Literal["in_zone", "out_of_zone"] | None
    pending_reason: str | None
    possible_handover_a_from_ms: int | None
    possible_handover_a_to_ms: int | None
    active_publication: PublicationOut | None


class AnnouncementOut(BaseModel):
    """Spectator-facing view: active commit state only."""

    handover_id: int
    label: str
    revision: int
    verdict: Literal["in_zone", "out_of_zone"]
    signed_at: str


class OffsetOut(BaseModel):
    from_ms: int
    to_ms: int


class NoCommonOffsetOut(BaseModel):
    reason: str


class SyncPointsOut(BaseModel):
    sync_points: list[SyncPointOut]
    offset: OffsetOut | None
    no_common_offset: NoCommonOffsetOut | None


class AutoRetractionOut(BaseModel):
    handover_id: int
    revision: int
    verdict: Literal["in_zone", "out_of_zone"]
    closed_at: str
    close_reason: str


class SyncPointsReplaceOut(BaseModel):
    sync_points: list[SyncPointOut]
    offset: OffsetOut
    retracted_publications: list[AutoRetractionOut]


class HandoverListOut(BaseModel):
    handovers: list[HandoverJudgementOut]


class RetractionListOut(BaseModel):
    retractions: list[RetractionOut]


class AnnouncementListOut(BaseModel):
    announcements: list[AnnouncementOut]


class PublicationListOut(BaseModel):
    publications: list[PublicationVersionOut]


class HealthOut(BaseModel):
    status: Literal["ok"]
