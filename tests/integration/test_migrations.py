import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.persistence.db import create_db_engine
from tests.conftest import PROJECT_ROOT, alembic_config

APPLICATION_TABLES = {
    "receipts",
    "processing_jobs",
    "audit_events",
    "receipt_extractions",
    "expense_categories",
    "merchant_category_mappings",
    "expense_drafts",
    "expense_draft_revisions",
    "category_recommendations",
    "policy_sets",
    "policy_rules",
    "expense_assessments",
    "policy_rule_results",
    "duplicate_findings",
    "approver_assignments",
    "expense_claims",
    "approval_requests",
    "approval_actions",
    "notification_outbox",
    "export_jobs",
    "expense_claim_items",
    "organizations",
    "users",
    "password_credentials",
    "user_identities",
    "auth_links",
    "user_sessions",
    "oidc_login_requests",
}
MUTATION_GUARDS = (
    "audit_events_reject_mutation",
    "receipt_extractions_reject_mutation",
    "expense_evidence_reject_mutation",
    "policy_sets_guard_content",
)


def test_migration_history_has_single_head() -> None:
    script = ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "alembic.ini")))
    assert len(script.get_heads()) == 1


@pytest.mark.postgres
def test_upgrade_head_then_downgrade_base(migrated_postgres_url: str) -> None:
    config = alembic_config(migrated_postgres_url)
    head = ScriptDirectory.from_config(config).get_current_head()
    engine = create_db_engine(migrated_postgres_url)
    try:
        command.upgrade(config, "head")
        with engine.connect() as connection:
            version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert version == head
        assert set(inspect(engine).get_table_names()) >= APPLICATION_TABLES

        command.downgrade(config, "base")
        with engine.connect() as connection:
            remaining = connection.execute(text("SELECT count(*) FROM alembic_version")).scalar()
            functions = connection.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = ANY(:names)"),
                {"names": list(MUTATION_GUARDS)},
            ).scalar()
        assert remaining == 0
        assert APPLICATION_TABLES.isdisjoint(inspect(engine).get_table_names())
        assert functions == 0
    finally:
        # Other tests share this database through the session-scoped migrated fixture.
        command.upgrade(config, "head")
        engine.dispose()
