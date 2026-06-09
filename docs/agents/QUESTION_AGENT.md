# Question Agent Architecture

The `datalayer` Question Agent allows users to ask natural language questions about their data. It operates through a secure, privacy-first multi-agent pipeline that translates questions into SQL, executes them safely, and summarizes the results—**all without exposing raw data to the LLM brains.**

## High-Level Architecture

The pipeline consists of three distinct stages:

1.  **Query Planner (Higher Model):** Translates the user's natural language question into SQL based on the `datalayer` semantic layer.
2.  **SQL Sensor (Tier-2):** A local, restricted sensor that executes the generated SQL within the client boundary, governed by the `BoundaryGateway`.
3.  **Answer Summarizer (Final Model):** Translates the sanitized, aggregated result set into a natural language response for the user.

## Workflow

### 1. Planning (`QueryPlanner`)
*   **Input:** User question + Semantic Layer metadata (tables, relationships, column types).
*   **Process:** The planner (an LLM) generates a SQL query.
*   **Safety:** It only sees the *structure* of the data (metadata), never the *raw content*.

### 2. Secure Execution (`SQLSensor`)
*   **Input:** SQL query from the Planner.
*   **Process:** The local `SQLSensor` receives the query and passes it through the `BoundaryGateway`.
*   **Safety:** The `BoundaryGateway` inspects the query to ensure it only requests aggregates (e.g., `SUM`, `COUNT`, `AVG`) and rejects any attempts to fetch raw rows (`SELECT *`). The raw result is aggregated to meet the small-cell floor before being released to the Summarizer.

### 3. Summarization (`AnswerSummarizer`)
*   **Input:** Sanitized aggregate results.
*   **Process:** A separate LLM takes the numerical/tabular output and generates a human-friendly response.
*   **Safety:** The Summarizer only sees the final, privacy-safe aggregates that have already passed through the `BoundaryGateway`.

## Privacy & Safety Invariants

This architecture strictly adheres to the golden rules defined in `AGENTS.md`:

*   **Privacy-First:** Raw data never leaves the client environment. Only gateway-approved aggregates cross the boundary.
*   **Gateway Governance:** The `BoundaryGateway` acts as the mandatory choke point for all SQL execution.
*   **Semantic Integrity:** The entire pipeline is built upon the `datalayer` compiled semantic layer, ensuring all queries are grounded in verified definitions.

## Status

*   **Design:** Completed.
*   **Implementation:** Pending (Tasks: `QueryPlanner`, `SQLSensor`, `AnswerSummarizer`).
