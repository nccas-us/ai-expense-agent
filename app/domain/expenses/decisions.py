"""The expense decision (FR-007, DESIGN §2 Step 7, ADR-014).

Computed only from deterministic facts: the draft's validation status, where its category came
from, the policy evaluation and the duplicate matches. No model output is an input, so a model
can never turn a policy FAIL into anything else. Every applicable reason is reported, not just
the first, so reviewers see the full picture.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.domain.expenses.categories import CategorySource
from app.domain.expenses.drafts import DraftStatus
from app.domain.expenses.duplicates import DuplicateMatch, DuplicateStrength
from app.domain.policies.rules import ApprovalLevel, PolicyEvaluation, RuleResult


class Decision(StrEnum):
    AUTO_PROCESS = "AUTO_PROCESS"
    REVIEW = "REVIEW"
    REJECT_RECOMMENDATION = "REJECT_RECOMMENDATION"


class DecisionReason(StrEnum):
    # REJECT_RECOMMENDATION
    POLICY_FAIL = "POLICY_FAIL"
    DUPLICATE_RECEIPT = "DUPLICATE_RECEIPT"
    # REVIEW
    DRAFT_INCOMPLETE = "DRAFT_INCOMPLETE"
    NO_ACTIVE_POLICY = "NO_ACTIVE_POLICY"
    POLICY_WARN = "POLICY_WARN"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"
    # The category came from the AI and nobody confirmed it. Receipt text could have steered
    # the model toward a category with looser limits (ADR-013), so a person checks.
    CATEGORY_UNCONFIRMED = "CATEGORY_UNCONFIRMED"
    # Deactivated after the draft picked it.
    CATEGORY_INACTIVE = "CATEGORY_INACTIVE"


_REJECT_REASONS = frozenset({DecisionReason.POLICY_FAIL, DecisionReason.DUPLICATE_RECEIPT})


_RANK = {Decision.AUTO_PROCESS: 0, Decision.REVIEW: 1, Decision.REJECT_RECOMMENDATION: 2}


def strictest(decisions: Sequence[Decision]) -> Decision:
    """A report's decision: its most cautious expense decides (ADR-019)."""
    return max(decisions, key=_RANK.__getitem__, default=Decision.REVIEW)


@dataclass(frozen=True)
class DecisionConfig:
    version: str


DEFAULT_DECISION = DecisionConfig(version="decision-v1")


@dataclass(frozen=True)
class DecisionInput:
    draft_status: DraftStatus
    category_source: CategorySource | None
    # None when the draft has no category.
    category_active: bool | None
    # None when the organization has no active policy set.
    policy: PolicyEvaluation | None
    duplicates: Sequence[DuplicateMatch]


@dataclass(frozen=True)
class DecisionResult:
    decision: Decision
    reasons: tuple[DecisionReason, ...]
    required_approvals: tuple[ApprovalLevel, ...]


def decide(facts: DecisionInput, config: DecisionConfig = DEFAULT_DECISION) -> DecisionResult:
    del config  # one version so far; kept so the version is recorded with every decision
    reasons: set[DecisionReason] = set()

    if facts.policy is None:
        reasons.add(DecisionReason.NO_ACTIVE_POLICY)
    else:
        for outcome in facts.policy.outcomes:
            if outcome.result is RuleResult.FAIL:
                reasons.add(DecisionReason.POLICY_FAIL)
            elif outcome.result is RuleResult.WARN:
                reasons.add(
                    DecisionReason.APPROVAL_REQUIRED
                    if outcome.approval_level is not None
                    else DecisionReason.POLICY_WARN
                )

    for match in facts.duplicates:
        reasons.add(
            DecisionReason.DUPLICATE_RECEIPT
            if match.strength is DuplicateStrength.DEFINITIVE
            else DecisionReason.POSSIBLE_DUPLICATE
        )

    if facts.draft_status is not DraftStatus.READY:
        reasons.add(DecisionReason.DRAFT_INCOMPLETE)
    if facts.category_source is CategorySource.AI:
        reasons.add(DecisionReason.CATEGORY_UNCONFIRMED)
    if facts.category_active is False:
        reasons.add(DecisionReason.CATEGORY_INACTIVE)

    if reasons & _REJECT_REASONS:
        decision = Decision.REJECT_RECOMMENDATION
    elif reasons:
        decision = Decision.REVIEW
    else:
        decision = Decision.AUTO_PROCESS
    ordered = tuple(reason for reason in DecisionReason if reason in reasons)
    approvals = facts.policy.required_approvals if facts.policy else ()
    return DecisionResult(decision, ordered, approvals)
