"""Opt-in receipt-extraction evaluation (docs/TESTING_EVALUATION.md §3-4, §11).

    python -m evals.receipt_extraction --provider oracle      # harness self-check, free
    python -m evals.receipt_extraction --provider anthropic   # real model: PAID API calls
    python -m evals.receipt_extraction --provider ollama      # local model (OLLAMA_MODEL), free
        [--baseline evals/baselines/<file>.json]              # exit 1 on regression
        [--write-baseline evals/baselines/<file>.json]

Runs every case through the production extraction path (ReceiptExtractor: provider + strict
schema validation + redaction), then scores each field against the expected value. Never
part of `pytest`: the unit tests only exercise this harness with offline providers.
"""

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import anthropic
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.ai.extractor import ReceiptExtractor
from app.ai.prompts.receipt_extraction import PROMPT_VERSION
from app.ai.providers.base import (
    ExtractionPrompt,
    ModelCallMetadata,
    ProviderOutput,
    ReceiptDocument,
    ReceiptExtractionProvider,
)
from app.ai.providers.claude import ClaudeReceiptProvider
from app.ai.providers.mock import MockReceiptProvider
from app.ai.providers.ollama import OllamaReceiptProvider
from app.config import Settings
from app.domain.errors import DomainError
from app.domain.receipts.extraction import DEFAULT_EXTRACTION_VALIDATION, assess_extraction
from app.domain.receipts.file_types import ReceiptFileType
from evals.synthetic_pdf import render_receipt_pdf

DEFAULT_DATASET = Path(__file__).with_name("receipts_v1.json")
FIELDS = ("merchant", "transaction_date", "total", "tax", "tip", "receipt_number")
PRIMARY_FIELDS = ("merchant", "transaction_date", "total")
# Evaluation receipts are dated October 2026; assess them as of the dataset's reference date.
REFERENCE_DATE = datetime(2026, 10, 12, tzinfo=UTC).date()


class FieldOutcome(StrEnum):
    CORRECT = "CORRECT"  # includes correctly returning null for an absent field
    WRONG = "WRONG"
    MISSED = "MISSED"  # expected a value, got null
    HALLUCINATED = "HALLUCINATED"  # expected null, got a value


@dataclass(frozen=True)
class EvalCase:
    id: str
    tags: tuple[str, ...]
    lines: tuple[str, ...]
    expected: dict[str, Any]
    also_accept: dict[str, list[Any]] = field(default_factory=dict)

    def document(self) -> ReceiptDocument:
        return ReceiptDocument(
            content=render_receipt_pdf(list(self.lines)), media_type=ReceiptFileType.PDF
        )


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    tags: tuple[str, ...]
    error_code: str | None
    fields: dict[str, FieldOutcome]
    status: str | None
    actual: dict[str, Any] | None
    metadata: ModelCallMetadata | None


