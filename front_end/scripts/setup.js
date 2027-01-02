// setup.js
// One-command fresh-machine setup: npm install, Python environment (uv sync),
// git hooks, and the main-process and renderer builds (dist/ is gitignored, so a
// fresh clone has neither and the app cannot start without them).
// Run via: npm run setup (from front_end/)

'use strict';

const path = require('path');
const fs = require('fs');
const os = require('os');
const { execFileSync } = require('child_process');

const scriptDir = __dirname;
const frontEndDir = path.join(scriptDir, '..');
const repoRoot = path.join(scriptDir, '..', '..');

// Official uv on Windows is uv.exe. execFileSync without a shell does not apply
// PATHEXT, so the extension must be spelled out; a shell would only add a quoting surface.
const uvCmd = process.platform === 'win32' ? 'uv.exe' : 'uv';

// Shared by the npm install and build stages. On Windows npm is npm.cmd, which needs a shell
// to be spawned (see NPM_SPAWN_SHELL).
const npmCmd = process.platform === 'win32' ? 'npm.cmd' : 'npm';
const NPM_SPAWN_SHELL = process.platform === 'win32';  // required for .cmd post-CVE-2024-27980

// Vite 7 (pinned in package.json) requires Node ^20.19 || >=22.12; the README documents 22.12.
const MIN_NODE = { major: 22, minor: 12 };

function stage0Preflight() {
  console.log('Stage 0: Preflight');

  if (process.platform === 'darwin') {
    throw new Error('macOS is not yet supported by the automated setup. See README.md for the manual path.');
  }
  if (!['win32', 'linux'].includes(process.platform)) {
    throw new Error(`Unsupported platform: ${process.platform}. See README.md for the manual path.`);
  }
  if (process.platform === 'win32') {
    console.log('  Windows: the automated path is unverified — see README.md if it fails partway.');
  }

  const [major, minor] = process.versions.node.split('.').map(Number);
  if (major < MIN_NODE.major || (major === MIN_NODE.major && minor < MIN_NODE.minor)) {
    throw new Error(`Node ${MIN_NODE.major}.${MIN_NODE.minor}+ required (found ${process.versions.node}).`);
  }

  // uv downloads the Python version pinned in .python-version itself, so no system
  // Python is needed — only uv.
  let uvVersion;
  try {
    uvVersion = execFileSync(uvCmd, ['--version'], {
      encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 5000,
    }).trim();
  } catch {
    throw new Error('uv is required and was not found on PATH. Install it from https://docs.astral.sh/uv/ and re-run.');
  }
  console.log(`  ${uvVersion} detected.`);

  console.log('  Plan: npm install -> uv sync -> git hooks -> build main + renderer.');
}

function stage1NpmInstall() {
  console.log('Stage 1: npm install');
  if (fs.existsSync(path.join(frontEndDir, 'node_modules'))) {
    console.log('  node_modules/ already present — skipping.');
    return;
  }
  execFileSync(npmCmd, ['install'], {
    cwd: frontEndDir, stdio: 'inherit', shell: NPM_SPAWN_SHELL,
  });
}

function stage2UvSync() {
  console.log('Stage 2: uv sync');
  // Runs every time, not only on first setup: a skip-if-present check would leave the
  // environment behind uv.lock after a pull. A warm uv cache makes a no-op sync fast.
  // uv honours UV_PROJECT_ENVIRONMENT, so the devcontainer's venv path needs no branch here.
  execFileSync(uvCmd, ['sync'], { cwd: repoRoot, stdio: 'inherit' });
}

function stage3GitHooks() {
  console.log('Stage 3: Git hooks');
  // Relative hooksPath is resolved by git against the working-tree root, and is
  // committed, so every clone shares .githooks/ once this runs. Idempotent.
  // Best-effort: a ZIP/tarball download is not a git repo, so `git config` would
  // throw — warn and skip rather than fail setup after the heavy stages succeeded.
  try {
    execFileSync('git', ['config', 'core.hooksPath', '.githooks'], {
      cwd: repoRoot, stdio: 'inherit',
    });
  } catch {
    // Fires for a non-git tree (archive download) OR git-not-installed (ENOENT);
    // the manual-command fallback covers both, so we don't distinguish.
    console.log('  Could not set git hooks (not a git repo, or git not installed) — skipping.');
    console.log('  In a real clone with git available, run: git config core.hooksPath .githooks');
    return;
  }
  try {
    execFileSync('trufflehog', ['--version'], { stdio: 'ignore' });
    console.log('  pre-commit secret scan wired; trufflehog present.');
  } catch {
    // Non-fatal: trufflehog is only needed at commit time, and the hook itself
    // hard-fails there with install instructions. Warn so it isn't a surprise.
    console.log('  pre-commit secret scan wired. WARNING: trufflehog not found — commits');
    console.log('  will be BLOCKED until it is installed:');
    console.log('  https://github.com/trufflesecurity/trufflehog#installation');
  }
}

function stage4Build() {
  console.log('Stage 4: Build main process and renderer');
  // Last so a webpack/Vite failure cannot block the Python environment or the hooks.
  // Errors are deliberately not caught: a setup that "succeeds" with an unstartable app
  // is the bug this stage fixes.
  //
  // Skip checks name output files, not directories: a failed Vite build (emptyOutDir)
  // can leave an empty dist/renderer, which a directory check would treat as built.
  // Existence only, not freshness: after a pull that changes sources, rebuild with
  // `npm run build` (see README). A dist/main left by `npm run dev` counts as built.
  const halves = [
    { name: 'Main process', script: 'build:main', outputs: ['main/main.js', 'main/preload.js'] },
    { name: 'Renderer', script: 'build:renderer', outputs: ['renderer/index.html'] },
  ];
  for (const half of halves) {
    const built = half.outputs.every((file) => fs.existsSync(path.join(frontEndDir, 'dist', file)));
    if (built) {
      console.log(`  ${half.name} already built — skipping.`);
      continue;
    }
    execFileSync(npmCmd, ['run', half.script], {
      cwd: frontEndDir, stdio: 'inherit', shell: NPM_SPAWN_SHELL,
    });
  }
}

function stage5Checklist() {
  console.log(`
Setup complete.

  Database: created on first launch at ${path.join(os.homedir(), '.nlm', 'data', 'nlm.sqlite3')}
  (Optional) LLM API key: Settings > Chat Config in-app, or edit
             ${path.join(os.homedir(), '.nlm', 'chat_config.json')} after first launch.

Then: cd front_end && npm run dev
`);
}

function main() {
  stage0Preflight();
  stage1NpmInstall();
  stage2UvSync();
  stage3GitHooks();
  stage4Build();
  stage5Checklist();
}

if (require.main === module) {
  try {
    main();
  } catch (err) {
    console.error(`Setup failed: ${err.message}`);
    process.exit(1);
  }
}

module.exports = { main };
