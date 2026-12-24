"""Opt-in persistent reviews. Keep preparation, dispatch and validation in one backend call."""
from datetime import datetime, timezone
import json
import sqlite3

import httpx

from . import behavioral, connectors, engine, persistent_prompt, preparation_inputs, store
from .domain import parse_patch
from .embed_snapshot import unique_fields
from .preparation import PrepareRequest, PreparationError, _measure
from .resilience import ProviderFailure


class PersistentRequest(PrepareRequest):
    use_ai: bool = False


def skip_reason(prepared, enabled):
    if not enabled:
        return "AI_DISABLED"
    if not prepared.context.mandatory_complete or prepared.summary["status"] not in ("prepared", "degraded"):
        return "MANDATORY_INCOMPLETE"
    return None


def _invalid_number(value):
    raise ValueError("Non-JSON number.")


def _generate(client, generation, diagnostics):
    try:
        text = connectors.generate(client, generation.prompt, schema=generation.schema,
                                   max_output_tokens=generation.size["output_tokens"],
                                   metadata=diagnostics, strict_response=True)
        raw = json.loads(text, object_pairs_hook=unique_fields, parse_constant=_invalid_number)
        if not isinstance(raw, list):
            raise ValueError()
        # Reject escaped unpaired surrogates before persistence or HTTP serialization.
        json.dumps(raw, ensure_ascii=False, allow_nan=False).encode("utf8")
        return raw
    except ProviderFailure as error:
        raise PreparationError(502, "GENERATION_FAILED", str(error), generation="failed",
                               provider_error=error.diagnostic) from None
    except httpx.HTTPError:
        raise PreparationError(502, "GENERATION_FAILED", "Generation delivery uncertain. Check provider usage.",
                               generation="failed") from None
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError, connectors.GeminiRequestError):
        if "request" not in diagnostics:
            raise PreparationError(422, "GEMINI_CONFIGURATION", "Check Gemini model and credentials.",
                                   generation="failed") from None
        raise PreparationError(502, "INVALID_GENERATION", "Invalid or incomplete structured model response.",
                               generation="failed", provider_error=diagnostics["request"]) from None


def _recheck(client, prepared):
    try:
        preparation_inputs.confirm(client, prepared.context.pr.repo, prepared.pin)
    except (connectors.RepositoryMismatch, preparation_inputs.RevisionConflict):
        raise PreparationError(409, "STALE_REVIEW", "PR changed during generation. Result discarded.",
                               generation="discarded", head=prepared.pin.head) from None
    except (ProviderFailure, httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError, RecursionError):
        raise PreparationError(502, "RECHECK_FAILED", "Cannot confirm PR after generation. Result discarded.",
                               generation="discarded", head=prepared.pin.head) from None


def _excerpts(ctx):
    """Expose selected windows in the saved renderer format, preserving indentation."""
    return [dict(id=f"S{i}", path=window["path"], side=window["side"], revision=window["revision"],
                 start=window["start"], end=window["end"],
                 text="\n".join(line.split(" ", 1)[1] for line in window["lines"]))
            for i, window in enumerate(ctx.catalog.excerpts, 1)]


def _report(prepared, diagnostics, results, skipped, timings):
    ctx, summary = prepared.context, prepared.summary
    pr = ctx.pr
    checks, findings, rejected = results
    warnings = list(pr.limitations) + summary["warnings"]
    if skipped:
        warnings.append("Generation skipped. " + skipped)
        diagnostics["missing"] = []
        for outcome in diagnostics["outcomes"]:
            outcome["origin"] = "skipped"
    if rejected:
        warnings.append(f"Discarded {rejected} invalid or duplicate assessment(s).")
    if diagnostics["missing"]:
        warnings.append("Missing assessments require manual review.")
    completed = bool(diagnostics["accepted"] or diagnostics["model_unknown"])
    status = "completed" if completed else "unverified"
    if not ctx.mandatory_complete:
        status = "incomplete"
    files = [parse_patch(f) for f in pr.files]
    for hunk in ctx.report["hunks"]:
        if hunk["base_path"] != hunk["head_path"]:
            files[hunk["file_number"]-1]["previous_path"] = hunk["base_path"]
    return dict(**pr.model_dump(exclude={"sources", "files", "limitations"}),
                id=ctx.catalog.review_id, created=datetime.now(timezone.utc).isoformat(),
                source="github", workflow="persistent", status=status, engine="Evidence only" if skipped else "Gemini",
                target_tip=prepared.pin.target_tip, comparison_base=pr.base,
                files=files, context=_excerpts(ctx), indexed=sum(s["files"] for s in summary["indexing"].values()),
                checks=checks, findings=findings, rejected=rejected, warnings=warnings,
                retrieval=summary["retrieval"]["strategy"], top_k=summary["retrieval"]["top_k"],
                preparation_status=summary["status"], mandatory_complete=ctx.mandatory_complete,
                generation=dict(status="skipped" if skipped else "received", reason=skipped),
                diagnostics=diagnostics, timings_ms=timings)


class PersistentReviewService:
    def __init__(self, preparation, *, prompt_version=persistent_prompt.VERSION,
                 evidence_format=persistent_prompt.ROWS):
        self.preparation = preparation
        self.prompt_version = persistent_prompt.check_version(prompt_version)
        self.evidence_format = persistent_prompt.check_format(evidence_format)

    def review(self, request: PersistentRequest, *, expected_repository_id=None):
        req = PersistentRequest.model_validate(request)
        inputs = PrepareRequest.model_validate(req.model_dump(exclude={"use_ai"}))
        prepared = self.preparation.prepare(inputs, expected_repository_id=expected_repository_id)
        ctx = prepared.context
        timings = dict(preparation=prepared.summary["timings_ms"])
        version = self.prompt_version
        diagnostics = dict(prompt_version=version, token_usage={}, catalog_size=0)
        if "allocation" in ctx.report:
            diagnostics["allocation"] = ctx.report["allocation"]
        skipped = skip_reason(prepared, req.use_ai)
        raw = []
        if not skipped:
            with _measure(timings, "prompt"):
                generation = persistent_prompt.build(prepared, version=version, evidence_format=self.evidence_format)
                diagnostics["evidence_format"] = self.evidence_format
                diagnostics["prompt_budget"] = generation.size
            if generation.size["estimated_units"] > generation.size["limit"]:
                skipped = "PROMPT_BUDGET_EXCEEDED"
            else:
                ctx = generation.visible
                diagnostics["catalog_size"] = len(ctx.catalog.entries)
                factory = self.preparation.client_factory or httpx.Client
                with factory(timeout=45, follow_redirects=False) as client:
                    with _measure(timings, "generation"):
                        raw = _generate(client, generation, diagnostics)
                    with _measure(timings, "recheck"):
                        _recheck(client, prepared)
        with _measure(timings, "validation"):
            results = engine.validate_persistent(ctx, raw, diagnostics=diagnostics, on_incomplete="unknown",
                                                 with_behavior=version == behavioral.VERSION)
        report = _report(prepared, diagnostics, results, skipped, timings)
        if report["status"] == "completed":
            try:
                store.remember(report)
            except (sqlite3.Error, OSError):
                raise PreparationError(500, "HISTORY_FAILED", "Generation finished but history could not be saved.",
                                       generation="received") from None
        return report
