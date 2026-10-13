"""Structured policy rules and their deterministic evaluation (FR-006, DESIGN §6, ADR-014).

A rule is configuration data validated against one of the schemas below; evaluation is plain
Python with no model involvement. Configuration is never executed: each `rule_type` maps to a
fixed evaluator.

Every rule returns PASS, WARN or FAIL with a reason code, a human-readable message and the
values it compared. Rules fail safe: when an input they need is missing, or an amount is in a
currency the rule has no limit for, the result is WARN (human review), never PASS.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StrictInt,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)

from app.domain.expenses.categories import CATEGORY_CODE_PATTERN
from app.domain.money import Money, is_iso_currency

RULE_CODE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
MAX_RULES_PER_SET = 100
# Same bounds as draft amounts: 12 integer digits, 4 decimals, as a string (never a float).
_LIMIT_PATTERN = r"^\d{1,12}(\.\d{1,4})?$"


class RuleResult(StrEnum):
    PASS = "PASS"  # noqa: S105 (a rule result, not a password)
    WARN = "WARN"
    FAIL = "FAIL"


_SEVERITY = {RuleResult.PASS: 0, RuleResult.WARN: 1, RuleResult.FAIL: 2}


def worst(results: Sequence[RuleResult]) -> RuleResult:
    return max(results, key=_SEVERITY.__getitem__, default=RuleResult.PASS)


class RuleType(StrEnum):
    CATEGORY_AMOUNT_LIMIT = "CATEGORY_AMOUNT_LIMIT"
    DISALLOWED_CATEGORY = "DISALLOWED_CATEGORY"
    EXPENSE_AGE_LIMIT = "EXPENSE_AGE_LIMIT"
    WEEKEND_OR_HOLIDAY = "WEEKEND_OR_HOLIDAY"
    APPROVAL_THRESHOLD = "APPROVAL_THRESHOLD"


class ApprovalLevel(StrEnum):
    """Who must approve (routing happens in Phase 5)."""

    MANAGER = "MANAGER"
    FINANCE = "FINANCE"


class RuleReason(StrEnum):
    NOT_APPLICABLE = "NOT_APPLICABLE"
    INPUT_MISSING = "INPUT_MISSING"
    CURRENCY_NOT_COVERED = "CURRENCY_NOT_COVERED"
    WITHIN_LIMIT = "WITHIN_LIMIT"
    OVER_LIMIT = "OVER_LIMIT"
    CATEGORY_ALLOWED = "CATEGORY_ALLOWED"
    CATEGORY_DISALLOWED = "CATEGORY_DISALLOWED"
    WITHIN_AGE_LIMIT = "WITHIN_AGE_LIMIT"
    TOO_OLD = "TOO_OLD"
    BUSINESS_DAY = "BUSINESS_DAY"
    WEEKEND = "WEEKEND"
    HOLIDAY = "HOLIDAY"
    BELOW_APPROVAL_THRESHOLD = "BELOW_APPROVAL_THRESHOLD"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"


_RuleCode = Annotated[str, StringConstraints(pattern=RULE_CODE_PATTERN)]
_CategoryCode = Annotated[str, StringConstraints(pattern=CATEGORY_CODE_PATTERN)]
_Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
_Limits = Annotated[dict[str, str], Field(min_length=1, max_length=20)]


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_code: _RuleCode
    description: _Description | None = None


def _check_categories(codes: Sequence[str]) -> list[str]:
    if len(set(codes)) != len(codes):
        raise ValueError("category_codes must be unique")
    return list(codes)


def _check_limits(limits: Mapping[str, str]) -> dict[str, str]:
    for currency, amount in limits.items():
        if not is_iso_currency(currency):
            raise ValueError(f"limits: {currency!r} is not an ISO-4217 currency")
        if not isinstance(amount, str) or re.fullmatch(_LIMIT_PATTERN, amount) is None:
            raise ValueError('limits: amounts are non-negative decimal strings, e.g. "75.00"')
    return dict(limits)


class CategoryAmountLimitRule(_Rule):
    """Amount above the limit for its currency, in one of the categories. The limit itself is
    allowed (strictly greater triggers)."""

    rule_type: Literal[RuleType.CATEGORY_AMOUNT_LIMIT]
    category_codes: Annotated[list[_CategoryCode], Field(min_length=1, max_length=50)]
    limits: _Limits
    outcome: Literal[RuleResult.WARN, RuleResult.FAIL]
    approval_level: ApprovalLevel | None = None

    @field_validator("category_codes")
    @classmethod
    def _unique_categories(cls, value: list[str]) -> list[str]:
        return _check_categories(value)

    @field_validator("limits")
    @classmethod
    def _valid_limits(cls, value: dict[str, str]) -> dict[str, str]:
        return _check_limits(value)


class DisallowedCategoryRule(_Rule):
    """Expenses in these categories are not reimbursable."""

    rule_type: Literal[RuleType.DISALLOWED_CATEGORY]
    category_codes: Annotated[list[_CategoryCode], Field(min_length=1, max_length=50)]

    @field_validator("category_codes")
    @classmethod
    def _unique_categories(cls, value: list[str]) -> list[str]:
        return _check_categories(value)


class ExpenseAgeLimitRule(_Rule):
    """Transaction date more than `max_age_days` before the evaluation date. Exactly
    `max_age_days` old is allowed."""

    rule_type: Literal[RuleType.EXPENSE_AGE_LIMIT]
    max_age_days: Annotated[StrictInt, Field(ge=1, le=3650)]
    outcome: Literal[RuleResult.WARN, RuleResult.FAIL]


class WeekendOrHolidayRule(_Rule):
    """Warn on expenses dated on a weekend or a listed holiday. Warning only (FR-006)."""

    rule_type: Literal[RuleType.WEEKEND_OR_HOLIDAY]
    # ISO weekdays: Monday = 1 ... Sunday = 7. Configurable because weekends differ by country.
    weekend_days: Annotated[list[Annotated[StrictInt, Field(ge=1, le=7)]], Field(max_length=7)] = [
        6,
        7,
    ]
    holidays: Annotated[list[date], Field(max_length=366)] = []

    @model_validator(mode="after")
    def _something_to_check(self) -> Self:
        if len(set(self.weekend_days)) != len(self.weekend_days):
            raise ValueError("weekend_days must be unique")
        if len(set(self.holidays)) != len(self.holidays):
            raise ValueError("holidays must be unique")
        if not self.weekend_days and not self.holidays:
            raise ValueError("set weekend_days or holidays")
        return self


class ApprovalThresholdRule(_Rule):
    """Amount above the threshold for its currency requires the given approval. Applies to all
    categories unless `category_codes` narrows it."""

    rule_type: Literal[RuleType.APPROVAL_THRESHOLD]
    approval_level: ApprovalLevel
    limits: _Limits
    category_codes: Annotated[list[_CategoryCode], Field(min_length=1, max_length=50)] | None = None

    @field_validator("limits")
    @classmethod
    def _valid_limits(cls, value: dict[str, str]) -> dict[str, str]:
        return _check_limits(value)

    @field_validator("category_codes")
    @classmethod
    def _unique_categories(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _check_categories(value)


PolicyRuleConfig = Annotated[
    CategoryAmountLimitRule
    | DisallowedCategoryRule
    | ExpenseAgeLimitRule
    | WeekendOrHolidayRule
    | ApprovalThresholdRule,
    Discriminator("rule_type"),
]
_RULE_ADAPTER: TypeAdapter[PolicyRuleConfig] = TypeAdapter(PolicyRuleConfig)


def parse_rule(configuration: Mapping[str, object]) -> PolicyRuleConfig:
    """Parse a stored rule. Stored rules were validated on creation and are immutable."""
    return _RULE_ADAPTER.validate_python(configuration)


def rule_json(rule: PolicyRuleConfig) -> dict[str, object]:
    return rule.model_dump(mode="json", exclude_none=True)


def referenced_categories(rule: PolicyRuleConfig) -> list[str]:
    return list(getattr(rule, "category_codes", None) or [])


@dataclass(frozen=True)
class PolicyContext:
    """The facts a policy is evaluated on: the draft's current values, its category's code and
    the evaluation date (UTC)."""

    amount: Money | None
    category_code: str | None
    transaction_date: date | None
    today: date


Evidence = Mapping[str, str | int | None]


@dataclass(frozen=True)
class RuleOutcome:
    rule_code: str
    rule_type: RuleType
    result: RuleResult
    reason: RuleReason
    message: str
    # The compared values, JSON-safe (stored with the assessment and shown to reviewers).
    evidence: Evidence = field(default_factory=dict)
    # Set when a non-PASS result needs a specific approver.
    approval_level: ApprovalLevel | None = None


def evaluate_rule(rule: PolicyRuleConfig, ctx: PolicyContext) -> RuleOutcome:
    evaluator = _EVALUATORS[type(rule)]
    return evaluator(rule, ctx)


def _outcome(
    rule: PolicyRuleConfig,
    result: RuleResult,
    reason: RuleReason,
    message: str,
    evidence: Evidence | None = None,
    approval_level: ApprovalLevel | None = None,
) -> RuleOutcome:
    return RuleOutcome(
        rule_code=rule.rule_code,
        rule_type=RuleType(rule.rule_type),
        result=result,
        reason=reason,
        message=message,
        evidence=dict(evidence or {}),
        approval_level=approval_level if result is not RuleResult.PASS else None,
    )


def _missing(
    rule: PolicyRuleConfig, what: str, approval: ApprovalLevel | None = None
) -> RuleOutcome:
    return _outcome(
        rule,
        RuleResult.WARN,
        RuleReason.INPUT_MISSING,
        f"Cannot check this rule without the {what}.",
        {"missing": what},
        approval,
    )


def _limit_check(
    rule: CategoryAmountLimitRule | ApprovalThresholdRule,
    ctx: PolicyContext,
    *,
    over: RuleResult,
    over_reason: RuleReason,
    within_reason: RuleReason,
    approval: ApprovalLevel | None,
    label: str,
) -> RuleOutcome:
    if ctx.amount is None:
        return _missing(rule, "amount", approval)
    amount, currency = ctx.amount.amount, ctx.amount.currency
    limit_text = rule.limits.get(currency)
    if limit_text is None:
        # No conversion between currencies: an uncovered currency always goes to a person.
        return _outcome(
            rule,
            RuleResult.WARN,
            RuleReason.CURRENCY_NOT_COVERED,
            f"No {label} is configured for {currency}.",
            {"amount": str(amount), "currency": currency},
            approval,
        )
    limit = Decimal(limit_text)
    evidence = {"amount": str(amount), "currency": currency, "limit": limit_text}
    if amount > limit:
        return _outcome(
            rule,
            over,
            over_reason,
            f"{amount} {currency} is over the {label} of {limit_text} {currency}.",
            evidence,
            approval,
        )
    return _outcome(
        rule,
        RuleResult.PASS,
        within_reason,
        f"{amount} {currency} is within the {label} of {limit_text} {currency}.",
        evidence,
    )


def _category_amount_limit(rule: CategoryAmountLimitRule, ctx: PolicyContext) -> RuleOutcome:
    if ctx.category_code is None:
        return _missing(rule, "category", rule.approval_level)
    if ctx.category_code not in rule.category_codes:
        return _outcome(
            rule,
            RuleResult.PASS,
            RuleReason.NOT_APPLICABLE,
            f"Does not apply to category {ctx.category_code}.",
            {"category_code": ctx.category_code},
        )
    outcome = _limit_check(
        rule,
        ctx,
        over=RuleResult(rule.outcome),
        over_reason=RuleReason.OVER_LIMIT,
        within_reason=RuleReason.WITHIN_LIMIT,
        approval=rule.approval_level,
        label=f"{ctx.category_code} limit",
    )
    return _with_evidence(outcome, {"category_code": ctx.category_code})


def _disallowed_category(rule: DisallowedCategoryRule, ctx: PolicyContext) -> RuleOutcome:
    if ctx.category_code is None:
        return _missing(rule, "category")
    evidence = {"category_code": ctx.category_code}
    if ctx.category_code in rule.category_codes:
        return _outcome(
            rule,
            RuleResult.FAIL,
            RuleReason.CATEGORY_DISALLOWED,
            f"Expenses in category {ctx.category_code} are not reimbursable.",
            evidence,
        )
    return _outcome(
        rule,
        RuleResult.PASS,
        RuleReason.CATEGORY_ALLOWED,
        f"Category {ctx.category_code} is allowed.",
        evidence,
    )


def _expense_age_limit(rule: ExpenseAgeLimitRule, ctx: PolicyContext) -> RuleOutcome:
    if ctx.transaction_date is None:
        return _missing(rule, "transaction date")
    age = (ctx.today - ctx.transaction_date).days
    evidence: dict[str, str | int | None] = {
        "transaction_date": ctx.transaction_date.isoformat(),
        "evaluation_date": ctx.today.isoformat(),
        "age_days": age,
        "max_age_days": rule.max_age_days,
    }
    if age > rule.max_age_days:
        return _outcome(
            rule,
            RuleResult(rule.outcome),
            RuleReason.TOO_OLD,
            f"The expense is {age} days old; the limit is {rule.max_age_days} days.",
            evidence,
        )
    return _outcome(
        rule,
        RuleResult.PASS,
        RuleReason.WITHIN_AGE_LIMIT,
        f"The expense is {age} days old, within {rule.max_age_days} days.",
        evidence,
    )


def _weekend_or_holiday(rule: WeekendOrHolidayRule, ctx: PolicyContext) -> RuleOutcome:
    when = ctx.transaction_date
    if when is None:
        return _missing(rule, "transaction date")
    evidence: Evidence = {"transaction_date": when.isoformat(), "iso_weekday": when.isoweekday()}
    if when in rule.holidays:
        return _outcome(
            rule,
            RuleResult.WARN,
            RuleReason.HOLIDAY,
            f"{when.isoformat()} is a configured holiday.",
            evidence,
        )
    if when.isoweekday() in rule.weekend_days:
        return _outcome(
            rule,
            RuleResult.WARN,
            RuleReason.WEEKEND,
            f"{when.isoformat()} is a weekend day.",
            evidence,
        )
    return _outcome(
        rule,
        RuleResult.PASS,
        RuleReason.BUSINESS_DAY,
        f"{when.isoformat()} is a business day.",
        evidence,
    )


def _approval_threshold(rule: ApprovalThresholdRule, ctx: PolicyContext) -> RuleOutcome:
    if rule.category_codes is not None:
        if ctx.category_code is None:
            return _missing(rule, "category", rule.approval_level)
        if ctx.category_code not in rule.category_codes:
            return _outcome(
                rule,
                RuleResult.PASS,
                RuleReason.NOT_APPLICABLE,
                f"Does not apply to category {ctx.category_code}.",
                {"category_code": ctx.category_code},
            )
    level = rule.approval_level
    return _limit_check(
        rule,
        ctx,
        over=RuleResult.WARN,
        over_reason=RuleReason.APPROVAL_REQUIRED,
        within_reason=RuleReason.BELOW_APPROVAL_THRESHOLD,
        approval=level,
        label=f"{level.value.lower()} approval threshold",
    )


def _with_evidence(outcome: RuleOutcome, extra: Evidence) -> RuleOutcome:
    return RuleOutcome(
        rule_code=outcome.rule_code,
        rule_type=outcome.rule_type,
        result=outcome.result,
        reason=outcome.reason,
        message=outcome.message,
        evidence={**extra, **outcome.evidence},
        approval_level=outcome.approval_level,
    )


_EVALUATORS: dict[type, Callable[..., RuleOutcome]] = {
    CategoryAmountLimitRule: _category_amount_limit,
    DisallowedCategoryRule: _disallowed_category,
    ExpenseAgeLimitRule: _expense_age_limit,
    WeekendOrHolidayRule: _weekend_or_holiday,
    ApprovalThresholdRule: _approval_threshold,
}


@dataclass(frozen=True)
class PolicyEvaluation:
    status: RuleResult
    outcomes: tuple[RuleOutcome, ...]

    @property
    def required_approvals(self) -> tuple[ApprovalLevel, ...]:
        levels = {o.approval_level for o in self.outcomes if o.approval_level is not None}
        return tuple(sorted(levels))


def evaluate_policy(rules: Sequence[PolicyRuleConfig], ctx: PolicyContext) -> PolicyEvaluation:
    """Evaluate every rule (no short-circuit, so reviewers see all findings)."""
    outcomes = tuple(evaluate_rule(rule, ctx) for rule in rules)
    return PolicyEvaluation(status=worst([o.result for o in outcomes]), outcomes=outcomes)
