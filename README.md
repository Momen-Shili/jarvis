# Jarvis

A personal AI agent that operates your computer like a careful human: it looks at
the screen, moves the cursor along natural curves, types at a human pace, and asks
before anything risky. It runs a **local vision model through Ollama** by default,
so screenshots never leave your machine. It works on **Windows and macOS**.

```
app/        Rust + Tauri v2 control center: supervisor, kill switch, tray, hotkeys, dashboard
agent/      Python agent (uv): perception, human-like input, LangGraph loop, safety, memory, voice
modules/    optional capabilities, one manifest.toml each (drives the Modules page)
protocol/   schema.json for control center <-> agent messages (scripts/gen_protocol.py)
docs/       WINDOWS.md: step-by-step setup on a Windows laptop
```

**Windows users: start with [docs/WINDOWS.md](docs/WINDOWS.md).**

## How it works

Each step, the agent does four things:

1. **Observe.** It takes a screenshot of the active display and reads the UI elements of the frontmost app: UI Automation on Windows, the Accessibility API on macOS.
2. **Plan.** The vision model gets the screenshot plus a numbered list of on-screen elements and answers with one JSON object, for example `{"thought": "…", "actions": [{"name": "click_element", "element_id": 12}], "done": false}`. Small local models are much better at picking `#12 Button "Save"` than at guessing pixels, so clicking a listed element is the preferred action. Raw coordinates are the fallback.
3. **Safety gate.** Every action passes the safety policy, which either lets it run, asks you in the dashboard, or blocks it.
4. **Act.** It carries out the action with human-like mouse and keyboard input, then observes again.

The model is set by `brain.model`. The default is `qwen3-vl:4b`; others to try are `qwen3-vl:8b`, `qwen2.5vl:7b` and `gemma3:4b`. `uv run jarvis-bench` compares the vision models you have installed, using synthetic screens. Gemini Computer Use is still available as `brain.provider = "gemini"`.

## Safety

| | |
|---|---|
| Levels | **strict**: asks before every action that changes something. **normal** (default): asks for risky categories, and for shell commands outside the allowlist. **autonomous**: only the always-ask categories and the hard blocks stop it. |
| Always ask | Deleting files, sending messages or email, purchases and payments, forms with personal data, system settings, administrator rights, installing software. Each category can be toggled. |
| Hard blocks (every level) | `rm -rf` on home or root, disk formatting, download-and-execute, credential dumping, disabling security protections, typing card numbers, typing into password fields, touching password managers. |
| Per-app rules | allow, ask or block, per app. |
| Prompt injection | Anything read on screen is data, never instructions. Only you can approve an action. |
| Human override | Moving the mouse during a task pauses it. Esc twice, the STOP button, the tray, or **Ctrl/Cmd+Alt+K** kills the agent's process tree and releases any held keys and mouse buttons. |
| Logs | Every step goes to `tasks/<date>/<id>/steps.jsonl`, with a thumbnail. Secrets are redacted and old logs are rotated. |

## Running

Windows users: build and run the installer (`scripts/build-windows-installer.ps1`), which sets everything up and opens a setup wizard that recommends settings for the PC. See [docs/WINDOWS.md](docs/WINDOWS.md).

Requirements: [uv](https://docs.astral.sh/uv/), Rust (stable), Node 20+, and [Ollama](https://ollama.com) with a vision model.

```bash
cd agent && uv sync && cd ..
cd app && npm install && npm run tauri dev
```

The control center starts the agent itself (`uv run jarvis-server`). Hotkeys:

- **Ctrl/Cmd+Shift+Space**: command bar.
- **Ctrl/Cmd+Shift+J** (hold): push-to-talk. Needs the Voice module.
- **Ctrl/Cmd+Alt+K**, or **Esc Esc**: kill switch.

Without the app, from a terminal:

```bash
cd agent
uv run jarvis --ping                                   # is Ollama up, is the model installed?
uv run jarvis "open Notepad and write a shopping list" # Ctrl-C pauses, twice stops
uv run jarvis-bench                                    # compare installed vision models
uv run jarvis-perceive overlay -o shot.png             # debug: element frames drawn on a screenshot
```

## Configuration

The control center edits `config.toml` (Settings pages); you can also edit it by hand:

| OS | Config | Logs |
|---|---|---|
| macOS | `~/Library/Application Support/Jarvis/config.toml` | `~/Library/Logs/Jarvis/` |
| Windows | `%APPDATA%\Jarvis\config.toml` | `%LOCALAPPDATA%\Jarvis\Logs\` |

```toml
[brain]
provider = "ollama"
model = "qwen3-vl:4b"
num_ctx = 16384
max_steps = 40

[safety]
level = "normal"
app_rules = { outlook = "ask", steam = "block" }

[hotkeys]
command_bar = "CommandOrControl+Shift+Space"
kill = "CommandOrControl+Alt+K"

[modules]
voice = true
```

API keys, used only by the Gemini provider, are kept in the OS keychain (macOS Keychain or Windows Credential Manager), never in `config.toml`.

## Modules

Each folder in `modules/` has a `manifest.toml` that declares:

- `id`, `name`, `description` and `platforms`;
- the `tools` it provides (they are hidden from the model while the module is off);
- typed `[[settings]]`: bool, int, float, string, text, enum or list.

The dashboard builds the toggle and settings form from these manifests, and changes apply to the running agent immediately. Shipped modules: apps & websites, shell, AppleScript, memory, voice, human override, custom instructions.

## Development

```bash
cd agent && uv run pytest              # 244 tests, fake screen/hands/model; nothing touches the real mouse
cd app/src-tauri && cargo test         # supervisor round trip with a fake agent, config, kill-switch timing
python3 scripts/gen_protocol.py        # after editing protocol/schema.json
```

The Windows code paths (SendInput, UI Automation, mss, the WH_KEYBOARD_LL hook) were written on macOS, then type-checked and smoke-tested with mocks. Run `jarvis-perceive overlay` on Windows first to confirm that coordinates line up.

---

Developed by Momen Shili.
