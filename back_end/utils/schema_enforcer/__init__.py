# Schema Enforcer
# Ensures MongoDB schema consistency with single source of truth

from utils.schema_enforcer.enforcer import SchemaEnforcer
from utils.schema_enforcer.report import EnforcementReport
from utils.schema_enforcer.schema_definition import (
    BOOK_CODE_PATTERN,
    BOOK_ORDER_RANGE,
    DEPRECATED_COLLECTIONS,
    EXPECTED_COLLECTIONS,
    SCHEMA_VERSION,
)
from utils.schema_enforcer.validators import (
    validate_book_code,
    validate_book_order,
    validate_document,
    validate_required_fields,
)

__all__ = [
    # Schema definition
    "BOOK_CODE_PATTERN",
    "BOOK_ORDER_RANGE",
    "DEPRECATED_COLLECTIONS",
    "EXPECTED_COLLECTIONS",
    "SCHEMA_VERSION",
    # Classes
    "EnforcementReport",
    "SchemaEnforcer",
    # Validators
    "validate_book_code",
    "validate_book_order",
    "validate_document",
    "validate_required_fields",
]
