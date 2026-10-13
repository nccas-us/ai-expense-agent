from app.integrations.accounting.base import ExpenseExportAdapter
from app.integrations.accounting.mock import MockExportAdapter


def build_export_adapter(name: str) -> ExpenseExportAdapter:
    if name == "mock":
        return MockExportAdapter()
    raise ValueError(f"No export adapter named {name!r}.")
