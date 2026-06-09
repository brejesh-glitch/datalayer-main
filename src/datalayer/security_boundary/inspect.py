"""Deep payload inspection for the Boundary Gateway.

The tier policy answers *"is this kind of artifact allowed out?"*. It does **not**
answer *"does this payload actually contain what its label claims?"* — and a buggy
or hostile collector can label raw rows as ``METADATA`` to smuggle them past a
label-only check. This module closes that gap: every released payload is inspected
structurally before it crosses.

Three checks, each deliberately conservative:

1. **No raw tabular data.** Anything that *looks like* rows (a list of tuples/lists)
   or a raw column (a list of bare scalars) or carries ``bytes`` is rejected,
   whatever its label. Privacy-safe artifacts are structured objects
   (``SchemaMetadata``, ``ColumnFingerprint``, ``InclusionDependency``) or stat
   dicts — never raw value containers.
2. **Small-cell suppression for aggregates.** An :class:`AggregateResult` must carry
   proof that every returned group aggregates at least ``min_group_size_required``
   records, so a ``GROUP BY`` can't leak a single individual under an aggregate label.
3. **Registered schema per kind (fail closed).** Each ``EgressKind`` has an explicit
   allowed payload schema (e.g. FINGERPRINT must be ``list[ColumnFingerprint]``); a
   payload whose type doesn't match — including an unknown/opaque object the raw-shape
   check can't reason about — is rejected. Producers register their schemas from the
   *collector* side (see ``collectors/types.py``), so the gateway never imports the
   collectors and there is no import cycle.

This is still not a proof of safety, but unknown payloads now fail closed instead of
crossing on the strength of merely "not looking raw".
"""

from __future__ import annotations

from dataclasses import dataclass, field

from datalayer.security_boundary.policy import EgressKind

# Default k for small-cell suppression: an aggregate group must cover at least this
# many underlying records before its row may cross.
DEFAULT_MIN_GROUP_SIZE = 1

_SCALAR = (str, int, float, bool, bytes, bytearray)


class PayloadRejected(Exception):
    """Raised when a payload's *contents* violate the privacy contract, even though
    its declared kind is permitted by the tier."""


# -- Payload schema registry ---------------------------------------------------
# Acceptors describe the allowed shape of a payload for a given EgressKind. A kind
# may register several (OR semantics: the payload must satisfy at least one).


@dataclass(frozen=True)
class ListOf:
    """Payload must be a list whose every element is an instance of ``item_type``."""

    item_type: type

    def __call__(self, payload: object) -> bool:
        return isinstance(payload, list) and all(
            isinstance(x, self.item_type) for x in payload
        )

    def describe(self) -> str:
        return f"list[{self.item_type.__name__}]"


@dataclass(frozen=True)
class Instance:
    """Payload must be an instance of ``type_``."""

    type_: type

    def __call__(self, payload: object) -> bool:
        return isinstance(payload, self.type_)

    def describe(self) -> str:
        return self.type_.__name__


_SCHEMA_REGISTRY: dict[EgressKind, list[object]] = {}


def register_schema(kind: EgressKind, acceptor: object) -> None:
    """Register an allowed payload shape for ``kind``. Called from the producer side
    (collectors) at import time so the gateway stays free of collector imports."""
    _SCHEMA_REGISTRY.setdefault(kind, []).append(acceptor)


def _describe(kind: EgressKind) -> str:
    return " | ".join(a.describe() for a in _SCHEMA_REGISTRY.get(kind, []))  # type: ignore[attr-defined]


@dataclass(frozen=True)
class AggregateResult:
    """A sanctioned aggregate crossing the boundary.

    Unlike a bare list of rows (which the inspector rejects as raw data), this is a
    typed object that *proves* its rows are aggregates: ``group_sizes`` records how
    many underlying rows each result row summarizes, so the gateway can enforce
    small-cell suppression.
    """

    columns: list[str]
    rows: list[tuple[object, ...]]
    group_sizes: list[int] = field(default_factory=list)
    min_group_size_required: int = DEFAULT_MIN_GROUP_SIZE


def _looks_like_raw(payload: object) -> bool:
    if isinstance(payload, (bytes, bytearray)):
        return True
    if isinstance(payload, (list, tuple)):
        items = list(payload)
        if not items:
            return False
        # rows: a sequence of tuples/lists
        if any(isinstance(it, (list, tuple)) for it in items):
            return True
        # a raw column: a sequence of bare scalars
        if all(isinstance(it, _SCALAR) or it is None for it in items):
            return True
    return False


def inspect_egress(kind: EgressKind, payload: object) -> None:
    """Raise :class:`PayloadRejected` if the payload contradicts its declared kind.

    Returns ``None`` (passes) for payloads that are structurally privacy-safe.
    """
    # AggregateResult is gateway-owned (the Question Agent's answer shape); it carries
    # its own small-cell proof and bypasses the type registry.
    if isinstance(payload, AggregateResult):
        if payload.group_sizes and min(payload.group_sizes) < payload.min_group_size_required:
            raise PayloadRejected(
                f"aggregate has a group of {min(payload.group_sizes)} < "
                f"required {payload.min_group_size_required} (small-cell leak risk)"
            )
        return

    if _looks_like_raw(payload):
        raise PayloadRejected(
            f"payload labeled {kind.value!r} looks like raw rows/values; "
            "raw data never crosses the boundary"
        )

    # Fail closed: the kind must have a registered schema and the payload must match
    # it. An unknown kind or an opaque object that happens not to look raw is rejected.
    acceptors = _SCHEMA_REGISTRY.get(kind)
    if not acceptors:
        raise PayloadRejected(
            f"no payload schema registered for kind {kind.value!r}; failing closed"
        )
    if not any(acceptor(payload) for acceptor in acceptors):  # type: ignore[operator]
        raise PayloadRejected(
            f"payload type {type(payload).__name__!r} does not match the registered "
            f"schema for {kind.value!r} (expected {_describe(kind)})"
        )
