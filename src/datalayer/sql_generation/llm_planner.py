"""LLM planner — turns a free-form question into a QueryPlan, for questions the
keyword `HeuristicPlanner` can't map.

It mirrors `inference/llm.py`: a provider-agnostic injected `client` callable, so it
is testable with a deterministic fake (no API key) and any provider can be wired in.

Privacy + safety:
- The prompt carries ONLY the semantic layer's metadata (entity/field names, metric
  and dimension definitions, relationships) — never any data values. The semantic
  layer is metadata by construction.
- The model does not write SQL and cannot invent fields. It *selects among* the
  metrics/dimensions/entities it was given, by name; if it references anything not in
  the layer, the planner returns None (the agent then refuses). This keeps the
  "answer from confirmed knowledge or not at all" property the heuristic planner has.
"""

from __future__ import annotations

import json

from datalayer.metadata_setup.inference.llm import LLMClient, _extract_json_object
from datalayer.sql_generation.models import QueryPlan
from datalayer.sql_generation.semantic.models import Dimension, Metric, SemanticLayer

# The system prompt sent to the LLM for semantic-layer-based query planning.
# Key constraints enforced in plain English:
#   1. The model ONLY selects from provided metrics/dimensions — it cannot invent fields.
#   2. The output MUST be a JSON object (no SQL, no prose).
#   3. If no metric/dimension matches, the model responds {"aggregation": null} which
#      causes the planner to return None and the agent to refuse rather than guess.
PLANNER_SYSTEM_PROMPT = (
    "You translate a business question into a query plan over a PREDEFINED semantic "
    "layer. You may ONLY reference the metrics, dimensions, and entities given to you, "
    "by their exact `name`. You never write SQL and never invent fields.\n"
    "Respond with ONLY a JSON object with keys: "
    '"aggregation" (one of "sum", "avg", "count"), '
    '"metric" (the name of one provided metric, or null for a count), '
    '"root_entity" (the name of the entity to count, used only when aggregation is '
    '"count"), and "dimensions" (a list of provided dimension names to group by, may '
    "be empty). If the question cannot be answered from the provided metrics and "
    'dimensions, respond {"aggregation": null}.'
)


def _layer_payload(question: str, layer: SemanticLayer) -> str:
    """Serialise *layer* metadata and *question* into a JSON string for the LLM.

    Privacy note: only *names*, *semantic types*, and *relationship keys* are
    sent — never any actual data values.  The semantic layer is metadata by
    construction so this call is safe to make to an external LLM provider.

    Args:
        question: The user's natural-language question (sent so the model has
                  context about what is being asked).
        layer:    The confirmed semantic layer describing the database schema.

    Returns:
        A pretty-printed JSON string ready to use as the LLM user prompt.
    """
    return json.dumps(
        {
            "question": question,
            # Entity definitions: table names, primary keys, and column types
            "entities": [
                {
                    "name": e.name,
                    "primary_key": e.primary_key,
                    "fields": [
                        {"name": f.name, "semantic_type": f.semantic_type}
                        for f in e.fields
                    ],
                }
                for e in layer.entities
            ],
            # Metric definitions: what can be aggregated (SUM/AVG)
            "metrics": [
                {"name": m.name, "entity": m.entity, "field": m.field, "kind": m.kind}
                for m in layer.metrics
            ],
            # Dimension definitions: what can be grouped by
            "dimensions": [
                {"name": d.name, "entity": d.entity, "kind": d.kind}
                for d in layer.dimensions
            ],
            # Relationship definitions: foreign-key joins the compiler can use
            "relationships": [
                {
                    "from": f"{r.from_entity}.{r.from_field}",
                    "to": f"{r.to_entity}.{r.to_field}",
                }
                for r in layer.relationships
            ],
        },
        indent=2,
    )


