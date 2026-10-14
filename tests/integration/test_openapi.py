from fastapi.testclient import TestClient


def test_bearer_scheme_is_declared_so_docs_can_authorize(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    schemes = spec["components"]["securitySchemes"]
    [(name, scheme)] = schemes.items()
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"

    secured = {
        (path, method)
        for path, operations in spec["paths"].items()
        for method, operation in operations.items()
        if {name: []} in operation.get("security", [])
    }
    assert ("/api/v1/receipts", "post") in secured
    assert ("/api/v1/receipts/{receipt_id}/extraction", "get") in secured
    assert ("/api/v1/expense-drafts/{draft_id}", "patch") in secured
    assert ("/api/v1/expense-categories", "post") in secured
    assert ("/api/v1/policy-sets/{policy_set_id}/activate", "post") in secured
    assert ("/api/v1/expense-drafts/{draft_id}/assessments", "post") in secured
    assert ("/api/v1/claims/{claim_id}/submit", "post") in secured
    assert ("/api/v1/claims/{claim_id}/items", "post") in secured
    assert ("/api/v1/approval-requests/{approval_request_id}/approve", "post") in secured
    assert ("/api/v1/approver-assignments/{employee_user_id}", "put") in secured
    assert ("/api/v1/claims/{claim_id}/export", "post") in secured
    assert ("/api/v1/me", "get") in secured
    assert ("/api/v1/receipts/{receipt_id}/content", "get") in secured
    assert ("/api/v1/expense-drafts", "get") in secured
    assert ("/api/v1/merchant-category-mappings/{mapping_id}", "delete") in secured
    # Health probes stay unauthenticated.
    assert not {p for p, _ in secured} & {"/api/v1/health", "/api/v1/ready"}
