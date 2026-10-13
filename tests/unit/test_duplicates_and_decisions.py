import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.domain.expenses.categories import CategorySource
from app.domain.expenses.decisions import Decision, DecisionInput, DecisionReason, decide
from app.domain.expenses.drafts import DraftStatus
from app.domain.expenses.duplicates import (
    DEFAULT_DUPLICATE_DETECTION,
    DuplicateEvidence,
    DuplicateMatch,
    DuplicateSignal,
    DuplicateStrength,
    find_duplicates,
    normalize_receipt_number,
)
from app.domain.money import Money
from app.domain.policies.rules import (
    ApprovalLevel,
    PolicyContext,
    evaluate_policy,
    parse_rule,
)

ALICE = uuid.uuid4()
BOB = uuid.uuid4()
DAY = date(2026, 10, 12)


def evidence(**overrides: Any) -> DuplicateEvidence:
    values: dict[str, Any] = {
        "draft_id": uuid.uuid4(),
        "employee_user_id": ALICE,
        "merchant": "Acme Bistro",
        "transaction_date": DAY,
        "amount": Money(Decimal("48.27"), "USD"),
        "receipt_sha256": uuid.uuid4().hex * 2,
        "receipt_number": None,
    }
    values.update(overrides)
    return DuplicateEvidence(**values)


def match(subject: DuplicateEvidence, *candidates: DuplicateEvidence) -> tuple[DuplicateMatch, ...]:
    return find_duplicates(subject, candidates, DEFAULT_DUPLICATE_DETECTION)


def strength(candidate: DuplicateEvidence, subject: DuplicateEvidence | None = None) -> Any:
    found = match(subject or evidence(), candidate)
    return found[0].strength if found else None


class TestDuplicateStrength:
    def test_same_file_is_definitive_whatever_else_differs(self) -> None:
        subject = evidence()
        copy = evidence(
            receipt_sha256=subject.receipt_sha256,
            employee_user_id=BOB,
            merchant=None,
            amount=None,
            transaction_date=None,
        )
        [found] = match(subject, copy)
        assert found.strength is DuplicateStrength.DEFINITIVE
        assert found.signals == (DuplicateSignal.SAME_RECEIPT_FILE,)

    def test_same_receipt_number_at_same_merchant_is_high(self) -> None:
        subject = evidence(receipt_number="INV-0042")
        other = evidence(
            receipt_number="inv 0042",
            merchant="ACME BISTRO",
            amount=Money(Decimal("50.00"), "USD"),
            employee_user_id=BOB,
        )
        assert strength(other, subject) is DuplicateStrength.HIGH

    def test_same_receipt_number_elsewhere_is_not_a_match(self) -> None:
        # Receipt numbers are only unique per merchant.
        subject = evidence(receipt_number="1001", amount=Money(Decimal("1"), "USD"))
        assert strength(evidence(receipt_number="1001", merchant="Other Cafe"), subject) is None

    def test_same_employee_merchant_amount_and_date_is_high(self) -> None:
        assert strength(evidence()) is DuplicateStrength.HIGH

    def test_another_employee_with_same_merchant_amount_and_date_is_medium(self) -> None:
        # e.g. two people each claiming the full shared bill.
        assert strength(evidence(employee_user_id=BOB)) is DuplicateStrength.MEDIUM

    @pytest.mark.parametrize(
        ("days", "expected"),
        [
            (1, DuplicateStrength.MEDIUM),
            (3, DuplicateStrength.MEDIUM),  # the window is inclusive
            (4, None),
            (-3, DuplicateStrength.MEDIUM),
        ],
    )
    def test_near_date_window_boundary(self, days: int, expected: Any) -> None:
        assert strength(evidence(transaction_date=DAY + timedelta(days=days))) is expected

    @pytest.mark.parametrize(
        "different",
        [
            {"merchant": "Acme Bistro #12"},  # no fuzzy matching
            {"merchant": None},
            {"amount": Money(Decimal("48.28"), "USD")},
            {"amount": Money(Decimal("48.27"), "EUR")},
            {"amount": None},
            {"transaction_date": None},
        ],
    )
    def test_one_signal_is_never_enough(self, different: dict[str, Any]) -> None:
        assert strength(evidence(**different)) is None

    def test_amount_scale_does_not_matter(self) -> None:
        assert strength(evidence(amount=Money(Decimal("48.270"), "USD"))) is DuplicateStrength.HIGH

    def test_normalized_merchant_matches(self) -> None:
        assert strength(evidence(merchant="  ACME bistro. ")) is DuplicateStrength.HIGH


def test_matches_are_ordered_by_strength_then_given_order_and_capped() -> None:
    subject = evidence()
    medium = evidence(employee_user_id=BOB)
    high = evidence()
    definitive = evidence(receipt_sha256=subject.receipt_sha256)
    found = match(subject, medium, high, subject, definitive)
    assert [m.candidate_draft_id for m in found] == [
        definitive.draft_id,
        high.draft_id,
        medium.draft_id,
    ]  # the subject itself is skipped
    many = [evidence() for _ in range(15)]
    assert len(match(subject, *many)) == DEFAULT_DUPLICATE_DETECTION.max_findings


@pytest.mark.parametrize(
    ("raw", "key"),
    [("INV-0042", "inv0042"), (" inv 0042 ", "inv0042"), ("#", None), (None, None), ("", None)],
)
def test_receipt_number_normalization(raw: str | None, key: str | None) -> None:
    assert normalize_receipt_number(raw) == key


# --- decision ----------------------------------------------------------------------------

TODAY = date(2026, 10, 14)


