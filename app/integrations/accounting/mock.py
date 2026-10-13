import hashlib

from app.integrations.accounting.base import ApprovedExpenseClaim, ExportResult


class MockExportAdapter:
    """Development adapter: accepts every claim. The reference is derived from the
    idempotency key, so a retried export gets the same reference, as a real target that
    deduplicates by key would return. Refused in production (Settings)."""

    @property
    def name(self) -> str:
        return "mock"

    def export_claim(self, claim: ApprovedExpenseClaim) -> ExportResult:
        digest = hashlib.sha256(claim.idempotency_key.encode()).hexdigest()[:16].upper()
        return ExportResult(external_reference=f"MOCK-{digest}")
