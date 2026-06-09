from __future__ import annotations

import re
from dataclasses import dataclass

# Assuming this is your internal import
from datalayer.metadata_setup.ledger.models import PiiClass

@dataclass(frozen=True)
class SemanticSignal:
    semantic_type: str
    pii_class: PiiClass = PiiClass.NONE
    # Added for DB Type triangulation. Defaults to string types so it doesn't break existing calls.
    expected_db_types: tuple[str, ...] = ("string", "varchar", "text", "character varying")

# --- Value-pattern signatures (full-match) -------------------------------------
# name -> (compiled regex, semantic signal)

VALUE_PATTERNS: dict[str, tuple[re.Pattern[str], SemanticSignal]] = {
    # Original Patterns
    "email": (
        re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+"),
        SemanticSignal("email", PiiClass.HIGH),
    ),
    "ssn_us": (
        re.compile(r"\d{3}-\d{2}-\d{4}"),
        SemanticSignal("ssn", PiiClass.HIGH),
    ),
    "phone_us": (
        # Require at least one separator. Fixed regex syntax for optional groups.
        re.compile(r"(?=.*[-.\s()])\+?1?[-.\s]?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}"),
        SemanticSignal("phone", PiiClass.HIGH),
    ),
    "uuid": (
        re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"),
        SemanticSignal("uuid", PiiClass.NONE),
    ),
    "ipv4": (
        re.compile(r"(?:\d{1,3}\.){3}\d{1,3}"),
        SemanticSignal("ip_address", PiiClass.LOW),
    ),
    "url": (
        re.compile(r"https?://[^\s]+"),
        SemanticSignal("url", PiiClass.NONE),
    ),
    "date_iso": (
        re.compile(r"\d{4}-\d{2}-\d{2}"),
        SemanticSignal("date", PiiClass.NONE, ("date", "timestamp", "string", "varchar")),
    ),
    "datetime_iso": (
        re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?"),
        SemanticSignal("datetime", PiiClass.NONE, ("timestamp", "datetime", "string", "varchar")),
    ),
    "zipcode_us": (
        # ZIP+4 only to avoid false numeric ID matches.
        re.compile(r"\d{5}-\d{4}"),
        SemanticSignal("postal_code", PiiClass.LOW),
    ),
    
    # New Expanded Patterns
    "credit_card": (
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
        SemanticSignal("credit_card", PiiClass.HIGH),
    ),
    "mac_address": (
        re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$"),
        SemanticSignal("mac_address", PiiClass.LOW),
    ),
    "ipv6": (
        re.compile(r"^(?:[a-fA-F0-9]{1,4}:){7}[a-fA-F0-9]{1,4}$"),
        SemanticSignal("ip_address", PiiClass.LOW),
    ),
    "lat_lon": (
        re.compile(r"^-?([1-8]?\d(?:\.\d{1,})?|90(?:\.0{1,})?)\s*,\s*-?(180(?:\.0{1,})?|(?:1[0-7]\d|[1-9]?\d)(?:\.\d{1,})?)$"),
        SemanticSignal("coordinates", PiiClass.LOW),
    ),
    "time_only": (
        re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$"),
        SemanticSignal("time", PiiClass.NONE, ("time", "string", "varchar")),
    ),
}

# semantic_type -> the value-pattern names that evidence it
TYPE_TO_PATTERNS: dict[str, list[str]] = {}
for _pname, (_rx, _sig) in VALUE_PATTERNS.items():
    TYPE_TO_PATTERNS.setdefault(_sig.semantic_type, []).append(_pname)


# --- Name-token hints ----------------------------------------------------------
# Ordered: earlier, more specific tokens win when several match.

