import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.policies.rules import RULE_CODE_PATTERN, RuleType
from app.domain.policies.sets import PolicySetStatus
from app.persistence.db import Base, utcnow


def _values(enum: type[Any]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum)


class PolicySet(Base):
    """One version of an organization's expense policy. Its rules never change once created
    (trigger); only the status moves (DRAFT -> ACTIVE -> RETIRED, and RETIRED -> ACTIVE to roll
    back). At most one set per organization is ACTIVE."""

    __tablename__ = "policy_sets"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "name", "version", name="uq_policy_sets_org_name_version"
        ),
        Index(
            "uq_policy_sets_one_active_per_org",
            "organization_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
        CheckConstraint(f"status IN ({_values(PolicySetStatus)})", name="status_valid"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "status <> 'ACTIVE' OR activated_at IS NOT NULL", name="active_has_activated_at"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class PolicyRule(Base):
    """One structured rule in a policy set. Immutable (trigger): changing a policy means a new
    policy set version, so every assessment can name exactly the rules it used."""

    __tablename__ = "policy_rules"
    __table_args__ = (
        UniqueConstraint("policy_set_id", "rule_code", name="uq_policy_rules_set_rule_code"),
        UniqueConstraint("policy_set_id", "position", name="uq_policy_rules_set_position"),
        CheckConstraint(f"rule_type IN ({_values(RuleType)})", name="rule_type_valid"),
        CheckConstraint(f"rule_code ~ '{RULE_CODE_PATTERN}'", name="rule_code_format"),
        CheckConstraint("position >= 0", name="position_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    policy_set_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("policy_sets.id"))
    position: Mapped[int] = mapped_column(Integer)
    rule_code: Mapped[str] = mapped_column(String(64))
    rule_type: Mapped[str] = mapped_column(String(32))
    # The full validated rule (app/domain/policies/rules.py), including rule_code and type.
    configuration_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
