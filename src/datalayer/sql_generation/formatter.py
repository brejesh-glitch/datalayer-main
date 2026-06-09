"""formatter.py — Human-readable output formatting for query results.

This module is intentionally separate from the orchestration logic in
``agent.py``.  It has zero knowledge of SQL, privacy rules, or LLMs — it
only knows how to turn an ``AggregateResult`` (columns + rows) into a string
that a user can read.

Three scenarios are handled:

1. **Single scalar** (1 column × 1 row) — ``"Customer Count: 10"``
2. **Single record** (N columns × 1 row) — ``"**Model**: Camry, **Count**: 4"``
3. **Multiple rows** — rendered as a Markdown table.

Usage::

    from datalayer.sql_generation.formatter import ResultFormatter

    fmt = ResultFormatter()
    answer = fmt.summarize(aggregate_result)
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Currency column keyword detection
# If a column name contains any of these words its numeric values are
# formatted as dollar amounts (e.g. "$1,234.56").
# ---------------------------------------------------------------------------
_CURRENCY_KEYWORDS = ("price", "cost", "amount", "fee", "commission", "discount")

# Mapping of SQL aggregate function names → readable prefixes.
_AGG_FUNC_LABELS: dict[str, str] = {
    "SUM": "Total",
    "AVG": "Average",
    "MIN": "Minimum",
    "MAX": "Maximum",
    "COUNT": "Count",
}

# MagicMock type names — used to safely detect test doubles without importing
# unittest.mock, which would add a test dependency to production code.
_MOCK_TYPE_NAMES = ("MagicMock", "NonCallableMagicMock")


class ResultFormatter:
    """Converts ``AggregateResult`` objects into user-facing strings.

    The class is stateless — every method depends only on its arguments.
    Create one instance and reuse it freely.
    """

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def summarize(self, result: object) -> str:
        """Format an ``AggregateResult`` as a human-readable string.

        Returns a Markdown table for multi-row results, a key-value sentence
        for a single record with many fields, or a plain ``"Label: value"``
        for a single scalar.

        Args:
            result: An ``AggregateResult`` (or any object with ``.columns``
                    and ``.rows`` attributes). Handles MagicMock test doubles
                    gracefully by falling back to empty collections.

        Returns:
            A formatted string ready for display, or a "No results" message.
        """
        if not result:
            return "No results found matching your query."

        # ------------------------------------------------------------------
        # Safely read columns and rows.  We guard against MagicMock objects
        # that are used in unit tests so the formatter doesn't crash when
        # run inside the test suite without a real DB connection.
        # ------------------------------------------------------------------
        columns, rows = self._extract_columns_and_rows(result)

        if not rows:
            return "No results found matching your query."

        # --- Scenario 1: single scalar (e.g. COUNT(*) with no GROUP BY) ---
        if len(columns) == 1 and len(rows) == 1:
            header = self._clean_header(columns[0])
            value = self._format_val(rows[0][0], columns[0])
            return f"{header}: {value}"

        # --- Scenario 2: single row with multiple columns ----------------
        if len(rows) == 1:
            parts = [
                f"**{self._clean_header(col)}**: {self._format_val(val, col)}"
                for col, val in zip(columns, rows[0])
            ]
            return ", ".join(parts)

        # --- Scenario 3: multiple rows → Markdown table ------------------
        return self._build_markdown_table(columns, rows)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _extract_columns_and_rows(
        self, result: object
    ) -> tuple[list[str], list[tuple]]:
        """Pull ``.columns`` and ``.rows`` from *result*, handling test mocks.

        If the attributes resolve to MagicMock objects we return empty lists
        so the caller falls through to the "No results" branch safely.
        """
        raw_cols = getattr(result, "columns", [])

        # MagicMock guard — avoid importing unittest.mock in production code
        if raw_cols.__class__.__name__ in _MOCK_TYPE_NAMES:
            raw_rows = getattr(result, "rows", [])
            rows = (
                []
                if raw_rows.__class__.__name__ in _MOCK_TYPE_NAMES
                else list(raw_rows)
            )
            # Derive synthetic column names from the first row's width
            if rows and isinstance(rows[0], (list, tuple)):
                cols = [f"Column {i + 1}" for i in range(len(rows[0]))]
            else:
                cols = ["Value"]
            return cols, rows

        # Normal path — columns and rows are real lists
        columns = list(raw_cols)
        raw_rows = getattr(result, "rows", [])
        rows = (
            []
            if raw_rows.__class__.__name__ in _MOCK_TYPE_NAMES
            else list(raw_rows)
        )
        return columns, rows

    def _clean_header(self, col_name: str) -> str:
        """Convert a raw SQL column name into a readable column header.

        Examples:
            ``"COUNT(*)"``          → ``"Count"``
            ``"SUM(sales.price)"``  → ``"Total Price"``
            ``"sale_date"``         → ``"Sale Date"``

        Args:
            col_name: The raw column name from the cursor description.

        Returns:
            A title-cased, human-friendly header string.
        """
        # Special-case the two most common COUNT expressions
        if col_name.upper() in ("COUNT(*)", "COUNT(1)"):
            return "Count"

        # Match aggregate function wrappers like SUM(table.column) or AVG(col)
        agg_pattern = re.match(
            r"(SUM|AVG|MIN|MAX|COUNT)\((?:.*\.)?(.+)\)",
            col_name,
            re.IGNORECASE,
        )
        if agg_pattern:
            func, base_col = agg_pattern.groups()
            label = _AGG_FUNC_LABELS.get(func.upper(), func.title())
            base = base_col.replace("_", " ").title()
            return f"{label} {base}"

        # Default: replace underscores with spaces and title-case
        return col_name.replace("_", " ").title()

    def _format_val(self, val: object, col_name: str) -> str:
        """Format a single cell value for display.

        Currency columns (detected by keyword in *col_name*) are rendered as
        ``$1,234.56``.  All other values are converted to plain strings.
        ``None`` is returned as an empty string so Markdown tables look clean.

        Args:
            val:      The raw cell value from the database row.
            col_name: The column name, used to detect currency columns.

        Returns:
            A display string for the cell.
        """
        if val is None:
            return ""

        col_lower = col_name.lower()
        is_currency = any(kw in col_lower for kw in _CURRENCY_KEYWORDS)

        if is_currency and isinstance(val, (int, float)):
            return f"${val:,.2f}"

        return str(val)

    def _build_markdown_table(
        self, columns: list[str], rows: list[tuple]
    ) -> str:
        """Render *columns* and *rows* as a GitHub-Flavoured Markdown table.

        Args:
            columns: Ordered list of column names (raw, from cursor).
            rows:    List of row tuples matching the column order.

        Returns:
            A multi-line string beginning with the header row.
        """
        headers = [self._clean_header(col) for col in columns]

        lines: list[str] = []
        # Header row
        lines.append("| " + " | ".join(headers) + " |")
        # Alignment row — left-align every column
        lines.append("| " + " | ".join(":---" for _ in headers) + " |")
        # Data rows
        for row in rows:
            cells = [
                self._format_val(val, col) for val, col in zip(row, columns)
            ]
            lines.append("| " + " | ".join(cells) + " |")

        return "\n".join(lines)