NAME_HINTS: tuple[tuple[str, SemanticSignal], ...] = (
    # Personal Identity (High PII)
    ("ssn", SemanticSignal("ssn", PiiClass.HIGH)),
    ("password", SemanticSignal("password_hash", PiiClass.HIGH)),
    ("pwd", SemanticSignal("password_hash", PiiClass.HIGH)),
    ("email", SemanticSignal("email", PiiClass.HIGH)),
    ("e_mail", SemanticSignal("email", PiiClass.HIGH)),
    ("first_name", SemanticSignal("first_name", PiiClass.HIGH)),
    ("fname", SemanticSignal("first_name", PiiClass.HIGH)),
    ("last_name", SemanticSignal("last_name", PiiClass.HIGH)),
    ("lname", SemanticSignal("last_name", PiiClass.HIGH)),
    ("dob", SemanticSignal("birth_date", PiiClass.HIGH, ("date", "string", "timestamp"))),
    ("birthdate", SemanticSignal("birth_date", PiiClass.HIGH, ("date", "string", "timestamp"))),
    ("phone", SemanticSignal("phone", PiiClass.HIGH)),
    ("mobile", SemanticSignal("phone", PiiClass.HIGH)),
    
    # Location (Low PII / None)
    ("address", SemanticSignal("street_address", PiiClass.HIGH)),
    ("street", SemanticSignal("street_address", PiiClass.HIGH)),
    ("zip", SemanticSignal("postal_code", PiiClass.LOW, ("int", "integer", "string", "varchar"))),
    ("postal", SemanticSignal("postal_code", PiiClass.LOW, ("int", "integer", "string", "varchar"))),
    ("city", SemanticSignal("city", PiiClass.LOW)),
    ("province", SemanticSignal("state_province", PiiClass.LOW)),
    ("country", SemanticSignal("country", PiiClass.NONE)),
    ("lat", SemanticSignal("latitude", PiiClass.LOW, ("float", "decimal", "numeric", "double"))),
    ("lon", SemanticSignal("longitude", PiiClass.LOW, ("float", "decimal", "numeric", "double"))),
    ("lng", SemanticSignal("longitude", PiiClass.LOW, ("float", "decimal", "numeric", "double"))),
    
    # Demographics
    ("gender", SemanticSignal("gender", PiiClass.LOW)),
    ("sex", SemanticSignal("gender", PiiClass.LOW)),

    # System Keys & Standard Identifiers
    ("uuid", SemanticSignal("uuid", PiiClass.NONE)),
    ("guid", SemanticSignal("uuid", PiiClass.NONE)),
    ("id", SemanticSignal("primary_foreign_key", PiiClass.NONE, ("int", "bigint", "integer", "string", "varchar", "uuid"))),
    ("key", SemanticSignal("primary_foreign_key", PiiClass.NONE, ("int", "bigint", "integer", "string", "varchar"))),
    ("pk", SemanticSignal("primary_foreign_key", PiiClass.NONE, ("int", "bigint", "integer", "string", "varchar"))),
    ("fk", SemanticSignal("primary_foreign_key", PiiClass.NONE, ("int", "bigint", "integer", "string", "varchar"))),
    ("code", SemanticSignal("system_code", PiiClass.NONE)),
    ("url", SemanticSignal("url", PiiClass.NONE)),
    
    # Financials
    ("amount", SemanticSignal("currency_amount", PiiClass.NONE, ("decimal", "numeric", "float", "double", "int"))),
    ("price", SemanticSignal("currency_amount", PiiClass.NONE, ("decimal", "numeric", "float", "double", "int"))),
    ("cost", SemanticSignal("currency_amount", PiiClass.NONE, ("decimal", "numeric", "float", "double", "int"))),
    ("total", SemanticSignal("currency_amount", PiiClass.NONE, ("decimal", "numeric", "float", "double", "int"))),
    
    # Temporals
    ("created", SemanticSignal("datetime", PiiClass.NONE, ("timestamp", "datetime", "date"))),
    ("updated", SemanticSignal("datetime", PiiClass.NONE, ("timestamp", "datetime", "date"))),
    ("timestamp", SemanticSignal("datetime", PiiClass.NONE, ("timestamp", "datetime", "int", "bigint"))),
    ("at", SemanticSignal("datetime", PiiClass.NONE, ("timestamp", "datetime"))),
    ("date", SemanticSignal("date", PiiClass.NONE, ("date", "timestamp"))),
    
    # Categoricals / Flags
    ("status", SemanticSignal("categorical_enum", PiiClass.NONE)),
    ("state", SemanticSignal("categorical_enum", PiiClass.NONE)), # Contextual clash with location possible
    ("type", SemanticSignal("categorical_enum", PiiClass.NONE)),
    ("is", SemanticSignal("boolean_flag", PiiClass.NONE, ("boolean", "bool", "int", "tinyint"))),
    ("has", SemanticSignal("boolean_flag", PiiClass.NONE, ("boolean", "bool", "int", "tinyint"))),
)


# --- Helper Functions ----------------------------------------------------------

def tokenize_column_name(column_name: str) -> set[str]:
    """
    Splits snake_case and camelCase into a set of lowercase words.
    Prevents false substrings (e.g., matching "at" inside "latitude").
    """
    # Split camelCase: "CreatedAt" -> "Created At"
    s1 = re.sub('(.)([A-Z][a-z]+)', r'\1 \2', column_name)
    s2 = re.sub('([a-z0-9])([A-Z])', r'\1 \2', s1).lower()
    
    # Split by non-alphanumeric (underscores, hyphens, spaces)
    tokens = re.split(r'[^a-z0-9]+', s2)
    
    # Return unique tokens, filtering out empty strings
    return set(filter(None, tokens))


def name_hint(column_name: str) -> SemanticSignal | None:
    """
    Checks the exact tokens of a column name against the NAME_HINTS dictionary.
    Returns the most specific matching SemanticSignal, or None.
    """
    tokens = tokenize_column_name(column_name)
    
    for token, signal in NAME_HINTS:
        if token in tokens:
            return signal
            
    return None