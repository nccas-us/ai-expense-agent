"""Policy rule schemas and deterministic evaluation, including the boundaries of every
configured threshold (ROADMAP Phase 4 exit criterion)."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from app.domain.money import Money
from app.domain.policies.rules import (
    ApprovalLevel,
    PolicyContext,
    RuleReason,
    RuleResult,
    evaluate_policy,
    evaluate_rule,
    parse_rule,
    rule_json,
    worst,
)

TODAY = date(2026, 10, 14)  # a Wednesday


def ctx(
    amount: str | None = "48.27",
    currency: str = "USD",
    category: str | None = "MEALS",
    when: date | None = date(2026, 10, 12),  # a Monday
) -> PolicyContext:
    return PolicyContext(
        amount=Money(Decimal(amount), currency) if amount is not None else None,
        category_code=category,
        transaction_date=when,
        today=TODAY,
    )


def meal_limit(**overrides: Any) -> dict[str, Any]:
    rule: dict[str, Any] = {
        "rule_type": "CATEGORY_AMOUNT_LIMIT",
        "rule_code": "meal-max-001",
        "category_codes": ["MEALS"],
        "limits": {"USD": "75.00", "EUR": "70"},
        "outcome": "WARN",
    }
    rule.update(overrides)
    return rule


def approval(**overrides: Any) -> dict[str, Any]:
    rule: dict[str, Any] = {
        "rule_type": "APPROVAL_THRESHOLD",
        "rule_code": "manager-500",
        "approval_level": "MANAGER",
        "limits": {"USD": "500.00"},
    }
    rule.update(overrides)
    return rule


def run(rule: dict[str, Any], context: PolicyContext) -> tuple[RuleResult, RuleReason]:
    outcome = evaluate_rule(parse_rule(rule), context)
    return outcome.result, outcome.reason


class TestCategoryAmountLimit:
    @pytest.mark.parametrize(
        ("amount", "expected"),
        [
            ("74.99", (RuleResult.PASS, RuleReason.WITHIN_LIMIT)),
            ("75.00", (RuleResult.PASS, RuleReason.WITHIN_LIMIT)),  # the limit itself is allowed
            ("75", (RuleResult.PASS, RuleReason.WITHIN_LIMIT)),
            ("75.0001", (RuleResult.WARN, RuleReason.OVER_LIMIT)),
            ("75.01", (RuleResult.WARN, RuleReason.OVER_LIMIT)),
        ],
    )
    def test_boundary(self, amount: str, expected: tuple[RuleResult, RuleReason]) -> None:
        assert run(meal_limit(), ctx(amount)) == expected

    def test_outcome_and_approval_are_configurable(self) -> None:
        outcome = evaluate_rule(
            parse_rule(meal_limit(outcome="FAIL", approval_level="FINANCE")), ctx("80.00")
        )
        assert (outcome.result, outcome.approval_level) == (RuleResult.FAIL, ApprovalLevel.FINANCE)
        assert outcome.evidence == {
            "category_code": "MEALS",
            "amount": "80.00",
            "currency": "USD",
            "limit": "75.00",
        }
        assert outcome.message == "80.00 USD is over the MEALS limit of 75.00 USD."

    def test_limit_is_per_currency(self) -> None:
        assert run(meal_limit(), ctx("72.00", "EUR")) == (RuleResult.WARN, RuleReason.OVER_LIMIT)
        assert run(meal_limit(), ctx("72.00", "USD")) == (RuleResult.PASS, RuleReason.WITHIN_LIMIT)

    def test_uncovered_currency_goes_to_review_not_pass(self) -> None:
        # No currency conversion: an amount the rule can't compare is never waved through.
        assert run(meal_limit(outcome="FAIL"), ctx("1.00", "GBP")) == (
            RuleResult.WARN,
            RuleReason.CURRENCY_NOT_COVERED,
        )

    def test_other_categories_are_not_applicable(self) -> None:
        assert run(meal_limit(), ctx("999", category="TRAVEL")) == (
            RuleResult.PASS,
            RuleReason.NOT_APPLICABLE,
        )

    @pytest.mark.parametrize("missing", ["amount", "category"])
    def test_missing_input_warns(self, missing: str) -> None:
        context = ctx(amount=None) if missing == "amount" else ctx(category=None)
        outcome = evaluate_rule(parse_rule(meal_limit(approval_level="MANAGER")), context)
        assert (outcome.result, outcome.reason) == (RuleResult.WARN, RuleReason.INPUT_MISSING)
        # Fail safe: the approval the rule could have required is still required.
        assert outcome.approval_level is ApprovalLevel.MANAGER


class TestDisallowedCategory:
    def test_listed_category_fails(self) -> None:
        rule = {
            "rule_type": "DISALLOWED_CATEGORY",
            "rule_code": "no-alcohol",
            "category_codes": ["ALCOHOL", "GIFTS"],
        }
        assert run(rule, ctx(category="ALCOHOL")) == (
            RuleResult.FAIL,
            RuleReason.CATEGORY_DISALLOWED,
        )
        assert run(rule, ctx(category="MEALS")) == (RuleResult.PASS, RuleReason.CATEGORY_ALLOWED)
        assert run(rule, ctx(category=None)) == (RuleResult.WARN, RuleReason.INPUT_MISSING)


class TestExpenseAgeLimit:
    RULE: ClassVar[dict[str, Any]] = {
        "rule_type": "EXPENSE_AGE_LIMIT",
        "rule_code": "age-90",
        "max_age_days": 90,
        "outcome": "FAIL",
    }

    @pytest.mark.parametrize(
        ("age", "expected"),
        [
            (0, (RuleResult.PASS, RuleReason.WITHIN_AGE_LIMIT)),
            (89, (RuleResult.PASS, RuleReason.WITHIN_AGE_LIMIT)),
            (90, (RuleResult.PASS, RuleReason.WITHIN_AGE_LIMIT)),  # exactly the limit is allowed
            (91, (RuleResult.FAIL, RuleReason.TOO_OLD)),
        ],
    )
    def test_boundary(self, age: int, expected: tuple[RuleResult, RuleReason]) -> None:
        assert run(self.RULE, ctx(when=TODAY - timedelta(days=age))) == expected

    def test_evidence_records_both_dates(self) -> None:
        outcome = evaluate_rule(parse_rule(self.RULE), ctx(when=date(2026, 7, 1)))
        assert outcome.evidence == {
            "transaction_date": "2026-07-01",
            "evaluation_date": "2026-10-14",
            "age_days": 105,
            "max_age_days": 90,
        }

    def test_missing_date_warns(self) -> None:
        assert run(self.RULE, ctx(when=None)) == (RuleResult.WARN, RuleReason.INPUT_MISSING)


class TestWeekendOrHoliday:
    def test_default_weekend_is_saturday_and_sunday(self) -> None:
        rule = {"rule_type": "WEEKEND_OR_HOLIDAY", "rule_code": "weekend"}
        assert run(rule, ctx(when=date(2026, 10, 9))) == (  # Friday
            RuleResult.PASS,
            RuleReason.BUSINESS_DAY,
        )
        assert run(rule, ctx(when=date(2026, 10, 10))) == (RuleResult.WARN, RuleReason.WEEKEND)
        assert run(rule, ctx(when=date(2026, 10, 11))) == (RuleResult.WARN, RuleReason.WEEKEND)

    def test_weekend_and_holidays_are_configurable(self) -> None:
        rule = {
            "rule_type": "WEEKEND_OR_HOLIDAY",
            "rule_code": "gulf-weekend",
            "weekend_days": [5, 6],
            "holidays": ["2026-12-25"],
        }
        assert run(rule, ctx(when=date(2026, 10, 9)))[1] is RuleReason.WEEKEND  # Friday
        assert run(rule, ctx(when=date(2026, 10, 11)))[1] is RuleReason.BUSINESS_DAY  # Sunday
        assert run(rule, ctx(when=date(2026, 12, 25)))[1] is RuleReason.HOLIDAY

    def test_never_fails(self) -> None:
        # Warning only (FR-006): "outcome" is not a setting of this rule.
        with pytest.raises(ValidationError):
            parse_rule({"rule_type": "WEEKEND_OR_HOLIDAY", "rule_code": "w", "outcome": "FAIL"})


class TestApprovalThreshold:
    @pytest.mark.parametrize(
        ("amount", "expected"),
        [
            ("500.00", (RuleResult.PASS, RuleReason.BELOW_APPROVAL_THRESHOLD)),
            ("500.01", (RuleResult.WARN, RuleReason.APPROVAL_REQUIRED)),
        ],
    )
    def test_boundary(self, amount: str, expected: tuple[RuleResult, RuleReason]) -> None:
        assert run(approval(), ctx(amount)) == expected

    def test_over_threshold_names_the_approver(self) -> None:
        outcome = evaluate_rule(parse_rule(approval(approval_level="FINANCE")), ctx("900"))
        assert outcome.approval_level is ApprovalLevel.FINANCE
        assert outcome.message == "900 USD is over the finance approval threshold of 500.00 USD."

    def test_pass_carries_no_approval(self) -> None:
        assert evaluate_rule(parse_rule(approval()), ctx("10")).approval_level is None

    def test_applies_to_every_category_unless_narrowed(self) -> None:
        assert run(approval(), ctx("900", category=None))[1] is RuleReason.APPROVAL_REQUIRED
        narrowed = approval(category_codes=["TRAVEL"])
        assert run(narrowed, ctx("900", category="MEALS"))[1] is RuleReason.NOT_APPLICABLE
        assert run(narrowed, ctx("900", category=None))[1] is RuleReason.INPUT_MISSING

    def test_uncovered_currency_requires_the_approval(self) -> None:
        outcome = evaluate_rule(parse_rule(approval()), ctx("1.00", "JPY"))
        assert (outcome.reason, outcome.approval_level) == (
            RuleReason.CURRENCY_NOT_COVERED,
            ApprovalLevel.MANAGER,
        )


class TestSchema:
    @pytest.mark.parametrize(
        "rule",
        [
            meal_limit(limits={"USD": 75}),  # numbers are rejected: amounts are strings
            meal_limit(limits={"USD": "-1"}),
            meal_limit(limits={"USD": "1.00001"}),
            meal_limit(limits={"usd": "75"}),
            meal_limit(limits={"XXX": "75"}),
            meal_limit(limits={}),
            meal_limit(category_codes=[]),
            meal_limit(category_codes=["meals"]),
            meal_limit(category_codes=["MEALS", "MEALS"]),
            meal_limit(outcome="PASS"),
            meal_limit(rule_code="has space"),
            meal_limit(rule_code=""),
            meal_limit(extra="x"),  # unknown keys are rejected
            meal_limit(rule_type="RUN_SCRIPT"),  # no arbitrary rule types, ever
            {
                "rule_type": "EXPENSE_AGE_LIMIT",
                "rule_code": "a",
                "max_age_days": "90",
                "outcome": "WARN",
            },
            {
                "rule_type": "EXPENSE_AGE_LIMIT",
                "rule_code": "a",
                "max_age_days": 0,
                "outcome": "WARN",
            },
            {
                "rule_type": "WEEKEND_OR_HOLIDAY",
                "rule_code": "w",
                "weekend_days": [],
                "holidays": [],
            },
            {"rule_type": "WEEKEND_OR_HOLIDAY", "rule_code": "w", "weekend_days": [8]},
            approval(approval_level="CEO"),
        ],
    )
    def test_invalid_rules_are_rejected(self, rule: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            parse_rule(rule)

    def test_round_trip(self) -> None:
        rule = parse_rule(meal_limit(approval_level="MANAGER", description=" Meals cap "))
        stored = rule_json(rule)
        assert stored["description"] == "Meals cap"
        assert parse_rule(stored) == rule


def test_policy_evaluates_every_rule_and_reports_the_worst() -> None:
    rules = [
        parse_rule(meal_limit()),
        parse_rule(approval(limits={"USD": "40"})),
        parse_rule(
            {
                "rule_type": "DISALLOWED_CATEGORY",
                "rule_code": "no-gifts",
                "category_codes": ["GIFTS"],
            }
        ),
    ]
    evaluation = evaluate_policy(rules, ctx("48.27"))
    assert [o.result for o in evaluation.outcomes] == [
        RuleResult.PASS,
        RuleResult.WARN,
        RuleResult.PASS,
    ]
    assert evaluation.status is RuleResult.WARN
    assert evaluation.required_approvals == (ApprovalLevel.MANAGER,)
    assert evaluate_policy([], ctx()).status is RuleResult.PASS


def test_worst() -> None:
    assert worst([RuleResult.PASS, RuleResult.FAIL, RuleResult.WARN]) is RuleResult.FAIL
    assert worst([]) is RuleResult.PASS
