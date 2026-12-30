# NLM Front-End Documentation

## Architecture

### Process Model

The application follows Electron's dual-process architecture:

```
┌───────────────────────────────────────────────────────────────────┐
│                          Main Process                              │
│  (Node.js runtime — full system access)                            │
│                                                                     │
│  main.ts              window creation, app menu, IPC handlers      │
│  backend-manager.ts   start/stop the FastAPI backend subprocess    │
│  devtools-manager.ts  startup DevTools preference only —           │
│                        no cross-session persistence                │
│  logger.ts            intercepts console.*, writes rotating,       │
│                        timestamped log files (imported first)      │
│                                                                     │
│  IPC Handlers: window-minimize | window-maximize | window-close    │
│                open-external   | select-folder                     │
└──────────────────────────────┬──────────────────────────────────────┘
                               │ preload.ts (contextBridge)
                               │
┌──────────────────────────────▼──────────────────────────────────────┐
│                        Renderer Process                              │
│  (Chromium browser context — sandboxed)                             │
│                                                                       │
│  window.api: minimize() | maximize() | close()                      │
│              | selectFolder() | openExternal()                      │
│                                                                       │
│  index.tsx → App → Homepage → LanguageProject                       │
│                 ↘                 ↘                                  │
│                  TopBar            Viewer (Bible/Dict/Memories)      │
│                  ChatDrawer                                          │
└────────────────────────────────────────────────────────────────────┘
```

This IPC bridge only carries window controls, folder selection, and external-URL opening. It is **not** how the app talks to its own backend — see below.

### Data Flow: Renderer ↔ Backend

The renderer's `api.ts` calls the FastAPI backend directly over HTTP, completely independent of the IPC bridge and the Main process:

```
Renderer (api.ts)  ──fetch()──▶  http://127.0.0.1:8221/api  ──▶  FastAPI backend
```

`backend-manager.ts` (Main process) only starts and stops that backend subprocess at app launch/quit — once it's running, every request bypasses Main entirely. This direct HTTP path is the app's primary data flow; IPC is reserved for the handful of Electron-native operations listed above.

### Main Process (`src/main/`)

Startup order in `main.ts` (`app.whenReady()`): start the FastAPI backend subprocess → create the window. A backend that fails to start aborts startup with a dialog.

#### main.ts

- **BrowserWindow creation**: frameless, context-isolated, starts at 1400×900 but is immediately maximized on launch (`mainWindow.maximize()`) — the initial dimensions are never actually visible.
- **Application menu**: File / Edit / View / Help, built from Electron's built-in roles (`toggleDevTools` lives under View — there's no custom DevTools toggle).
- **Right-click context menu**: Cut/Copy/Paste/Select All on editable fields, Copy on selected text — wired directly on `webContents`, separate from the application menu.
- **IPC handlers**: window controls, folder selection, external-URL opening (validated to `https://` only).
- **Shutdown** (`will-quit`): stops the backend (if we started it), then flushes the log file.

#### backend-manager.ts

Starts/stops the FastAPI backend subprocess (Python, via the repo-root `<repo>/.venv` virtualenv, or `UV_PROJECT_ENVIRONMENT` if set) and polls `/api/check-connection` until it responds before considering it ready. Only manages the process lifecycle — see Data Flow above for how the renderer actually talks to it.

#### devtools-manager.ts

DevTools auto-opens only when the app is running unpacked (`!app.isPackaged`) — a static constant, not something restored from a previous session. The module also exports toggle/state-tracking functions, but production code doesn't call them; the actual DevTools toggle is Electron's built-in `toggleDevTools` menu role.

#### logger.ts

Imported first in `main.ts`. Intercepts `console.log/warn/error` and mirrors every call into a timestamped, rotating log file (most recent 10 kept), in addition to the normal console output.


### Security Model

#### Context Isolation

The renderer process cannot access Node.js APIs directly. All communication with the main process goes through the preload script's controlled interface.

#### Localhost-Only Backend

The FastAPI backend binds to `127.0.0.1` only — no external network access, and no credentials are transmitted between the renderer and the backend.

#### IPC Security

The preload script only exposes specific, validated functions: no arbitrary code execution, no direct file system access from the renderer, no access to Electron internals.
