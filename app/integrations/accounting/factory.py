from app.config import Settings
from app.integrations.accounting.base import ExpenseExportAdapter
from app.integrations.accounting.erpnext import ERPNextExportAdapter
from app.integrations.accounting.mock import MockExportAdapter
from app.integrations.accounting.quickbooks import FileTokenStore, QuickBooksExportAdapter


def build_export_adapter(settings: Settings) -> ExpenseExportAdapter:
    """The worker's adapter for EXPORT_ADAPTER (never "none": the worker skips export then)."""
    name = settings.export_adapter
    if name == "mock":
        return MockExportAdapter()
    if name == "erpnext":
        url, key, secret = (
            settings.erpnext_url,
            settings.erpnext_api_key,
            settings.erpnext_api_secret,
        )
        company, credit = settings.erpnext_company, settings.erpnext_credit_account
        if not (url and key and secret and company and credit):
            # Settings validation already refuses this; guard against a hand-built Settings.
            raise ValueError("EXPORT_ADAPTER=erpnext is missing ERPNEXT_* settings.")
        return ERPNextExportAdapter.connect(
            url,
            key.get_secret_value(),
            secret.get_secret_value(),
            company=company,
            credit_account=credit,
            default_cost_center=settings.erpnext_cost_center,
            timeout_seconds=settings.erpnext_timeout_seconds,
        )
    if name == "quickbooks":
        client_id, secret = settings.qbo_client_id, settings.qbo_client_secret
        refresh, realm = settings.qbo_refresh_token, settings.qbo_realm_id
        credit = settings.qbo_credit_account_id
        if not (client_id and secret and refresh and realm and credit):
            raise ValueError("EXPORT_ADAPTER=quickbooks is missing QBO_* settings.")
        return QuickBooksExportAdapter.connect(
            client_id=client_id.get_secret_value(),
            client_secret=secret.get_secret_value(),
            store=FileTokenStore(settings.qbo_token_store_path, refresh.get_secret_value()),
            realm_id=realm,
            environment=settings.qbo_environment,
            credit_account_id=credit,
            timeout_seconds=settings.qbo_timeout_seconds,
        )
    raise ValueError(f"No export adapter named {name!r}.")
