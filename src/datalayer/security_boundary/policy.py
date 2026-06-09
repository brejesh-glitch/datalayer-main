"""Privacy tiers and the egress policy they imply.

The privacy tier is declared per engagement and governs what kind of artifact may
cross the Boundary Gateway out of the client environment. RAW_VALUE never crosses
at any tier — that is the framework's invariant.
"""

from __future__ import annotations

from enum import Enum, IntEnum


class PrivacyTier(IntEnum):
    """What the engagement allows to leave the client boundary.

    Tiers are cumulative in capability, but each tier still only permits
    privacy-safe artifact kinds (see ALLOWED_EGRESS).
    """

    METADATA_ONLY = 0   # schema + statistical fingerprints
    ARTIFACTS = 1       # + query logs, dbt/ETL, BI definitions (still no raw values)
    SENSOR = 2          # + sanitized observations from an in-boundary sensor model


class EgressKind(str, Enum):
    """The kind of an artifact attempting to leave the boundary."""

    METADATA = "metadata"            # names, types, constraints
    FINGERPRINT = "fingerprint"      # cardinality, null %, quantiles, patterns
    TABLE_FINGERPRINT = "table_fingerprint"  # statistical summary of an entire table
    AGGREGATE = "aggregate"          # counts/ratios that reveal no individual row
    ARTIFACT_FACT = "artifact_fact"  # a fact derived from logs/ETL/BI (not the raw artifact)
    SENSOR_OBSERVATION = "sensor_observation"  # sanitized structured output from sensor
    RAW_VALUE = "raw_value"          # actual data — NEVER permitted


# Which egress kinds each tier permits. RAW_VALUE is absent from every set.
ALLOWED_EGRESS: dict[PrivacyTier, frozenset[EgressKind]] = {
    PrivacyTier.METADATA_ONLY: frozenset(
        {EgressKind.METADATA, EgressKind.FINGERPRINT, EgressKind.TABLE_FINGERPRINT, EgressKind.AGGREGATE}
    ),
    PrivacyTier.ARTIFACTS: frozenset(
        {
            EgressKind.METADATA,
            EgressKind.FINGERPRINT,
            EgressKind.TABLE_FINGERPRINT,
            EgressKind.AGGREGATE,
            EgressKind.ARTIFACT_FACT,
        }
    ),
    PrivacyTier.SENSOR: frozenset(
        {
            EgressKind.METADATA,
            EgressKind.FINGERPRINT,
            EgressKind.TABLE_FINGERPRINT,
            EgressKind.AGGREGATE,
            EgressKind.ARTIFACT_FACT,
            EgressKind.SENSOR_OBSERVATION,
        }
    ),
}
