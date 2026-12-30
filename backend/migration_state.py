"""Relation sets for the supported Alembic revisions."""

BASE_TABLES = frozenset(
    {"Author", "Collection", "Quote", "User", "quote_collection"}
)

REVISION_TABLES = {
    "817b22eb2329": BASE_TABLES,
    "a6c4e91f2b73": BASE_TABLES,
    "d41a90e72c10": BASE_TABLES | {"auth_rate_limits"},
    "b7f92de0a1c4": BASE_TABLES | {"auth_rate_limits", "auth_sessions"},
}
