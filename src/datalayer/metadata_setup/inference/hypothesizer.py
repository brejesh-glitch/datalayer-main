"""Hypothesizer — proposes claims from privacy-safe evidence.

This is the Tier-0 *heuristic* hypothesizer: no LLM, no API, no data exposure. It
reasons purely over fingerprints, name tokens, and inclusion dependencies. It is
also the reference implementation of the `Hypothesizer` protocol — a hosted-LLM
hypothesizer can be slotted in later behind the same interface, fed the same
privacy-safe evidence.
"""

from __future__ import annotations

from typing import Protocol

from datalayer.metadata_setup.types import ColumnFingerprint, EvidenceBundle
from datalayer.metadata_setup.inference.confidence import fuse, noisy_or
from datalayer.metadata_setup.inference.patterns import VALUE_PATTERNS, name_hint
from datalayer.metadata_setup.ledger.models import Claim, Evidence, EvidenceSource, PiiClass

FINANCIAL_TYPES = {"currency_amount"}
PATTERN_RATIO_FLOOR = 0.6
# Floor for *proposing* a foreign key from an inclusion dependency. 0.99+ coverage
# auto-confirms (see Verifier); below this floor the overlap is too weak to even
# claim an FK, so the column falls through to ordinary semantic typing.
FK_PROPOSAL_COVERAGE = 0.85
# Name hints and value patterns for the same type are correlated (a column is named
# `email` *because* it holds emails), so they corroborate but must not compound like
# independent signals. See inference.confidence.fuse.
NAME_PATTERN_CORRELATION = 0.5


class Hypothesizer(Protocol):
    def hypothesize(self, bundle: EvidenceBundle) -> list[Claim]:
        ...


def _is_integer(declared_type: str) -> bool:
    return "INT" in declared_type.upper()


def _is_numeric(declared_type: str) -> bool:
    """Any numeric measure type, across dialects: SQLite INTEGER/REAL and Postgres
    integer/bigint/numeric/decimal/double precision/real/money. Used so a number with
    no name/pattern signal falls back to `numeric_measure`, not `free_text`."""
    t = declared_type.upper()
    return any(k in t for k in ("INT", "NUM", "DEC", "REAL", "FLOA", "DOUB", "MONEY"))


class _Candidate:
    __slots__ = ("weights", "sources", "evidence", "pii")

    def __init__(self) -> None:
        self.weights: list[float] = []
        self.sources: list[EvidenceSource] = []
        self.evidence: list[Evidence] = []
        self.pii: PiiClass = PiiClass.NONE

    def confidence(self) -> float:
        """Combine this candidate's evidence, discounting the correlation between a
        name hint and a value-pattern match for the same type so they corroborate
        without double-counting (the central confidence fix)."""
        name = [w for w, s in zip(self.weights, self.sources)
                if s is EvidenceSource.NAME_SIMILARITY]
        pattern = [w for w, s in zip(self.weights, self.sources)
                   if s is EvidenceSource.PATTERN_SIGNATURE]
        other = [w for w, s in zip(self.weights, self.sources)
                 if s not in (EvidenceSource.NAME_SIMILARITY, EvidenceSource.PATTERN_SIGNATURE)]
        groups: list[float] = list(other)
        if name and pattern:
            groups.append(fuse([max(name), max(pattern)], NAME_PATTERN_CORRELATION))
        else:
            groups.extend(name)
            groups.extend(pattern)
        return noisy_or(groups)