def policy(*rules: dict[str, Any], amount: str = "48.27", category: str | None = "MEALS") -> Any:
    return evaluate_policy(
        [parse_rule(rule) for rule in rules],
        PolicyContext(Money(Decimal(amount), "USD"), category, date(2026, 10, 12), TODAY),
    )


MEAL_LIMIT = {
    "rule_type": "CATEGORY_AMOUNT_LIMIT",
    "rule_code": "meal-max",
    "category_codes": ["MEALS"],
    "limits": {"USD": "75.00"},
    "outcome": "WARN",
}
NO_MEALS = {
    "rule_type": "DISALLOWED_CATEGORY",
    "rule_code": "no-meals",
    "category_codes": ["MEALS"],
}
MANAGER_OVER_40 = {
    "rule_type": "APPROVAL_THRESHOLD",
    "rule_code": "mgr",
    "approval_level": "MANAGER",
    "limits": {"USD": "40"},
}


def facts(**overrides: Any) -> DecisionInput:
    values: dict[str, Any] = {
        "draft_status": DraftStatus.READY,
        "category_source": CategorySource.EMPLOYEE,
        "category_active": True,
        "policy": policy(MEAL_LIMIT),
        "duplicates": (),
    }
    values.update(overrides)
    return DecisionInput(**values)


def duplicate(level: DuplicateStrength) -> DuplicateMatch:
    return DuplicateMatch(uuid.uuid4(), level, (DuplicateSignal.SAME_MERCHANT,), 0)


class TestDecision:
    def test_clean_draft_auto_processes(self) -> None:
        result = decide(facts())
        assert (result.decision, result.reasons, result.required_approvals) == (
            Decision.AUTO_PROCESS,
            (),
            (),
        )

    def test_merchant_mapping_counts_as_confirmed(self) -> None:
        assert decide(facts(category_source=CategorySource.MERCHANT_MAPPING)).decision is (
            Decision.AUTO_PROCESS
        )

    @pytest.mark.parametrize(
        ("overrides", "reason"),
        [
            ({"draft_status": DraftStatus.NEEDS_INFO}, DecisionReason.DRAFT_INCOMPLETE),
            ({"policy": None}, DecisionReason.NO_ACTIVE_POLICY),
            ({"policy": policy(MEAL_LIMIT, amount="80")}, DecisionReason.POLICY_WARN),
            ({"policy": policy(MANAGER_OVER_40)}, DecisionReason.APPROVAL_REQUIRED),
            (
                {"duplicates": (duplicate(DuplicateStrength.HIGH),)},
                DecisionReason.POSSIBLE_DUPLICATE,
            ),
            (
                {"duplicates": (duplicate(DuplicateStrength.MEDIUM),)},
                DecisionReason.POSSIBLE_DUPLICATE,
            ),
            ({"category_source": CategorySource.AI}, DecisionReason.CATEGORY_UNCONFIRMED),
            ({"category_active": False}, DecisionReason.CATEGORY_INACTIVE),
        ],
    )
    def test_review_reasons(self, overrides: dict[str, Any], reason: DecisionReason) -> None:
        result = decide(facts(**overrides))
        assert (result.decision, result.reasons) == (Decision.REVIEW, (reason,))

    def test_approval_levels_are_reported(self) -> None:
        result = decide(facts(policy=policy(MANAGER_OVER_40)))
        assert result.required_approvals == (ApprovalLevel.MANAGER,)

    def test_policy_fail_recommends_rejection(self) -> None:
        result = decide(facts(policy=policy(NO_MEALS)))
        assert (result.decision, result.reasons) == (
            Decision.REJECT_RECOMMENDATION,
            (DecisionReason.POLICY_FAIL,),
        )

    def test_definitive_duplicate_recommends_rejection(self) -> None:
        result = decide(facts(duplicates=(duplicate(DuplicateStrength.DEFINITIVE),)))
        assert result.decision is Decision.REJECT_RECOMMENDATION
        assert result.reasons == (DecisionReason.DUPLICATE_RECEIPT,)

    def test_every_reason_is_reported(self) -> None:
        result = decide(
            facts(
                draft_status=DraftStatus.NEEDS_INFO,
                category_source=CategorySource.AI,
                policy=policy(NO_MEALS, MEAL_LIMIT, MANAGER_OVER_40, amount="90"),
                duplicates=(duplicate(DuplicateStrength.MEDIUM),),
            )
        )
        assert result.decision is Decision.REJECT_RECOMMENDATION
        assert result.reasons == (
            DecisionReason.POLICY_FAIL,
            DecisionReason.DRAFT_INCOMPLETE,
            DecisionReason.POLICY_WARN,
            DecisionReason.APPROVAL_REQUIRED,
            DecisionReason.POSSIBLE_DUPLICATE,
            DecisionReason.CATEGORY_UNCONFIRMED,
        )


class TestPolicyFailuresCannotBeOverridden:
    """ROADMAP Phase 4 exit criterion: a confirmed policy failure is never overridden by the
    LLM. The decision has no model input at all; the only AI-influenced fact is the category
    source, and an AI category can only add a review reason, never remove a failure."""

    def test_ai_category_never_softens_a_failure(self) -> None:
        result = decide(facts(category_source=CategorySource.AI, policy=policy(NO_MEALS)))
        assert result.decision is Decision.REJECT_RECOMMENDATION

    def test_ai_category_never_auto_processes(self) -> None:
        assert decide(facts(category_source=CategorySource.AI)).decision is Decision.REVIEW

    def test_decision_input_has_no_model_output(self) -> None:
        fields = set(DecisionInput.__dataclass_fields__)
        assert fields == {
            "draft_status",
            "category_source",
            "category_active",
            "policy",
            "duplicates",
        }
