"""The agentic loop: Perceive -> Hypothesize -> Verify -> Persist.

The "brain" runs this over privacy-safe evidence only. Every artifact a collector
produces is released through the Boundary Gateway before the brain ever sees it —
so the privacy invariant is enforced in the real data path, not just asserted.
"""

from __future__ import annotations

from datalayer.metadata_setup.base import Collector
from datalayer.metadata_setup.types import (
    ArtifactFact,
    ColumnFingerprint,
    EvidenceBundle,
    InclusionDependency,
    SchemaMetadata,
    SensorObservation,
    TableFingerprint,
)
from datalayer.metadata_setup.escalation import SmeQuestion, build_question_queue
from datalayer.security_boundary.gateway import BoundaryGateway
from datalayer.security_boundary.policy import EgressKind
from datalayer.metadata_setup.inference.corroborate import apply_usage_evidence
from datalayer.metadata_setup.inference.hypothesizer import HeuristicHypothesizer, Hypothesizer
from datalayer.metadata_setup.inference.verifier import Verifier
from datalayer.metadata_setup.ledger.models import Claim
from datalayer.metadata_setup.ledger.store import LedgerStore


class Orchestrator:
    def __init__(
        self,
        collectors: list[Collector],
        gateway: BoundaryGateway,
        ledger: LedgerStore,
        hypothesizer: Hypothesizer | None = None,
        verifier: Verifier | None = None,
    ) -> None:
        self.collectors = collectors
        self.gateway = gateway
        self.ledger = ledger
        self.hypothesizer = hypothesizer or HeuristicHypothesizer()
        self.verifier = verifier or Verifier()

    def perceive(self) -> EvidenceBundle:
        schema: SchemaMetadata | None = None
        table_fingerprints: list[TableFingerprint] = []
        fingerprints: list[ColumnFingerprint] = []
        inclusion: list[InclusionDependency] = []
        artifact_facts: list[ArtifactFact] = []
        sensor_observations: list[SensorObservation] = []
        for collector in self.collectors:
            for artifact in collector.collect():
                payload = self.gateway.release(artifact)  # privacy choke point
                if artifact.kind is EgressKind.METADATA:
                    schema = payload  # type: ignore[assignment]
                elif artifact.kind is EgressKind.TABLE_FINGERPRINT:
                    table_fingerprints = payload  # type: ignore[assignment]
                elif artifact.kind is EgressKind.FINGERPRINT:
                    fingerprints = payload  # type: ignore[assignment]
                elif artifact.kind is EgressKind.AGGREGATE:
                    inclusion = payload  # type: ignore[assignment]
                elif artifact.kind is EgressKind.ARTIFACT_FACT:
                    artifact_facts.extend(payload)  # type: ignore[arg-type]
                elif artifact.kind is EgressKind.SENSOR_OBSERVATION:
                    sensor_observations.extend(payload)  # type: ignore[arg-type]

        # Identify skipped tables
        skipped_tables = set()
        for collector in self.collectors:
            if hasattr(collector, "exclude_tables"):
                skipped_tables.update(collector.exclude_tables)

        root = getattr(self.ledger, "root", None)
        old_tables = []
        old_fingerprints = []
        old_table_fingerprints = []
        old_inclusion = []

        if root is not None and skipped_tables:
            import json
            # Load old schema
            schema_path = root / "schema.json"
            if schema_path.exists():
                try:
                    old_schema_data = json.loads(schema_path.read_text())
                    old_tables = old_schema_data.get("tables", [])
                except Exception:
                    pass
            # Load old profiler
            profiler_path = root / "profiler.json"
            if profiler_path.exists():
                try:
                    old_prof_data = json.loads(profiler_path.read_text())
                    old_fingerprints = old_prof_data.get("fingerprints", [])
                    old_table_fingerprints = old_prof_data.get("table_fingerprints", [])
                    old_inclusion = old_prof_data.get("inclusion_dependencies", [])
                except Exception:
                    pass

        # Handle schema merging
        from datalayer.metadata_setup.types import SchemaMetadata, SchemaTable, SchemaColumn
        if schema is None and old_tables:
            schema = SchemaMetadata(tables=[])

        if schema is not None:
            new_tables = list(schema.tables)
            new_table_names = {t.name for t in new_tables}
            for ot in old_tables:
                t_name = ot.get("name")
                if t_name in skipped_tables and t_name not in new_table_names:
                    cols = [
                        SchemaColumn(
                            name=c["name"],
                            declared_type=c["declared_type"],
                            nullable=c["nullable"],
                            primary_key=c["primary_key"],
                        )
                        for c in ot.get("columns", [])
                    ]
                    new_tables.append(SchemaTable(name=t_name, columns=cols))
            schema = SchemaMetadata(tables=sorted(new_tables, key=lambda x: x.name))

        # Handle profiling merging
        from datalayer.metadata_setup.types import TableFingerprint, ColumnFingerprint
        new_tf_names = {tf.table for tf in table_fingerprints}
        for otf in old_table_fingerprints:
            t_name = otf.get("table")
            if t_name in skipped_tables and t_name not in new_tf_names:
                table_fingerprints.append(
                    TableFingerprint(
                        table=t_name,
                        row_count=otf["row_count"],
                        column_count=otf["column_count"],
                        primary_keys=otf["primary_keys"],
                        density=otf["density"],
                    )
                )

        new_fp_targets = {fp.target for fp in fingerprints}
        for ofp in old_fingerprints:
            t_name = ofp.get("table")
            target = f"{t_name}.{ofp.get('name')}"
            if t_name in skipped_tables and target not in new_fp_targets:
                fingerprints.append(
                    ColumnFingerprint(
                        table=t_name,
                        name=ofp["name"],
                        declared_type=ofp["declared_type"],
                        row_count=ofp["row_count"],
                        null_count=ofp["null_count"],
                        distinct_count=ofp["distinct_count"],
                        primary_key=ofp["primary_key"],
                        min_length=ofp.get("min_length"),
                        max_length=ofp.get("max_length"),
                        pattern_matches=ofp.get("pattern_matches", {}),
                    )
                )

        # Handle inclusion dependencies merging
        from datalayer.metadata_setup.types import InclusionDependency
        new_inc_pairs = {(dep.lhs, dep.rhs) for dep in inclusion}
        for oinc in old_inclusion:
            lhs_table = oinc["lhs"].split(".", 1)[0]
            rhs_table = oinc["rhs"].split(".", 1)[0]
            pair = (oinc["lhs"], oinc["rhs"])
            if lhs_table in skipped_tables and pair not in new_inc_pairs:
                if rhs_table in skipped_tables or rhs_table in new_tf_names:
                    inclusion.append(
                        InclusionDependency(
                            lhs=oinc["lhs"],
                            rhs=oinc["rhs"],
                            coverage=oinc["coverage"],
                            rhs_unique=oinc["rhs_unique"],
                        )
                    )

        if schema is None:
            raise RuntimeError("perceive: no schema metadata collected")

        bundle = EvidenceBundle(
            schema=schema,
            fingerprints=fingerprints,
            inclusion_dependencies=inclusion,
            table_fingerprints=table_fingerprints,
            artifact_facts=artifact_facts,
            sensor_observations=sensor_observations,
        )

        # Write schema, profiler, artifact and unified evidence_bundle structures to output directory if available
        root = getattr(self.ledger, "root", None)
        if root is not None:
            import json
            from dataclasses import asdict
            try:
                schema_path = root / "schema.json"
                schema_path.write_text(json.dumps(asdict(schema), indent=2) + "\n")
            except Exception:
                pass
            try:
                profiler_path = root / "profiler.json"
                profiler_data = {
                    "table_fingerprints": [asdict(tfp) for tfp in table_fingerprints],
                    "fingerprints": [asdict(fp) for fp in fingerprints],
                    "inclusion_dependencies": [asdict(dep) for dep in inclusion],
                }
                profiler_path.write_text(json.dumps(profiler_data, indent=2) + "\n")
            except Exception:
                pass
            try:
                artifacts_path = root / "artifacts.json"
                if artifact_facts or sensor_observations:
                    artifacts_data = {
                        "artifact_facts": [asdict(af) for af in artifact_facts],
                        "sensor_observations": [asdict(so) for so in sensor_observations],
                    }
                    artifacts_path.write_text(json.dumps(artifacts_data, indent=2) + "\n")
                else:
                    if artifacts_path.exists():
                        artifacts_path.unlink()
            except Exception:
                pass
            try:
                bundle_path = root / "evidence_bundle.json"
                bundle_data = asdict(bundle)
                if not bundle_data.get("artifact_facts"):
                    bundle_data.pop("artifact_facts", None)
                if not bundle_data.get("sensor_observations"):
                    bundle_data.pop("sensor_observations", None)
                bundle_path.write_text(json.dumps(bundle_data, indent=2) + "\n")
            except Exception:
                pass

        return bundle

    def hypothesize(self, bundle: EvidenceBundle) -> list[Claim]:
        return self.hypothesizer.hypothesize(bundle)

    def verify(self, claims: list[Claim], bundle: EvidenceBundle) -> list[Claim]:
        return self.verifier.verify(claims, bundle)

    def persist(self, claims: list[Claim]) -> None:
        for claim in claims:
            claim.tier = int(self.gateway.tier)  # provenance: which tier produced it
            self.ledger.upsert(claim)

    def run_pass(self) -> list[Claim]:
        # Create automated timestamped backup of the ledger and dictionary if they exist
        ledger_exists = hasattr(self.ledger, "path") and self.ledger.path.exists()
        dict_path = self.ledger.path.parent / "dictionary.md" if ledger_exists else None
        dict_exists = dict_path is not None and dict_path.exists()

        if ledger_exists or dict_exists:
            import shutil
            from datetime import datetime
            try:
                backup_dir = self.ledger.path.parent / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                
                if ledger_exists:
                    backup_path = backup_dir / f"ledger_backup_{timestamp}.json"
                    shutil.copy2(self.ledger.path, backup_path)
                
                if dict_exists:
                    backup_dict_path = backup_dir / f"dictionary_backup_{timestamp}.md"
                    shutil.copy2(dict_path, backup_dict_path)
            except Exception:
                pass

        # Load existing claims from ledger to identify already processed tables
        existing_claims = self.ledger.all()
        ledger_tables = set()
        for claim in existing_claims:
            table_name = claim.target.split(".", 1)[0]
            ledger_tables.add(table_name)

        # Get all tables currently in the database
        db = None
        for collector in self.collectors:
            if hasattr(collector, "db"):
                db = collector.db
                break
        db_tables = db.tables() if db is not None else []

        # Identify skipped tables
        skipped_tables = set()
        import logging
        _log = logging.getLogger(__name__)
        for table in db_tables:
            if table in ledger_tables:
                msg = f"Table {table} already processed, skipping..."
                print(msg)
                _log.info(msg)
                skipped_tables.add(table)

        # Exclude tables in collectors
        for collector in self.collectors:
            if hasattr(collector, "exclude_tables"):
                collector.exclude_tables = skipped_tables

        # Pass previous fingerprints to ProfilerCollector to allow cross-table inclusion dependencies
        root = getattr(self.ledger, "root", None)
        if root is not None and skipped_tables:
            profiler_path = root / "profiler.json"
            if profiler_path.exists():
                try:
                    import json
                    from datalayer.metadata_setup.types import ColumnFingerprint
                    data = json.loads(profiler_path.read_text())
                    prev_fingerprints = [
                        ColumnFingerprint(
                            table=fp["table"],
                            name=fp["name"],
                            declared_type=fp["declared_type"],
                            row_count=fp["row_count"],
                            null_count=fp["null_count"],
                            distinct_count=fp["distinct_count"],
                            primary_key=fp["primary_key"],
                            min_length=fp.get("min_length"),
                            max_length=fp.get("max_length"),
                            pattern_matches=fp.get("pattern_matches", {}),
                        )
                        for fp in data.get("fingerprints", [])
                    ]
                    for collector in self.collectors:
                        if getattr(collector, "name", None) == "profiler":
                            collector.previous_fingerprints = prev_fingerprints
                except Exception:
                    pass

        bundle = self.perceive()
        claims = self.hypothesize(bundle)
        # Bypassing heavy pipeline analysis: filter out claims for skipped tables
        claims = [c for c in claims if c.target.split(".", 1)[0] not in skipped_tables]

        # Tier-1/Tier-2 corroboration lifts confidence where usage/sensor agree, so it
        # runs before verify (which routes sign-off off the corroborated confidence).
        claims = apply_usage_evidence(claims, bundle)
        verified = self.verify(claims, bundle)
        self.persist(verified)

        # Retrieve skipped active claims to preserve them in active claims set
        skipped_active_claims = []
        for claim in existing_claims:
            t_name = claim.target.split(".", 1)[0]
            if t_name in skipped_tables and t_name in db_tables:
                skipped_active_claims.append(claim)

        # Reconcile stale claims after active claims are persisted
        active_claim_ids = {c.target for c in verified} | {c.target for c in skipped_active_claims}
        self.ledger.reconcile_stale_claims(active_claim_ids)

        return verified + skipped_active_claims

    def question_queue(self, claims: list[Claim]) -> list[SmeQuestion]:
        """Ranked SME questions for the claims still awaiting sign-off."""
        return build_question_queue(claims)
