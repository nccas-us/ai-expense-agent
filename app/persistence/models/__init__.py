"""Importing this package registers every model on Base.metadata (used by Alembic)."""

from app.persistence.models.audit_event import AuditEvent
from app.persistence.models.category_recommendation import CategoryRecommendation
from app.persistence.models.expense_assessment import (
    DuplicateFinding,
    ExpenseAssessment,
    PolicyRuleResult,
)
from app.persistence.models.expense_category import ExpenseCategory, MerchantCategoryMapping
from app.persistence.models.expense_draft import ExpenseDraft, ExpenseDraftRevision
from app.persistence.models.policy_set import PolicyRule, PolicySet
from app.persistence.models.processing_job import ProcessingJob
from app.persistence.models.receipt import Receipt
from app.persistence.models.receipt_extraction import ReceiptExtraction

__all__ = [
    "AuditEvent",
    "CategoryRecommendation",
    "DuplicateFinding",
    "ExpenseAssessment",
    "ExpenseCategory",
    "ExpenseDraft",
    "ExpenseDraftRevision",
    "MerchantCategoryMapping",
    "PolicyRule",
    "PolicyRuleResult",
    "PolicySet",
    "ProcessingJob",
    "Receipt",
    "ReceiptExtraction",
]