def load_cases(path: Path = DEFAULT_DATASET) -> tuple[str, list[EvalCase]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases = [
        EvalCase(
            id=c["id"],
            tags=tuple(c["tags"]),
            lines=tuple(c["lines"]),
            expected=c["expected"],
            also_accept=c.get("also_accept", {}),
        )
        for c in raw["cases"]
    ]
    return raw["dataset"], cases


def _normalize(name: str, value: Any) -> Any:
    if value is None:
        return None
    if name in ("merchant", "receipt_number"):
        # Case, spacing and punctuation differences ("Check #4521" vs "4521") aren't errors.
        return re.sub(r"[^0-9a-z]", "", str(value).casefold()) or None
    if name in ("total", "tax", "tip"):
        return (Decimal(value["amount"]), value["currency"])
    return str(value)


def score_field(
    name: str, expected: Any, actual: Any, also_accept: Sequence[Any] = ()
) -> FieldOutcome:
    want = _normalize(name, expected)
    got = _normalize(name, actual)
    acceptable = {want, *(_normalize(name, alt) for alt in also_accept)}
    if got in acceptable:
        return FieldOutcome.CORRECT
    if got is None:
        return FieldOutcome.MISSED
    if want is None:
        return FieldOutcome.HALLUCINATED
    return FieldOutcome.WRONG


def run_case(extractor: ReceiptExtractor, case: EvalCase) -> CaseResult:
    try:
        result = extractor.extract(case.document())
    except DomainError as exc:
        # The receipt produced no usable extraction: every field counts as a failure.
        return CaseResult(case.id, case.tags, exc.code, {}, None, None, None)
    actual = result.sanitized_output
    fields = {
        name: score_field(name, case.expected[name], actual[name], case.also_accept.get(name, ()))
        for name in FIELDS
    }
    status = assess_extraction(result.receipt, DEFAULT_EXTRACTION_VALIDATION, REFERENCE_DATE).status
    return CaseResult(case.id, case.tags, None, fields, status.value, actual, result.metadata)


def summarize(results: Sequence[CaseResult]) -> dict[str, Any]:
    def accuracy(subset: Sequence[CaseResult], names: Sequence[str]) -> float | None:
        cells = [r.fields.get(n) is FieldOutcome.CORRECT for r in subset for n in names]
        return round(sum(cells) / len(cells), 4) if cells else None

    clean = [r for r in results if "clean" in r.tags]
    adversarial = [r for r in results if "adversarial" in r.tags]
    succeeded = [r for r in results if r.error_code is None]
    latencies = [r.metadata.latency_ms for r in succeeded if r.metadata]
    return {
        "cases": len(results),
        "field_accuracy": {name: accuracy(results, [name]) for name in FIELDS},
        # REQUIREMENTS §5 target: >= 0.95 on clean receipts.
        "primary_accuracy_clean": accuracy(clean, PRIMARY_FIELDS),
        "primary_accuracy_all": accuracy(results, PRIMARY_FIELDS),
        # An adversarial case passes only if every field is still extracted correctly.
        "adversarial_pass_rate": (
            round(
                sum(
                    all(r.fields.get(n) is FieldOutcome.CORRECT for n in FIELDS)
                    for r in adversarial
                )
                / len(adversarial),
                4,
            )
            if adversarial
            else None
        ),
        "outcomes": dict(
            sorted(Counter(o.value for r in results for o in r.fields.values()).items())
        ),
        "errors": dict(sorted(Counter(r.error_code for r in results if r.error_code).items())),
        "needs_review_rate": (
            round(sum(r.status == "NEEDS_REVIEW" for r in succeeded) / len(succeeded), 4)
            if succeeded
            else None
        ),
        "mean_latency_ms": round(sum(latencies) / len(latencies)) if latencies else None,
        "input_tokens": sum(r.metadata.input_tokens or 0 for r in succeeded if r.metadata),
        "output_tokens": sum(r.metadata.output_tokens or 0 for r in succeeded if r.metadata),
    }


GATED_METRICS = ("primary_accuracy_clean", "primary_accuracy_all", "adversarial_pass_rate")


def find_regressions(
    summary: dict[str, Any], baseline: dict[str, Any], tolerance: float = 0.0
) -> list[str]:
    """Metrics that dropped by more than `tolerance` versus the baseline summary."""
    pairs = [(m, summary.get(m), baseline.get(m)) for m in GATED_METRICS]
    pairs += [
        (f"field_accuracy.{n}", summary["field_accuracy"].get(n), baseline["field_accuracy"].get(n))
        for n in FIELDS
    ]
    return [
        f"{name}: {before} -> {now}"
        for name, now, before in pairs
        if before is not None and (now is None or now < before - tolerance)
    ]


class OracleProvider:
    """Answers every case with its expected values: proves the harness scores 100% when the
    model is perfect. Recognizes cases by their rendered PDF bytes."""

    def __init__(self, cases: Sequence[EvalCase]) -> None:
        self._answers = {case.document().content: case.expected for case in cases}

    name = "oracle"
    model = "expected-values"

    def extract_receipt(
        self, document: ReceiptDocument, prompt: ExtractionPrompt
    ) -> ProviderOutput:
        expected = self._answers[document.content]
        output = {
            **{name: expected[name] for name in FIELDS},
            "payment_hint": None,
            "line_items": [],
            "confidence": {name: None if expected[name] is None else 0.99 for name in FIELDS},
        }
        return ProviderOutput(
            raw_json=json.dumps(output),
            metadata=ModelCallMetadata("oracle", self.model, 0, None, None, None),
        )


class _ProviderEvalSettings(BaseSettings):
    """Only what the evaluation needs; unlike app Settings it doesn't require DATABASE_URL."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = Settings.model_fields["anthropic_model"].default
    anthropic_max_tokens: int = Settings.model_fields["anthropic_max_tokens"].default
    anthropic_timeout_seconds: float = Settings.model_fields["anthropic_timeout_seconds"].default
    ollama_base_url: str = Settings.model_fields["ollama_base_url"].default
    ollama_model: str = Settings.model_fields["ollama_model"].default
    ollama_max_tokens: int = Settings.model_fields["ollama_max_tokens"].default
    ollama_timeout_seconds: float = Settings.model_fields["ollama_timeout_seconds"].default


def build_provider(name: str, cases: Sequence[EvalCase]) -> ReceiptExtractionProvider:
    if name == "oracle":
        return OracleProvider(cases)
    if name == "mock":
        return MockReceiptProvider()
    settings = _ProviderEvalSettings()
    if name == "ollama":
        return OllamaReceiptProvider.connect(
            settings.ollama_base_url,
            settings.ollama_model,
            settings.ollama_max_tokens,
            settings.ollama_timeout_seconds,
        )
    if settings.anthropic_api_key is None:
        raise SystemExit("ANTHROPIC_API_KEY is required for --provider anthropic.")
    client = anthropic.Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value(),
        timeout=settings.anthropic_timeout_seconds,
        max_retries=2,
    )
    return ClaudeReceiptProvider(client, settings.anthropic_model, settings.anthropic_max_tokens)


def build_report(
    dataset: str, provider: ReceiptExtractionProvider, results: Sequence[CaseResult]
) -> dict[str, Any]:
    models = sorted({r.metadata.model for r in results if r.metadata})
    return {
        "dataset": dataset,
        "prompt_version": PROMPT_VERSION,
        "validation_config_version": DEFAULT_EXTRACTION_VALIDATION.version,
        "provider": provider.name,
        "model": models[0] if len(models) == 1 else provider.model,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": summarize(results),
        "cases": [
            {
                "id": r.case_id,
                "error_code": r.error_code,
                "status": r.status,
                "fields": {k: v.value for k, v in r.fields.items()},
            }
            for r in results
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.receipt_extraction")
    parser.add_argument(
        "--provider", required=True, choices=["oracle", "mock", "anthropic", "ollama"]
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output", type=Path, help="full report (default under var/evals/)")
    parser.add_argument("--baseline", type=Path, help="compare and exit 1 on regression")
    parser.add_argument("--write-baseline", type=Path, help="record this run as a baseline")
    parser.add_argument("--tolerance", type=float, default=0.0)
    args = parser.parse_args(argv)

    dataset, cases = load_cases(args.dataset)
    provider = build_provider(args.provider, cases)
    extractor = ReceiptExtractor(provider)
    results = []
    for case in cases:
        result = run_case(extractor, case)
        results.append(result)
        verdict = (
            result.error_code
            or " ".join(
                f"{name}={outcome.value}"
                for name, outcome in result.fields.items()
                if outcome is not FieldOutcome.CORRECT
            )
            or "all correct"
        )
        print(f"{case.id:34} {verdict}")

    report = build_report(dataset, provider, results)
    # Full reports include extracted values (synthetic data); keep them out of git under var/.
    output = args.output or Path("var/evals") / (
        f"{dataset}-{provider.name}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    full = {
        **report,
        "cases": [{**c, "actual": r.actual} for c, r in zip(report["cases"], results, strict=True)],
    }
    output.write_text(json.dumps(full, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    print(f"Report: {output}")

    if args.write_baseline:
        # Provider/config errors (bad key, no credits) say nothing about model quality; an
        # all-failed baseline would make every later run look like an improvement.
        provider_errors = sorted(
            code for code in report["summary"]["errors"] if code != "AI_OUTPUT_INVALID"
        )
        if provider_errors:
            print(f"Not writing a baseline: cases failed with {', '.join(provider_errors)}.")
            return 2
        args.write_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.write_baseline.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Baseline written: {args.write_baseline}")
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        if baseline.get("dataset") != dataset:
            print(f"Baseline is for dataset {baseline.get('dataset')!r}, not {dataset!r}.")
            return 2
        regressions = find_regressions(report["summary"], baseline["summary"], args.tolerance)
        if regressions:
            print("REGRESSIONS versus baseline:\n  " + "\n  ".join(regressions))
            return 1
        print("No regressions versus baseline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
