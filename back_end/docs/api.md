# API Reference

## Base URL

```
http://localhost:8221/api
```

The server binds to localhost only and is not accessible from external networks.

## Authentication

There is no API authentication; the server binds to localhost only.

---

### Import Endpoints

#### POST /api/import-bible

Import USFM Bible files. See [import.md](./import.md) for details.

---

### Export Endpoint

#### POST /api/export-usfm

Export a language's translations to USFM files.

---

### Database Backup

#### POST /api/backup-database

Write a backup to `<output_dir>/nlm_backup_<stamp>/nlm.sqlite3` using SQLite's online backup API, which is safe while the app runs. To restore, follow the module docstring in `routes/db_backup.py`.

---

### Word Index

#### POST /api/word-index/rebuild

Rebuild the word frequency index for a language.

---

## Rate Limiting

Currently, no rate limiting is implemented. The server relies on localhost-only binding for access control.

## CORS

CORS is not configured by default since the API is designed for localhost access. If cross-origin access is needed, configure FastAPI middleware:

```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)
```

I.