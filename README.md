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

## Milestone 1 — scaffold + cursor demo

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

## Milestone 2 — perception

```bash
cd agent
uv run jarvis-perceive permissions [--request] [--open]   # Screen Recording + Accessibility
uv run jarvis-perceive displays                           # every display: points, pixels, scale
uv run jarvis-perceive screenshot [--display N | --all-displays] [--max-side 1440] [--open]
uv run jarvis-perceive ax [--app TextEdit] [--actionable] [--menubar] [--json]
uv run jarvis-perceive overlay [--app TextEdit] [--delay 3] [--max-side 1440] [--windows] [--open]
```

`overlay` captures the screen, draws every accessibility frame (green = clickable,
blue = text input, grey = static, yellow = windows / display borders), the
cursor (red crosshair) and a header with the mapping in use. It saves a PNG and
JSON to `~/Library/Logs/Jarvis/debug/`. If the mapping is exact, every box hugs
its control, at native resolution or downscaled. Use `--delay 3` to switch to
the app you want to inspect, or pass `--app`. Without Accessibility it falls
back to window frames from the window server.

Modules:

- `geometry.py`: pure coordinate math. Global points (CGEvent/AX space,
  negative on displays left of or above the main one) ↔ physical pixels per
  display (Retina, per-axis scale) ↔ screenshot image pixels (after downscale)
  ↔ the model's normalized grid (0–1000).
- `perception.py`: display list, permission checks, capture of one display,
  a region or the whole desktop (`CGWindowListCreateImage`, falling back to
  `screencapture`), window list.
- `accessibility.py`: AX tree of any app (windows, or top-level children for
  window-less apps like the Dock), with role, title, value, frame, enabled and
  focused. Password fields are never read. Long text is truncated.
- `actions.py`: now clamps cursor targets to the nearest real display, so it
  works with secondary monitors at negative coordinates and never aims into
  gaps between monitors.

### Permissions

| Permission | Needed for | If missing |
|---|---|---|
| Screen Recording | screenshots | the image shows only wallpaper + menu bar; Jarvis warns loudly |
| Accessibility | AX tree, mouse/keyboard | clear error; `overlay` falls back to window frames |

In dev, grant these to your terminal app; in release, to Jarvis.app. On
macOS 15+, apps using the legacy capture API also get a periodic system prompt
("…requesting to bypass the system private window picker…"), which you confirm
yourself. Moving to ScreenCaptureKit later doesn't change the `Screenshot` API.

## Shared paths

| What | Where |
|---|---|
| config | `~/Library/Application Support/Jarvis/config.toml` |
| IPC socket | `~/Library/Application Support/Jarvis/jarvis.sock` (0600) |
| memory | `~/Library/Application Support/Jarvis/memory.db` |
| logs | `~/Library/Logs/Jarvis/` |
| debug overlays | `~/Library/Logs/Jarvis/debug/` |