class HeuristicHypothesizer:
    def hypothesize(self, bundle: EvidenceBundle) -> list[Claim]:
        fk_targets = self._best_foreign_keys(bundle)
        claims: list[Claim] = []
        for fp in bundle.fingerprints:
            if fp.target in fk_targets and not fp.primary_key:
                claims.append(self._foreign_key_claim(fp, fk_targets[fp.target]))
            else:
                claims.append(self._semantic_claim(fp))
        return claims

    # -- foreign keys ----------------------------------------------------------
    def _is_own_key(self, fp: ColumnFingerprint) -> bool:
        """A table's own surrogate key (unique `id`/`<table>_id`) is a PK, not a FK —
        even when the source carried no PK declaration (e.g. CSVs)."""
        name = fp.name.lower()
        singular = fp.table.lower().rstrip("s")
        return fp.is_unique and name in ("id", f"{fp.table.lower()}_id", f"{singular}_id")

    def _best_foreign_keys(self, bundle: EvidenceBundle):
        best: dict[str, object] = {}
        for dep in bundle.inclusion_dependencies:
            if not dep.rhs_unique or dep.coverage < FK_PROPOSAL_COVERAGE:
                continue
            lhs_fp = bundle.fingerprint(dep.lhs)
            if lhs_fp is not None and self._is_own_key(lhs_fp):
                continue
            cur = best.get(dep.lhs)
            if cur is None or dep.coverage > cur.coverage:  # type: ignore[attr-defined]
                best[dep.lhs] = dep
        return best

    def _foreign_key_claim(self, fp: ColumnFingerprint, dep) -> Claim:
        evidence = [
            Evidence(
                EvidenceSource.INCLUSION_DEPENDENCY,
                f"{dep.coverage:.0%} of {dep.lhs} values ⊆ {dep.rhs} (unique)",
                weight=min(0.9, dep.coverage),
            )
        ]
        rhs_table = dep.rhs.split(".")[0]
        if rhs_table.rstrip("s") in fp.name.lower() or "ref" in fp.name.lower():
            evidence.append(
                Evidence(
                    EvidenceSource.NAME_SIMILARITY,
                    f"name {fp.name!r} references {rhs_table!r}",
                    weight=0.4,
                )
            )
        return Claim(
            target=fp.target,
            attributes={"semantic_type": "foreign_key", "references": dep.rhs},
            confidence=noisy_or(e.weight for e in evidence),
            evidence=evidence,
            pii_class=PiiClass.NONE,
        )

    # -- everything else -------------------------------------------------------
    def _semantic_claim(self, fp: ColumnFingerprint) -> Claim:
        candidates: dict[str, _Candidate] = {}

        def add(stype: str, weight: float, source: EvidenceSource, detail: str,
                pii: PiiClass = PiiClass.NONE) -> None:
            c = candidates.setdefault(stype, _Candidate())
            c.weights.append(weight)
            c.sources.append(source)
            c.evidence.append(Evidence(source, detail, weight=weight))
            if pii.value != PiiClass.NONE.value:
                c.pii = pii

        # 1) name hint
        hint = name_hint(fp.name)
        if hint is not None:
            add(hint.semantic_type, 0.6, EvidenceSource.NAME_SIMILARITY,
                f"name {fp.name!r} suggests {hint.semantic_type}", hint.pii_class)

        # 2) value patterns
        for pname, ratio in fp.pattern_matches.items():
            if ratio < PATTERN_RATIO_FLOOR or pname not in VALUE_PATTERNS:
                continue
            sig = VALUE_PATTERNS[pname][1]
            weight = 0.85 if ratio >= 0.95 else round(ratio * 0.8, 4)
            add(sig.semantic_type, weight, EvidenceSource.PATTERN_SIGNATURE,
                f"{ratio:.0%} of values match {pname}", sig.pii_class)

        # 3) structure
        if fp.primary_key:
            add("identifier", 0.75, EvidenceSource.VALUE_DISTRIBUTION,
                "primary key")
        elif fp.is_unique and _is_integer(fp.declared_type) and fp.name.lower().endswith("id"):
            add("identifier", 0.6, EvidenceSource.VALUE_DISTRIBUTION,
                "unique integer id-named column")
        if 0 < fp.distinct_count <= 2:
            add("boolean_flag", 0.55, EvidenceSource.VALUE_DISTRIBUTION,
                f"only {fp.distinct_count} distinct values")
        elif fp.non_null_count >= 10 and fp.distinct_ratio < 0.1:
            add("categorical_enum", 0.5, EvidenceSource.VALUE_DISTRIBUTION,
                f"low cardinality ({fp.distinct_count} distinct)")

        if not candidates:
            return self._fallback_claim(fp)

        best_type = max(candidates, key=lambda s: candidates[s].confidence())
        best = candidates[best_type]
        attrs: dict[str, object] = {"semantic_type": best_type}
        if best_type in FINANCIAL_TYPES:
            attrs["high_stakes"] = True
        return Claim(
            target=fp.target,
            attributes=attrs,
            confidence=best.confidence(),
            evidence=best.evidence,
            pii_class=best.pii,
        )

    def _fallback_claim(self, fp: ColumnFingerprint) -> Claim:
        stype = "numeric_measure" if _is_numeric(fp.declared_type) else "free_text"
        return Claim(
            target=fp.target,
            attributes={"semantic_type": stype},
            confidence=0.3,
            evidence=[Evidence(EvidenceSource.VALUE_DISTRIBUTION,
                               "no name/pattern signal; typed fallback", weight=0.3)],
            pii_class=PiiClass.UNKNOWN,
        )
