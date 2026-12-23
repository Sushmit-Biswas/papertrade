"""Graduation gate validating QuantCheck AuditReport v1.0.0 before Arena admission."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

SUPPORTED_SCHEMA_MAJOR = "1."
BLOCKING_SEVERITIES = frozenset({"CRITICAL", "HIGH"})


class GraduationResult(BaseModel):
    """Structured decision from the QuantCheck -> PaperTrade Arena gate."""

    admitted: bool
    strategy_name: str = ""
    dataset_id: str = ""
    schema_version: str = ""
    verdict: str = ""
    reasons: list[str] = Field(default_factory=list)
    override_used: bool = False


def verify_quantcheck_report(
    report: dict[str, Any],
    *,
    allow_warning: bool = False,
    allow_unverified: bool = False,
) -> GraduationResult:
    """Validate whether a QuantCheck AuditReport v1.0.0 graduates to PaperTrade Arena.

    By default, only ``verdict == "PASS"`` with zero ``CRITICAL``/``HIGH`` findings
    and a valid ``1.x`` schema version is admitted.
    """
    schema_version = str(report.get("schema_version", ""))
    verdict = str(report.get("verdict", "")).upper()
    meta = report.get("metadata") if isinstance(report.get("metadata"), dict) else {}
    strategy_name = str(meta.get("strategy_name", "") or meta.get("strategy_id", ""))
    dataset_id = str(meta.get("dataset_id", ""))
    findings = report.get("findings") if isinstance(report.get("findings"), list) else []

    reasons: list[str] = []
    if not schema_version.startswith(SUPPORTED_SCHEMA_MAJOR):
        reasons.append(f"Unsupported or missing AuditReport schema_version: {schema_version!r}.")

    allowed_verdicts = {"PASS", "WARNING"} if allow_warning else {"PASS"}
    if verdict not in allowed_verdicts:
        reasons.append(
            f"AuditReport verdict is {verdict or 'MISSING'!r}; required one of {sorted(allowed_verdicts)}."
        )

    blocking = [
        f
        for f in findings
        if isinstance(f, dict) and str(f.get("severity", "")).upper() in BLOCKING_SEVERITIES
    ]
    if blocking:
        rules = sorted({str(f.get("rule_id", "UNKNOWN")) for f in blocking})
        reasons.append(
            f"Report contains {len(blocking)} blocking CRITICAL/HIGH finding(s): {', '.join(rules)}."
        )

    realistic = (
        report.get("realistic_metrics")
        if isinstance(report.get("realistic_metrics"), dict)
        else {}
    )
    if realistic.get("ruin", False):
        reasons.append("Realistic backtest resulted in account ruin.")

    if not reasons:
        return GraduationResult(
            admitted=True,
            strategy_name=strategy_name,
            dataset_id=dataset_id,
            schema_version=schema_version,
            verdict=verdict,
            reasons=["Passed QuantCheck AuditReport graduation gate."],
            override_used=False,
        )

    if allow_unverified:
        return GraduationResult(
            admitted=True,
            strategy_name=strategy_name,
            dataset_id=dataset_id,
            schema_version=schema_version,
            verdict=verdict,
            reasons=[*reasons, "Admitted via explicit allow_unverified override."],
            override_used=True,
        )

    return GraduationResult(
        admitted=False,
        strategy_name=strategy_name,
        dataset_id=dataset_id,
        schema_version=schema_version,
        verdict=verdict,
        reasons=reasons,
        override_used=False,
    )