class LLMPlanner:
    """LLM-backed query planner that returns a structured ``QueryPlan``.

    This planner operates in *base mode* (i.e., when a ``SemanticLayer`` YAML
    file is available).  It sends layer metadata to the LLM and asks for a
    JSON response describing the aggregation, metric, and dimensions.  The
    response is then validated against the layer — if the model references
    a metric or dimension that does not exist, ``None`` is returned and the
    agent refuses the question.

    Note: there is a *different* ``LLMPlanner`` in ``planner.py`` that
    generates raw SQL strings (used in integrated mode).  This one generates
    a structured ``QueryPlan`` — keep that distinction in mind when reading
    import paths.

    Args:
        client:        An ``LLMClient`` callable (system_prompt, user_prompt) → str.
        system_prompt: Override the default planning prompt if needed.
    """

    def __init__(self, client: LLMClient, system_prompt: str = PLANNER_SYSTEM_PROMPT) -> None:
        self.client = client
        self.system_prompt = system_prompt

    def plan(self, question: str, layer: SemanticLayer) -> QueryPlan | None:
        """Convert *question* into a ``QueryPlan`` via an LLM call.

        Returns ``None`` (refuse) if the LLM reply is unparseable or references
        unknown metrics/dimensions.

        Args:
            question: The user's natural-language question.
            layer:    The confirmed semantic layer providing valid names.

        Returns:
            A ``QueryPlan`` on success, or ``None`` to signal refusal.
        """
        # Call the LLM with layer metadata as context
        raw = self.client(self.system_prompt, _layer_payload(question, layer))
        try:
            obj = _extract_json_object(raw)
        except ValueError:
            # Unparseable reply — refuse rather than guess
            return None
        return self._to_plan(obj, layer)

    def _to_plan(self, obj: dict[str, object], layer: SemanticLayer) -> QueryPlan | None:
        """Validate the parsed JSON dict and build a ``QueryPlan``.

        Any reference to a metric, dimension, or entity not in *layer* causes
        an immediate ``None`` return — the agent refuses rather than guessing.
        """
        # Validate the aggregation type
        agg = str(obj.get("aggregation", "") or "").lower().strip()
        if agg not in ("sum", "avg", "count"):
            return None  # null aggregation or unrecognised value

        # Resolve dimension names to confirmed Dimension objects
        dimensions = self._resolve_dimensions(obj.get("dimensions"), layer)
        if dimensions is None:  # a named dimension wasn't in the layer
            return None

        if agg == "count":
            # COUNT plans need a root entity; fall back to first dimension's entity
            entity = self._resolve_entity(obj.get("root_entity"), layer)
            if entity is None:
                entity = dimensions[0].entity if dimensions else None
            if entity is None:
                return None
            return QueryPlan("count", entity, None, dimensions)

        # SUM/AVG plans need a confirmed metric
        metric = self._resolve_metric(obj.get("metric"), layer)
        if metric is None:
            return None
        # Trust the metric's kind over the model's aggregation word — the metric
        # definition is the authoritative source of truth.
        return QueryPlan(metric.kind, metric.entity, metric, dimensions)

    def _resolve_dimensions(
        self, raw: object, layer: SemanticLayer
    ) -> list[Dimension] | None:
        if raw is None:
            return []
        names = [raw] if isinstance(raw, str) else raw
        if not isinstance(names, list):
            return None
        out: list[Dimension] = []
        for name in names:
            if not isinstance(name, str):
                return None
            d = self._find(layer.dimensions, name)
            if d is None:
                return None
            out.append(d)
        return out

    def _resolve_metric(self, name: object, layer: SemanticLayer) -> Metric | None:
        if not isinstance(name, str):
            return None
        return self._find(layer.metrics, name)

    def _resolve_entity(self, name: object, layer: SemanticLayer) -> str | None:
        if not isinstance(name, str):
            return None
        e = self._find(layer.entities, name)
        return e.name if e is not None else None

    @staticmethod
    def _find(items, name: str):
        key = name.lower().strip()
        return next((i for i in items if i.name.lower() == key), None)
