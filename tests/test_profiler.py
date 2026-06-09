"""Tests for the scalable profiler: counts/containment stay exact and pushed into
SQL, while pattern matching reads only a bounded sample."""

import sqlite3

from datalayer.metadata_setup import ProfilerCollector
from datalayer.metadata_setup.types import ColumnFingerprint, InclusionDependency
from datalayer.security_boundary import BoundaryGateway, EgressKind, PrivacyTier


def _emails_db(n: int) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE people (id INTEGER PRIMARY KEY, email TEXT)")
    conn.executemany(
        "INSERT INTO people VALUES (?,?)",
        [(i, f"user{i}@example.com") for i in range(1, n + 1)],
    )
    conn.commit()
    return conn


def _fingerprints(conn, **kw) -> dict[str, ColumnFingerprint]:
    arts = ProfilerCollector(conn, **kw).collect()
    fps = next(a.payload for a in arts if a.kind is EgressKind.FINGERPRINT)
    return {fp.target: fp for fp in fps}


def test_counts_are_exact_even_when_sampled():
    """Sampling only affects pattern ratios; null/distinct/length counts are computed
    in SQL over the whole column and must match the full unsampled run exactly."""
    conn = _emails_db(500)
    sampled = _fingerprints(conn, sample_size=50)["people.email"]
    exact = _fingerprints(conn, exact=True)["people.email"]

    assert sampled.row_count == exact.row_count == 500
    assert sampled.distinct_count == exact.distinct_count == 500
    assert sampled.null_count == exact.null_count == 0
    assert (sampled.min_length, sampled.max_length) == (exact.min_length, exact.max_length)
    # the email pattern is still detected from the sample
    assert sampled.pattern_matches.get("email") == 1.0


def test_sampling_caps_rows_read_for_pattern_matching():
    """A column larger than sample_size must be read with a LIMIT for pattern work,
    and a small one (or exact=True) read in full — proven by tracing the SQL."""
    conn = _emails_db(500)
    issued: list[str] = []
    conn.set_trace_callback(issued.append)

    ProfilerCollector(conn, sample_size=50).collect()
    email_reads = [s for s in issued if 'FROM "people"' in s and '"email"' in s
                   and "DISTINCT" not in s and "COUNT" not in s]
    assert any("LIMIT 50" in s for s in email_reads)  # sampled, not full scan

    issued.clear()
    ProfilerCollector(conn, exact=True).collect()
    email_reads = [s for s in issued if 'FROM "people"' in s and '"email"' in s
                   and "DISTINCT" not in s and "COUNT" not in s]
    assert email_reads and all("LIMIT" not in s for s in email_reads)  # full read


def test_inclusion_dependency_containment_is_exact():
    """Partial containment is computed exactly in SQL: 3 of 4 distinct child values
    point at the parent key -> coverage 0.75."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE parent (id INTEGER PRIMARY KEY);
        CREATE TABLE child  (id INTEGER PRIMARY KEY, parent_ref INTEGER);
        INSERT INTO parent VALUES (1),(2),(3);
        INSERT INTO child  VALUES (10,1),(11,2),(12,3),(13,99);
        """
    )
    conn.commit()
    arts = ProfilerCollector(conn).collect()
    deps: list[InclusionDependency] = next(
        a.payload for a in arts if a.kind is EgressKind.AGGREGATE
    )
    fk = next(d for d in deps if d.lhs == "child.parent_ref" and d.rhs == "parent.id")
    assert fk.coverage == 0.75
    assert fk.rhs_unique is True


def test_high_distinct_lhs_is_not_probed():
    """A column with more distinct values than the cap is not used as a dependency
    LHS, so wide unique columns don't trigger O(cols) containment probes."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE a (id INTEGER PRIMARY KEY, code INTEGER);
        CREATE TABLE b (id INTEGER PRIMARY KEY);
        INSERT INTO a VALUES (1,100),(2,101),(3,102);
        INSERT INTO b VALUES (100),(101),(102);
        """
    )
    conn.commit()
    # cap below a.code's distinct count (3) -> it must not appear as an LHS
    coll = ProfilerCollector(conn)
    import datalayer.metadata_setup.profiler as profiler_mod

    original = profiler_mod._INCLUSION_MAX_DISTINCT
    profiler_mod._INCLUSION_MAX_DISTINCT = 2
    try:
        arts = coll.collect()
    finally:
        profiler_mod._INCLUSION_MAX_DISTINCT = original
    deps = next(a.payload for a in arts if a.kind is EgressKind.AGGREGATE)
    assert all(d.lhs != "a.code" for d in deps)


def test_payload_is_still_privacy_safe():
    """The profiler must emit only fingerprints/dependencies, never raw values."""
    conn = _emails_db(20)
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    for art in ProfilerCollector(conn).collect():
        payload = gw.release(art)  # gateway rejects raw-shaped payloads
        assert payload is not None
