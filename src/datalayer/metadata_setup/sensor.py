"""Tier-2 sensor: the brain's in-boundary "eyes" (golden rule 6).

The hosted brain cannot see data. When fingerprints can't resolve a column, the
brain asks a *narrow, structured* question — "do these look like postal codes?" — and
a small, local component answers over the real (in-boundary) values with **sanitized,
structured** output: a match ratio, a few REDACTED examples, the regex it used. The
sensor is a commanded instrument, not a second brain: it does not reason, does not
decide the column's meaning, and never returns a raw value.

`SensorCollector` reads the in-boundary values and hands them to a `Sensor`; only the
resulting `SensorObservation` (`EgressKind.SENSOR_OBSERVATION`) crosses the gateway.
`RegexSensor` is a deterministic reference sensor (a stand-in for a local model) so
the contract is testable without one.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Protocol

from datalayer.metadata_setup.types import SensorObservation
from datalayer.security_boundary.gateway import EgressArtifact
from datalayer.security_boundary.policy import EgressKind
from datalayer.metadata_setup.inference.patterns import TYPE_TO_PATTERNS, VALUE_PATTERNS


@dataclass(frozen=True)
class SensorRequest:
    """A narrow question the brain commands the sensor to answer about one column."""

    target: str                  # "table.column"
    hypothesis_type: str         # the semantic_type the brain is testing
    regex: str | None = None     # an explicit pattern to check; else derived from type
    sample_size: int = 200


def _pattern_for(hypothesis_type: str) -> str | None:
    for pname in TYPE_TO_PATTERNS.get(hypothesis_type, []):
        return VALUE_PATTERNS[pname][0].pattern
    return None


def _redact(value: str) -> str:
    """Preserve shape, drop content: letters -> 'X', digits -> '#'. So "90210-1234"
    becomes "#####-####" — enough to confirm a format, nothing of the actual value."""
    out = []
    for ch in value:
        if ch.isdigit():
            out.append("#")
        elif ch.isalpha():
            out.append("X")
        else:
            out.append(ch)
    return "".join(out)


class Sensor(Protocol):
    def observe(self, request: SensorRequest, values: list[object]) -> SensorObservation:
        ...


class RegexSensor:
    """Reference sensor: matches values against the requested/derived pattern and
    reports a ratio + redacted examples. Deterministic, no reasoning, no raw egress."""

    def __init__(self, match_floor: float = 0.8, max_examples: int = 3) -> None:
        self.match_floor = match_floor
        self.max_examples = max_examples

    def observe(self, request: SensorRequest, values: list[object]) -> SensorObservation:
        pattern = request.regex or _pattern_for(request.hypothesis_type)
        if pattern is None or not values:
            return SensorObservation(
                request.target, request.hypothesis_type, matches=False, match_ratio=0.0,
                regex=pattern,
            )
        rx = re.compile(pattern)
        hits = [str(v) for v in values if rx.fullmatch(str(v))]
        ratio = len(hits) / len(values)
        return SensorObservation(
            target=request.target,
            hypothesis_type=request.hypothesis_type,
            matches=ratio >= self.match_floor,
            match_ratio=round(ratio, 4),
            redacted_examples=[_redact(h) for h in hits[: self.max_examples]],
            regex=pattern,
            weight=round(0.5 + 0.3 * ratio, 4),
        )


class SensorCollector:
    name = "sensor"

    def __init__(
        self,
        connection: sqlite3.Connection,
        requests: list[SensorRequest],
        sensor: Sensor | None = None,
    ) -> None:
        self.connection = connection
        self.requests = requests
        self.sensor = sensor or RegexSensor()

    def collect(self) -> list[EgressArtifact]:
        observations: list[SensorObservation] = []
        for req in self.requests:
            table, _, column = req.target.partition(".")
            if not column:
                continue
            values = [
                r[0]
                for r in self.connection.execute(
                    f'SELECT "{column}" FROM "{table}" '
                    f'WHERE "{column}" IS NOT NULL LIMIT ?',
                    (req.sample_size,),
                )
            ]
            observations.append(self.sensor.observe(req, values))
        return [
            EgressArtifact(
                EgressKind.SENSOR_OBSERVATION, "sensor observations", observations
            )
        ]
