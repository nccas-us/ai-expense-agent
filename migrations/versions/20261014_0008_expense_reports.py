"""Expense reports: a claim holds many expenses and reimbursement details (ADR-019).

- New `expense_claim_items`: one row per expense (draft) in a report, with the values and
  assessment copied at submission.
- `expense_claims` becomes the report: title, reimbursement method and details, report total;
  the per-expense columns move to the items. Status gains DRAFT (assembled, not submitted).
- Each existing claim becomes a one-expense report with its history; its reimbursement method
  stays empty.
- `approval_requests.assessment_id` goes: a report has one assessment per expense, on the items.

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-14
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DECISIONS = "'AUTO_PROCESS', 'REVIEW', 'REJECT_RECOMMENDATION'"
_STATUS_V2 = (
    "status IN ('PENDING_APPROVAL', 'NEEDS_INFO', 'APPROVED', 'REJECTED', "
    "'EXPORT_PENDING', 'EXPORTED', 'EXPORT_FAILED')"
)
_STATUS_V3 = (
    "status IN ('DRAFT', 'PENDING_APPROVAL', 'NEEDS_INFO', 'APPROVED', 'REJECTED', "
    "'EXPORT_PENDING', 'EXPORTED', 'EXPORT_FAILED')"
)
# Columns that move from expense_claims to expense_claim_items.
_MOVED = (
    "draft_id",
    "receipt_id",
    "draft_version",
    "assessment_id",
    "merchant",
    "transaction_date",
    "amount",
    "category_id",
    "business_purpose",
    "project_code",
    "client_name",
)


def upgrade() -> None:
    op.create_table(
        "expense_claim_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("receipt_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("draft_version", sa.Integer(), nullable=True),
        sa.Column("assessment_id", sa.Uuid(), nullable=True),
        sa.Column("decision", sa.String(length=32), nullable=True),
        sa.Column("merchant", sa.String(length=200), nullable=True),
        sa.Column("transaction_date", sa.Date(), nullable=True),
        sa.Column("amount", sa.Numeric(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("business_purpose", sa.String(length=500), nullable=True),
        sa.Column("project_code", sa.String(length=64), nullable=True),
        sa.Column("client_name", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "amount IS NULL OR (amount > 0 AND abs(amount) < 1e12 AND scale(amount) <= 4)",
            name=op.f("ck_expense_claim_items_amount_valid"),
        ),
        sa.CheckConstraint(
            "currency ~ '^[A-Z]{3}$'", name=op.f("ck_expense_claim_items_currency_iso")
        ),
        sa.CheckConstraint(
            f"decision IN ({_DECISIONS})", name=op.f("ck_expense_claim_items_decision_valid")
        ),
        sa.ForeignKeyConstraint(
            ["assessment_id"],
            ["expense_assessments.id"],
            name=op.f("fk_expense_claim_items_assessment_id_expense_assessments"),
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["expense_categories.id"],
            name=op.f("fk_expense_claim_items_category_id_expense_categories"),
        ),
        sa.ForeignKeyConstraint(
            ["claim_id"],
            ["expense_claims.id"],
            name=op.f("fk_expense_claim_items_claim_id_expense_claims"),
        ),
        sa.ForeignKeyConstraint(
            ["draft_id"],
            ["expense_drafts.id"],
            name=op.f("fk_expense_claim_items_draft_id_expense_drafts"),
        ),
        sa.ForeignKeyConstraint(
            ["receipt_id"],
            ["receipts.id"],
            name=op.f("fk_expense_claim_items_receipt_id_receipts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_expense_claim_items")),
        sa.UniqueConstraint("draft_id", name="uq_expense_claim_items_draft_id"),
    )
    op.create_index(
        "ix_expense_claim_items_claim_position",
        "expense_claim_items",
        ["claim_id", "position"],
        unique=False,
    )

    # Every existing claim becomes a report with its one expense.
    op.execute(
        """
        INSERT INTO expense_claim_items (
            id, organization_id, claim_id, draft_id, receipt_id, position, draft_version,
            assessment_id, decision, merchant, transaction_date, amount, currency, category_id,
            business_purpose, project_code, client_name, created_at)
        SELECT gen_random_uuid(), organization_id, id, draft_id, receipt_id, 0, draft_version,
            assessment_id, decision, merchant, transaction_date, amount, currency, category_id,
            business_purpose, project_code, client_name, created_at
        FROM expense_claims
        """
    )

    for name, column in (
        ("title", sa.String(length=200)),
        ("reimbursement_method", sa.String(length=16)),
        ("zelle_account", sa.String(length=254)),
        ("check_payable_to", sa.String(length=200)),
        ("check_address_line1", sa.String(length=200)),
        ("check_address_line2", sa.String(length=200)),
        ("check_city", sa.String(length=100)),
        ("check_state", sa.String(length=2)),
        ("check_postal_code", sa.String(length=10)),
        ("total_amount", sa.Numeric()),
    ):
        op.add_column("expense_claims", sa.Column(name, column, nullable=True))
    op.execute("UPDATE expense_claims SET title = left(merchant, 200), total_amount = amount")
    op.alter_column("expense_claims", "title", nullable=False)

    for name in _MOVED:  # their FKs, unique and check constraints go with them
        op.drop_column("expense_claims", name)
    for name in ("currency", "decision", "approval_plan_json", "routing_config_version"):
        op.alter_column("expense_claims", name, nullable=True)
    op.alter_column("expense_claims", "submitted_at", nullable=True)

    op.drop_constraint(op.f("ck_expense_claims_status_valid"), "expense_claims", type_="check")
    op.create_check_constraint(op.f("ck_expense_claims_status_valid"), "expense_claims", _STATUS_V3)
    op.drop_constraint(
        op.f("ck_expense_claims_submission_number_positive"), "expense_claims", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_expense_claims_submission_number_non_negative"),
        "expense_claims",
        "submission_number >= 0",
    )
    op.create_check_constraint(
        op.f("ck_expense_claims_total_amount_valid"),
        "expense_claims",
        "total_amount IS NULL OR (total_amount > 0 AND scale(total_amount) <= 4)",
    )
    op.create_check_constraint(
        op.f("ck_expense_claims_reimbursement_method_valid"),
        "expense_claims",
        "reimbursement_method IN ('ZELLE', 'CHECK')",
    )
    op.create_check_constraint(
        op.f("ck_expense_claims_submitted_has_totals"),
        "expense_claims",
        "status = 'DRAFT' OR (submitted_at IS NOT NULL AND total_amount IS NOT NULL "
        "AND currency IS NOT NULL AND decision IS NOT NULL AND approval_plan_json IS NOT NULL)",
    )

    op.drop_column("approval_requests", "assessment_id")


def downgrade() -> None:
    # Only reports that fit the old shape (submitted, exactly one expense) can go back.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM expense_claims c
                WHERE c.status = 'DRAFT'
                   OR (SELECT count(*) FROM expense_claim_items i WHERE i.claim_id = c.id) <> 1
            ) THEN
                RAISE EXCEPTION 'expense reports with other than one submitted expense exist';
            END IF;
        END $$;
        """
    )
    op.add_column("approval_requests", sa.Column("assessment_id", sa.Uuid(), nullable=True))
    op.execute(
        """
        UPDATE approval_requests r SET assessment_id = i.assessment_id
        FROM expense_claim_items i WHERE i.claim_id = r.claim_id
        """
    )
    op.alter_column("approval_requests", "assessment_id", nullable=False)
    op.create_foreign_key(
        op.f("fk_approval_requests_assessment_id_expense_assessments"),
        "approval_requests",
        "expense_assessments",
        ["assessment_id"],
        ["id"],
    )

    for name in (
        "ck_expense_claims_submitted_has_totals",
        "ck_expense_claims_reimbursement_method_valid",
        "ck_expense_claims_total_amount_valid",
        "ck_expense_claims_submission_number_non_negative",
        "ck_expense_claims_status_valid",
    ):
        op.drop_constraint(op.f(name), "expense_claims", type_="check")
    op.create_check_constraint(op.f("ck_expense_claims_status_valid"), "expense_claims", _STATUS_V2)
    op.create_check_constraint(
        op.f("ck_expense_claims_submission_number_positive"),
        "expense_claims",
        "submission_number >= 1",
    )

    columns: dict[str, sa.types.TypeEngine[Any]] = {
        "draft_id": sa.Uuid(),
        "receipt_id": sa.Uuid(),
        "draft_version": sa.Integer(),
        "assessment_id": sa.Uuid(),
        "merchant": sa.String(length=200),
        "transaction_date": sa.Date(),
        "amount": sa.Numeric(),
        "category_id": sa.Uuid(),
        "business_purpose": sa.String(length=500),
        "project_code": sa.String(length=64),
        "client_name": sa.String(length=200),
    }
    for name, column in columns.items():
        op.add_column("expense_claims", sa.Column(name, column, nullable=True))
    op.execute(
        f"""
        UPDATE expense_claims c SET {", ".join(f"{name} = i.{name}" for name in columns)}
        FROM expense_claim_items i WHERE i.claim_id = c.id
        """  # noqa: S608 (column names are constants above)
    )
    for name in columns:
        if name not in ("project_code", "client_name"):
            op.alter_column("expense_claims", name, nullable=False)
    for name in ("currency", "decision", "approval_plan_json", "routing_config_version"):
        op.alter_column("expense_claims", name, nullable=False)
    op.alter_column("expense_claims", "submitted_at", nullable=False)
    op.create_unique_constraint("uq_expense_claims_draft_id", "expense_claims", ["draft_id"])
    for fk_column, target in (
        ("draft_id", "expense_drafts"),
        ("receipt_id", "receipts"),
        ("assessment_id", "expense_assessments"),
        ("category_id", "expense_categories"),
    ):
        op.create_foreign_key(
            op.f(f"fk_expense_claims_{fk_column}_{target}"),
            "expense_claims",
            target,
            [fk_column],
            ["id"],
        )
    op.create_check_constraint(
        op.f("ck_expense_claims_amount_valid"),
        "expense_claims",
        "amount > 0 AND abs(amount) < 1e12 AND scale(amount) <= 4",
    )
    for name in (
        "title",
        "reimbursement_method",
        "zelle_account",
        "check_payable_to",
        "check_address_line1",
        "check_address_line2",
        "check_city",
        "check_state",
        "check_postal_code",
        "total_amount",
    ):
        op.drop_column("expense_claims", name)

    op.drop_index("ix_expense_claim_items_claim_position", table_name="expense_claim_items")
    op.drop_table("expense_claim_items")
