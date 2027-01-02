# NLM Bible Translation Platform

A desktop application for managing Bible translation projects in low-resource languages. 

Translators work through a three-resource model per language: **Bible texts** (verse-by-verse with human verification), **Dictionary** (building a lexicon as you translate), and **Memories** (grammar notes, language observations, correction history). An integrated chat interface connects a cloud provider, or local LLM for context-aware translation assistance with tool use.

This system is in early development and will have breaking changes. It's advised not to rely on it for real-world data without exporting backups. 


## Prerequisites

- **Node.js** 22.12 or later and npm 9+
- **[uv](https://docs.astral.sh/uv/)** (pinned to `0.13.6` by `required-version` in `pyproject.toml`; install that version, e.g. `uv self update 0.13.6`). uv downloads Python 3.14.10 itself, so no system Python is needed. uv is required for setup and for the MCP server; the Electron app only needs the `.venv` that setup creates, not uv on `PATH`.

**Platform support:** Tested on Ubuntu, Windows and Mac ARM. MacOS Builds are unsigned. Intel Macs have not been tested. 

## Quick Start (Linux)

```bash
git clone https://github.com/eon-dev1/new-language-model.git && cd new-language-model
cd front_end
npm run setup
npm run dev
```

`npm run setup` bootstraps a fresh machine with these steps:

1. `npm install` (frontend dependencies)
2. `uv sync` at the repo root — creates `.venv/` on Python 3.14.10 and installs the locked dependencies (`uv.lock`)
3. The git pre-commit hook (see [Secret scanning](#secret-scanning))
4. Builds the main process and the renderer into `front_end/dist/`, each skipped if its output already exists

It is safe to re-run: each stage is idempotent. `uv sync` re-runs every time so the environment follows `uv.lock`, while the `node_modules` and build checks skip when already done.

Those checks only test that the files exist, not that they are current. After pulling changes, rebuild with `npm run build` (both), `npm run build:main` or `npm run build:renderer`. `npm run dev` rebuilds the main process but not the renderer: it shows whatever is in `dist/renderer`, and edits under `src/renderer` do not appear until you run `npm run build:renderer`.

Then add your Bible source data (see below) and launch with `npm run dev` or `npm start`.

### Add Bible source data

The English World English Bible ships in `data/bibles/eng-web_usfm/`. For any other language, add its USFM directory under `data/bibles/` before importing it. Git ignores everything else in `data/`.

```
data/bibles/
├── eng-web_usfm/     # English World English Bible (base language)
└── languagecode_usfm/  # (or other target language USFM directories) see https://ebible.org/find.php
```

### Launch

```bash
cd front_end
npm run dev
```

This starts webpack, Vite, and Electron concurrently. Electron then automatically starts the FastAPI backend (`python main.py` on port 8221).

### Configure AI chat

On first launch, open **Chat Settings** (the gear icon in the chat drawer) to set your LLM provider:

- **OpenRouter**: your OpenRouter API key and model identifier - Recommended to enforce Zero Data Retention only providers/models in your OpenRouter settings. 
- **Local LLM**: the base URL (default: `http://127.0.0.1:8080`) — requires a local server implementing the Anthropic Messages API - tested with llama.cpp 

Config is stored at `~/.nlm/chat_config.json` (auto-created with defaults on first use).

## Your data

Your Bibles, dictionaries and translation work are in `~/.nlm/data/nlm.sqlite3` (`%USERPROFILE%\.nlm\data\` on Windows), outside the repo. There is no database server and no database password. Keep `~/.nlm` on a local disk: the database uses SQLite's WAL mode, which network shares do not reliably support.

Back up with **Settings** (top bar) > **Backup Database**. Do not copy the database file instead, because recent changes can still be in the `-wal` file beside it. To restore, follow the instructions at the top of [`db_backup.py`](back_end/routes/db_backup.py).

## Manual setup (macOS, or Windows fallback)

Use this when the automated `npm run setup` is unavailable or fails partway. Each step is what a stage of `npm run setup` does.

```bash
# 1. Frontend dependencies
cd front_end && npm install

# 2. Python environment and backend dependencies (creates <repo>/.venv)
cd .. && uv sync

#    Activate it (optional; `uv run` works without activating):
source .venv/bin/activate      # Linux / macOS
#    .venv\Scripts\activate    # Windows (PowerShell)

#    If back_end/nlm_backend_venv/ still exists from an earlier version, delete it.

# 3. Wire the pre-commit secret-scan hook
git config core.hooksPath .githooks

# 4. Build the main process and renderer (dist/ is not in git)
cd front_end && npm run build

# 5. Launch
npm run dev
```

## Upgrading from a MongoDB version

**Your MongoDB data is not migrated.** The app starts empty, and the old data stays on disk untouched.

After pulling, run both installs and rebuild. `npm run setup` is not enough, because it skips `npm install` when `node_modules/` exists and skips each build when its output exists.

```bash
cd front_end && npm install && npm run build
cd .. && uv sync
```

The old version leaves `~/.nlm/db/`, `~/.nlm/bin/` and `~/.nlm/mongodb_credentials.env` behind. Keep all three until you no longer need the old data, since `~/.nlm/bin/` holds the `mongod` that reads it. Then delete them by hand; the credentials file holds a password.

## Running Without Electron (Standalone Backend)

```bash
cd back_end && uv run python main.py
```

The API is available at `http://localhost:8221/api`.

## Secret scanning

`npm run setup` wires a pre-commit hook (`git config core.hooksPath .githooks`) that scans
staged changes with [TruffleHog](https://github.com/trufflesecurity/trufflehog#installation)
and blocks the commit on a hit. If you skipped `npm run setup`, are on macOS, or set up from
a downloaded archive instead of a clone, wire it manually:

```bash
git config core.hooksPath .githooks
```

TruffleHog must be installed — commits are blocked until it is. Deliberate bypass:
`git commit --no-verify`. This is local only; there is no CI gate yet.

The same hook also blocks machine-specific absolute paths (a home directory or user profile
folder, such as one under `/home/` or `C:\Users\`) in files that get published, via
`ci/machine_path_check.sh`. It scans the whole publishable tree, not just the staged diff.

A full-history audit (manual, not run automatically) is available at
`ci/secrets_detector/secret-scan-full.sh`.

This is a heuristic offline backstop, not a guarantee: it can miss some credential shapes
(including, occasionally, a connection URI, and almost always a bare password with no URI
context). The real safeguard is that live credentials live in `~/.nlm/`, outside the repo.

## Running Tests

### Backend

```bash
uv run pytest          # All tests (run from the repo root)
uv run pytest -v       # Verbose
```

No database setup is needed; tests use temporary files.

### Frontend

```bash
cd front_end
npm test              # All tests (main + renderer)
npm run test:main     # Main process only
npm run test:renderer # Renderer only
npm run test:coverage # With coverage report
```

## Troubleshooting

### `uv sync` fails building a package

Likely a missing compiler. Linux: `sudo apt install build-essential libffi-dev`. Windows: install the Build Tools for Visual Studio.

### Windows: PowerShell blocks the activate script

Set the execution policy for your user: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### Linux: Electron aborts on launch with a `chrome-sandbox` SUID error

`npm run dev` exits immediately with:

```
FATAL:sandbox/linux/suid/client/setuid_sandbox_host.cc:166] The SUID sandbox
helper binary was found, but is not configured correctly.
```
npm extracts `chrome-sandbox` as your own user, but Electron's setuid sandbox helper must be owned by root with the setuid bit set. Fix it per checkout:

```bash
sudo chown root:root front_end/node_modules/electron/dist/chrome-sandbox
sudo chmod 4755 front_end/node_modules/electron/dist/chrome-sandbox
```

Repeat after any `npm install` that reinstalls or upgrades Electron, since extraction resets the ownership. `npm start` and `npm run dev` go through `front_end/scripts/launch-electron.js`, which prints these commands (with the absolute path) when Electron exits abnormally and `chrome-sandbox` is not root-owned with mode 4755.

The confusing part: the `npm start` command often succeeds from the VS Code integrated terminal and fails from a normal one. Electron prefers a user-namespace sandbox and only falls back to the setuid helper when namespaces are unavailable. Ubuntu 24.04 sets `kernel.apparmor_restrict_unprivileged_userns=1`, allowing unprivileged user namespaces only for processes under an AppArmor profile that grants `userns`. VS Code's profile (`/etc/apparmor.d/code`) grants it and child processes inherit that confinement, so the helper is never consulted and the broken ownership stays hidden. A plain terminal runs unconfined, so Electron takes the fallback path and aborts.

Avoid the two fixes commonly suggested online: `--no-sandbox` disables Electron's renderer sandbox, and `kernel.apparmor_restrict_unprivileged_userns=0` disables a system-wide protection. Both trade away a working security boundary to avoid a one-line ownership fix.

