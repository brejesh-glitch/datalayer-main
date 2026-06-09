"""LLM hypothesizer — the hosted "brain", behind the same Hypothesizer protocol.

For the cryptic columns heuristics can't crack. It reasons over the SAME
privacy-safe evidence (names, types, fingerprints, inclusion dependencies) — never
raw values — and proposes claims with a rationale.

It is provider-agnostic: you inject a `client` callable that takes a prompt and
returns the model's text. That keeps this testable with a deterministic fake (CI
needs no API key) and lets any provider be wired in. To use Gemini, pass a
client that calls the SDK; see README.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Protocol

from datalayer.metadata_setup.types import EvidenceBundle
from datalayer.metadata_setup.inference.confidence import noisy_or
from datalayer.metadata_setup.inference.hypothesizer import (
    FINANCIAL_TYPES,
    FK_PROPOSAL_COVERAGE,
    PATTERN_RATIO_FLOOR,
)
from datalayer.metadata_setup.inference.patterns import TYPE_TO_PATTERNS
from datalayer.prompts import INFERENCE_SYSTEM_PROMPT
from datalayer.metadata_setup.ledger.models import Claim, Evidence, EvidenceSource, PiiClass

# An LLM's self-reported confidence is a *single, self-graded* signal — exactly the
# "confident-but-wrong label" the evidence ledger exists to guard against (golden
# rule 3). So we cap what an uncorroborated LLM claim can reach: it stays below the
# auto-confirm/sign-off threshold until an *independent* structural signal (a value
# pattern, an inclusion dependency) agrees. The LLM becomes one more signal fused
# with the others, never the confidence itself.
LLM_SINGLE_SIGNAL_CAP = 0.65

_log = logging.getLogger(__name__)


class LLMClient(Protocol):
    def __call__(self, system: str, user: str) -> str:
        ...


def _evidence_payload(bundle: EvidenceBundle) -> str:
    cols = [
        {
            "target": fp.target,
            "declared_type": fp.declared_type,
            "null_pct": round(fp.null_pct, 3),
            "distinct_ratio": round(fp.distinct_ratio, 3),
            "is_unique": fp.is_unique,
            "primary_key": fp.primary_key,
            "pattern_matches": fp.pattern_matches,
        }
        for fp in bundle.fingerprints
    ]
    deps = [
        {"lhs": d.lhs, "rhs": d.rhs, "coverage": d.coverage, "rhs_unique": d.rhs_unique}
        for d in bundle.inclusion_dependencies
    ]
    return json.dumps({"columns": cols, "inclusion_dependencies": deps}, indent=2)


# Keys a model might wrap the array under instead of returning a bare array.
_ARRAY_WRAPPER_KEYS = ("columns", "results", "claims", "data", "items", "output")

_FENCE_RE = re.compile(r"\A\s*```[a-zA-Z0-9_-]*\s*(.*?)\s*```\s*\Z", re.DOTALL)
_TRAILING_COMMA_RE = re.compile(r",(\s*[\]}])")


def _strip_code_fences(text: str) -> str:
    """Unwrap a ```json ... ``` (or bare ```) markdown block if the whole reply is one."""
    m = _FENCE_RE.match(text)
    return m.group(1) if m else text


def _loads_lenient(text: str) -> object | None:
    """json.loads, retried once with trailing commas stripped. None if unparseable."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        try:
            return json.loads(_TRAILING_COMMA_RE.sub(r"\1", text))
        except json.JSONDecodeError:
            return None


def _first_balanced(text: str, open_ch: str, close_ch: str) -> str | None:
    """First balanced ``open_ch..close_ch`` span, honouring string literals/escapes.

    A balanced scan (not a greedy regex) so a wrapper with several arrays, or an
    array inside prose, is extracted correctly rather than over-matching.
    """
    start = text.find(open_ch)
    if start == -1:
        return None
    depth = 0
    in_str = escape = False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _coerce_to_list(data: object) -> list[dict[str, object]]:
    """Reduce a parsed JSON value to a list of column objects.

    Accepts a bare array, a single column object, or a wrapper object that holds the
    array under a likely key (or any sole list value). Non-dict entries are dropped.
    """
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in _ARRAY_WRAPPER_KEYS:
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
        if "target" in data:  # the dict is itself a single column claim
            return [data]
        for val in data.values():  # last resort: the only list-valued field
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    raise ValueError("LLM response contained no JSON array of column objects")


def _extract_json_array(text: str) -> list[dict[str, object]]:
    """Pull the column array out of a real-world LLM reply.

    Tolerates: surrounding prose, ```` ```json ```` fences, a wrapper object
    (`{"columns": [...]}`), a single bare object, and trailing commas.
    """
    text = _strip_code_fences(text.strip())
    data = _loads_lenient(text)  # whole reply is JSON (array or wrapper)
    if data is not None:
        return _coerce_to_list(data)
    span = _first_balanced(text, "[", "]")  # an array embedded in prose
    if span is not None:
        arr = _loads_lenient(span)
        if isinstance(arr, list):
            dicts = [x for x in arr if isinstance(x, dict)]
            if dicts:  # a non-dict array (e.g. a prose ["a","b"]) isn't claims — keep looking
                return dicts
    span = _first_balanced(text, "{", "}")  # a wrapper object embedded in prose
    if span is not None:
        obj = _loads_lenient(span)
        if obj is not None:
            return _coerce_to_list(obj)
    raise ValueError("LLM response contained no parseable JSON array")


def _extract_json_object(text: str) -> dict[str, object]:
    """Pull a single JSON object out of a real-world LLM reply.

    Same drift tolerance as `_extract_json_array` (prose, ```` ```json ```` fences,
    trailing commas), but for a lone object rather than an array.
    """
    text = _strip_code_fences(text.strip())
    data = _loads_lenient(text)
    if isinstance(data, dict):
        return data
    span = _first_balanced(text, "{", "}")
    if span is not None:
        obj = _loads_lenient(span)
        if isinstance(obj, dict):
            return obj
    raise ValueError("LLM response contained no parseable JSON object")


def _safe_confidence(value: object, default: float = 0.5) -> float:
    """Clamp a model-reported confidence to [0,1]; tolerate strings/None/NaN."""
    try:
        c = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if c != c:  # NaN
        return default
    return max(0.0, min(1.0, c))


def make_gemini_client(model: str = "gemini-2.5-flash") -> LLMClient:
    """Build a Gemini-backed `LLMClient` (lazy import; SDK is not a hard dep).

    Requires `pip install google-genai` and `GEMINI_API_KEY` or `GOOGLE_API_KEY`.
    """
    import os
    from pathlib import Path

    # Load .env candidates if not already present in os.environ
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        candidates = [Path(".env")]
        try:
            current = Path(__file__).resolve().parent
            for _ in range(5):
                candidates.append(current / ".env")
                if current.parent == current:
                    break
                current = current.parent
        except Exception:
            pass
        for p in candidates:
            if p.is_file():
                try:
                    for line in p.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if not line or line.startswith("#"):
                            continue
                        if "=" in line:
                            k, v = line.split("=", 1)
                            v = v.strip().strip('"').strip("'")
                            os.environ.setdefault(k.strip(), v)
                    break
                except Exception:
                    pass

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "the LLM brain needs the Google GenAI SDK: pip install google-genai"
        ) from exc

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    client_instance = genai.Client(api_key=api_key)

    def client(system: str, user: str) -> str:  # pragma: no cover
        # Detect if JSON is requested, but do not trigger if it is a negative constraint
        system_lower = system.lower()
        user_lower = user.lower()
        is_negative = (
            "do not return json" in system_lower
            or "do not wrap output in json" in system_lower
            or "not return json" in system_lower
        )
        mime_type = (
            "application/json"
            if ("json" in system_lower or "json" in user_lower) and not is_negative
            else "text/plain"
        )
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type=mime_type,
        )
        response = client_instance.models.generate_content(
            model=model,
            contents=user,
            config=config,
        )
        return response.text or ""

    return client


class LLMHypothesizer:
    def __init__(self, client: LLMClient, system_prompt: str = INFERENCE_SYSTEM_PROMPT) -> None:
        self.client = client
        self.system_prompt = system_prompt

    def hypothesize(self, bundle: EvidenceBundle) -> list[Claim]:
        raw = self.client(self.system_prompt, _evidence_payload(bundle))
        claims: list[Claim] = []
        for item in _extract_json_array(raw):
            claim = self._to_claim(item, bundle)
            if claim is not None:  # malformed/targetless items are skipped, not fatal
                claims.append(claim)
        return claims

    def _to_claim(self, item: dict[str, object], bundle: EvidenceBundle) -> Claim | None:
        target = str(item.get("target", "")).strip()
        if not target:  # a claim with no column to attach to is meaningless — drop it
            return None
        stype = str(item.get("semantic_type", "unknown")).strip() or "unknown"
        reported = _safe_confidence(item.get("confidence"))
        attrs: dict[str, object] = {"semantic_type": stype}
        if item.get("references"):
            attrs["references"] = item["references"]
        if stype in FINANCIAL_TYPES:
            attrs["high_stakes"] = True
        try:
            pii = PiiClass(str(item.get("pii_class", "unknown")))
        except ValueError:
            pii = PiiClass.UNKNOWN

        # The LLM is one capped signal; independent structural evidence is what lets a
        # claim's confidence climb past the cap.
        llm_weight = min(reported, LLM_SINGLE_SIGNAL_CAP)
        evidence = [
            Evidence(EvidenceSource.LLM_RATIONALE, str(item.get("rationale", "")),
                     weight=llm_weight)
        ]
        evidence.extend(self._corroboration(target, stype, attrs, bundle))
        return Claim(
            target=target,
            attributes=attrs,
            confidence=noisy_or(e.weight for e in evidence),
            evidence=evidence,
            pii_class=pii,
        )

    def _corroboration(
        self, target: str, stype: str, attrs: dict[str, object], bundle: EvidenceBundle
    ) -> list[Evidence]:
        """Independent structural signals from the (privacy-safe) bundle that agree
        with the LLM's label. These — not the model's self-assessment — are what can
        push a claim into the auto-confirm band."""
        out: list[Evidence] = []
        fp = bundle.fingerprint(target)
        if fp is not None:
            for pname in TYPE_TO_PATTERNS.get(stype, []):
                ratio = fp.pattern_matches.get(pname, 0.0)
                if ratio >= PATTERN_RATIO_FLOOR:
                    out.append(Evidence(
                        EvidenceSource.PATTERN_SIGNATURE,
                        f"{ratio:.0%} of values match {pname}",
                        weight=0.85 if ratio >= 0.95 else round(ratio * 0.8, 4),
                    ))
                    break
        if stype == "foreign_key" and attrs.get("references"):
            for dep in bundle.inclusion_dependencies:
                if dep.lhs == target and dep.rhs_unique and dep.coverage >= FK_PROPOSAL_COVERAGE:
                    out.append(Evidence(
                        EvidenceSource.INCLUSION_DEPENDENCY,
                        f"{dep.coverage:.0%} of {dep.lhs} values ⊆ {dep.rhs} (unique)",
                        weight=min(0.9, dep.coverage),
                    ))
                    break
        return out
