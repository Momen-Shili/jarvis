# Jarvis

Personal macOS AI agent (Python worker) supervised by a native Rust control center (Tauri v2).

```
jarvis/
├── app/            Tauri v2 control center
│   ├── src-tauri/  Rust: supervisor, kill switch, IPC, config, tray
│   └── ui/         React + TypeScript + Vite + Tailwind
├── agent/          Python 3.12 agent (uv project) — package jarvis_agent
├── modules/        one folder per module, each with manifest.toml (milestone 7)
└── protocol/       schema.json — IPC source of truth (milestone 5)
```

## Requirements

- macOS (Apple silicon), Xcode Command Line Tools
- `uv`, Rust (`rustup`), Node.js ≥ 20

```bash
brew install uv rustup && rustup default stable
```

Homebrew's rustup is keg-only, so add it to your PATH:
`export PATH="/opt/homebrew/opt/rustup/bin:$PATH"`.

## Status: milestone 1 — scaffold + cursor demo

### Python agent

```bash
cd agent
uv sync
uv run pytest                 # motion-planning + action tests (no real input)
uv run jarvis-demo --dry-run  # print planned paths only
uv run jarvis-demo            # moves YOUR cursor, opens TextEdit, types a sentence
```

The real demo needs **Accessibility** permission for the app you run it from
(Terminal, iTerm, VS Code…): System Settings → Privacy & Security → Accessibility.
Later, when the agent runs as a child of `Jarvis.app`, the grant goes to Jarvis.app.
Press Ctrl-C to stop; any held keys or buttons are released.

`agent/jarvis_agent/actions.py` provides:

- cubic Bézier paths with random curvature, ease-in-out, 200–700 ms by distance,
  overshoot + correction on moves over 500 pt, sampled at 120 Hz (no teleporting)
- `move_to`, `click`, `double_click`, `right_click`, `drag`, `scroll`, `type_text`
  (per-key jitter, Unicode-safe), `key_combo("cmd+shift+t")`
- an `on_planned_path` hook (feeds `planned_cursor_path` later)
- every posted event tagged with `JARVIS_EVENT_TAG` in `kCGEventSourceUserData`,
  so the human-override detector can tell Jarvis input from yours
- `cancel` event + `release_all()`, so nothing is left held down

### Control center

```bash
cd app
npm install
npm run tauri dev                         # dev window with hot reload
npm run tauri build -- --bundles app      # → src-tauri/target/release/bundle/macos/Jarvis.app
(cd src-tauri && cargo test)
```

## Shared paths

| What | Where |
|---|---|
| config | `~/Library/Application Support/Jarvis/config.toml` |
| IPC socket | `~/Library/Application Support/Jarvis/jarvis.sock` (0600) |
| memory | `~/Library/Application Support/Jarvis/memory.db` |
| logs | `~/Library/Logs/Jarvis/` |
