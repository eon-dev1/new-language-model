# Database

Tables and indexes are defined in `db_connector/sqlite_schema.py`. The contents of the JSON `data` columns are defined by the code that writes them.

Text matching is folded in Python (`shared/storage_conventions.py`), because SQLite's `lower()` only handles ASCII. A plain SQL `LIKE` search would miss non-ASCII matches.
