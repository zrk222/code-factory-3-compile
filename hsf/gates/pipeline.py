"""LTAP factory gate: Ingest -> Decide -> Act -> Update -> Audit.

Maps the PRD's four validation gates into the Act stage; Ingest binds the
spec + boundary requirements, Decide fixes the module seam (engine + doctrine),
Update refreshes the receipt + doctrine hash, Audit verifies evidence before
a build may be called shipped. Order fixed, short-circuit on first failure.
"""
from __future__ import annotations
import datetime as _dt
import json
from pathlib import Path
from . import g1_security, g2_syntax, g3_execution, g4_accuracy
from .base import GateResult
from hsf.context.assembler import doctrine_hash
from hsf.telemetry import context_token_report, token_savings

def run_pipeline(source: str, *, spec_schema: dict, smoke_cases: list[dict],
                 golden_cases: list[dict], canary: str | None = None,
                 input_texts: list[str] | None = None,
                 spec_identity: tuple[str, str] | None = None) -> tuple[bool, list[GateResult]]:
    results: list[GateResult] = []
    for gate_fn, kwargs in (
        (g1_security.run, {"canary": canary, "input_texts": input_texts}),
        (g2_syntax.run, {"spec_schema": spec_schema, "spec_identity": spec_identity}),
        (g3_execution.run, {"smoke_cases": smoke_cases, "spec_identity": spec_identity}),
        (g4_accuracy.run, {"golden_cases": golden_cases}),
    ):
        r = gate_fn(source, **kwargs)
        results.append(r)
        if not r.passed:
            return False, results
    return True, results

def write_receipt(out_dir: Path, *, spec_id: str, spec_sha: str, artifact_sha: str,
                  compile_meta: dict, results: list[GateResult], shipped: bool) -> Path:
    """LTAP Update+Audit: receipt-owned evidence; no hand-copied metrics."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meter = {
        "compile": {
            "model_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "exact": True,
            "method": "unspecified_static",
        },
        "runtime": {
            "model_calls_per_tx": 0,
            "tokens_per_tx": 0,
            "exact": True,
            "method": "compiled_static_code",
        },
        **compile_meta.get("token_meter", {}),
    }
    compile_tokens = int(meter.get("compile", {}).get("total_tokens", 0) or 0)
    runtime_tokens = int(meter.get("runtime", {}).get("tokens_per_tx", 0) or 0)
    receipt = {
        "ltap": ["ingest", "decide", "act", "update", "audit"],
        "spec_id": spec_id, "spec_sha": spec_sha, "artifact_sha": artifact_sha,
        **({"spec_file_sha256": compile_meta["spec_file_sha256"]} if "spec_file_sha256" in compile_meta else {}),
        **({"goldens_sha256": compile_meta["goldens_sha256"]} if "goldens_sha256" in compile_meta else {}),
        **({"discovery": compile_meta["discovery"]} if "discovery" in compile_meta else {}),
        "doctrine_hash": doctrine_hash(),
        "engine": compile_meta.get("engine"),
        "attempts": compile_meta.get("attempts", 1),
        **({"remediation": compile_meta["remediation"]} if "remediation" in compile_meta else {}),
        "compiled_at": compile_meta.get("compiled_at"),
        "gates": [r.summary() | {"evidence": r.evidence} for r in results],
        "attribution": next(
            (r.evidence.get("attribution") for r in results
             if r.gate == "accuracy" and r.evidence.get("attribution")),
            None,
        ),
        "token_meter": {
            **meter,
            "context_modules": context_token_report(),
            "savings": token_savings(
                compile_input_tokens=compile_tokens,
                runtime_tokens_per_tx=runtime_tokens,
            ),
        },
        "shipped": shipped,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }
    p = out_dir / f"{spec_id}-{artifact_sha[:12]}.receipt.json"
    try:
        previous = json.loads(p.read_text())
    except (OSError, ValueError):
        previous = None
    volatile = ("compiled_at", "generated_at")
    if isinstance(previous, dict) and ({k: v for k, v in previous.items() if k not in volatile}
                                       == {k: v for k, v in receipt.items() if k not in volatile}):
        return p  # same evidence: a recompile does not rewrite a receipt the harness guard has sealed
    p.write_text(json.dumps(receipt, indent=2, sort_keys=True))
    return p
