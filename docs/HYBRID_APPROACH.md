# Hybrid Hypothesizer Approach

The `HybridHypothesizer` in `datalayer` implements a tiered reasoning approach to data understanding, optimizing for both performance and accuracy.

## Overview

Instead of relying solely on expensive LLM calls or potentially incomplete heuristic rules, the hybrid approach combines both strategies:

1.  **Fast Path (Heuristic):** The `HeuristicHypothesizer` acts as the first pass. It is fast, cost-free, and handles approximately 80% of data classification cases.
2.  **Fallback Path (LLM):** For columns or data points where the heuristic provides low confidence (below a configurable threshold), the system automatically falls back to an LLM-based hypothesizer for deeper, context-aware reasoning.

## How it works

The `HybridHypothesizer` orchestrates the process:

1.  **Heuristic Execution:** Runs the `HeuristicHypothesizer` on the provided `EvidenceBundle`.
2.  **Confidence Check:** Evaluates the confidence scores of the generated claims against a defined `threshold` (default: 0.7).
3.  **Fallback Selection:** If any claims fall below the threshold, they are flagged as ambiguous.
4.  **Bundle Pruning:** A restricted `EvidenceBundle` is constructed containing only the necessary data (fingerprints, dependencies, facts, observations) related to the flagged ambiguous targets.
5.  **LLM Reasoning:** The `llm_hypothesizer` processes this restricted bundle.
6.  **Result Merging:** The final results are compiled, prioritizing the high-confidence LLM-generated claims for the ambiguous targets, and retaining the high-confidence heuristic claims for the rest.

## Configuration

The hybrid approach is configurable via the CLI:

```bash
datalayer --brain hybrid
```

The threshold for fallback can be adjusted in the `HybridHypothesizer` constructor:

```python
from datalayer.metadata_setup.inference.hybrid_hypothesizer import HybridHypothesizer
hybrid = HybridHypothesizer(llm_hypothesizer=my_llm, threshold=0.8)
```

## Benefits

*   **Cost Efficiency:** Minimizes LLM usage by only invoking it when heuristics are insufficient.
*   **Performance:** Maintains high throughput by leveraging fast heuristics for the majority of cases.
*   **Robustness:** Combines the speed of static rules with the reasoning capabilities of LLMs for complex or ambiguous data structures.
