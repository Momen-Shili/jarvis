# Running Jarvis on Windows

## Option A: the installer (setup.exe)

1. Build it once (on Windows: `powershell -ExecutionPolicy Bypass -File scripts\build-windows-installer.ps1`, needs Rust + Node.js; or cross-compile on a Mac with `scripts/build-windows-installer-mac.sh`).
   The result is `Jarvis_0.1.0_x64-setup.exe` (publisher: Momen Shili).
2. Run it. It installs for the current user (no admin prompt) into `%LOCALAPPDATA%\Jarvis` and then:
   - sets up the agent's Python with the bundled `uv.exe` (downloads Python 3.12 + packages, about 150 MB, into `%LOCALAPPDATA%\Jarvis\runtime`);
   - offers to install Ollama with winget if it is missing.
3. Jarvis opens a **setup wizard** on first start:
   - **Your PC**: detects CPU, RAM, GPU (VRAM) and free disk, and recommends a model, context window, screenshot size and timeout. "Apply recommended settings" writes them to config.toml.
   - **Ollama**: install / start it.
   - **Model**: download the recommended Qwen3-VL model (2B / 4B / 8B) with a progress bar, or pick one already installed.
   Re-run it any time from Setup → "Setup wizard".

Uninstall from Settings → Apps. Ticking "Delete the application data" also removes settings, memory and logs.

## Option B: from source

The steps below are for Windows 10 or 11 with Ollama already installed. Run every command in **PowerShell**.

### 1. Tools

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id Rustlang.Rustup -e
```

Tauri also needs the **Microsoft C++ Build Tools**, with the "Desktop development with C++" workload, and **WebView2**. WebView2 is already present on Windows 11. Close PowerShell and open a new one so the new PATH is picked up.

### 2. A vision model

Check how much memory your GPU has: Task Manager → Performance → GPU → "Dedicated GPU memory".

| GPU memory | Model | Pull |
|---|---|---|
| no GPU / < 4 GB | `qwen3-vl:2b` (slow on CPU) | `ollama pull qwen3-vl:2b` |
| 4–6 GB | `qwen3-vl:4b` (default) | `ollama pull qwen3-vl:4b` |
| 8 GB+ | `qwen3-vl:8b` | `ollama pull qwen3-vl:8b` |

Make sure the Ollama app is running; it shows an icon in the tray. If you pick a model other than `qwen3-vl:4b`, set it under Brain in the dashboard, or put `model = "..."` under `[brain]` in `%APPDATA%\Jarvis\config.toml`.

### 3. Get Jarvis and try the agent alone

```powershell
git clone <your repo url> jarvis
cd jarvis\agent
uv sync
uv run jarvis --ping
```

`--ping` should answer `ok`. If it says the model is not installed, pull it (step 2). If it cannot reach Ollama, start the Ollama app.

Check that clicks will land where they should:

```powershell
uv run jarvis-perceive displays
uv run jarvis-perceive overlay --delay 3 -o overlay.png --open
```

The overlay draws the UI Automation frames of the window in front onto a screenshot. They should sit exactly on the buttons. Try it with display scaling at 125% or 150% too. If the frames are offset, report the output of `jarvis-perceive displays`.

A first task:

```powershell
uv run jarvis "open Notepad and type: hello from Jarvis"
```

Keep your hands off the mouse while it runs. Moving the mouse pauses the task. Ctrl+C pauses; pressing it twice stops.

Compare the models you have installed:

```powershell
uv run jarvis-bench
```

### 4. The control center

```powershell
cd ..\app
npm install
npm run tauri dev
```

The first build takes a few minutes. Jarvis opens the dashboard and puts an icon in the tray. Closing the window keeps it running in the tray.

| Key | What it does |
|---|---|
| Ctrl+Shift+Space | command bar: type a task, press Enter |
| Ctrl+Shift+J (hold) | push-to-talk (turn on the Voice module first) |
| Ctrl+Alt+K, or Esc twice | kill switch: stops the agent and releases any held keys |

To build an installer instead: `npm run tauri build`. The installers are written to `app\src-tauri\target\release\bundle\` (`.msi` and NSIS `.exe`).

## Things to know on Windows

- **Administrator windows.** Windows does not let a normal program click in, or type into, a window that runs as administrator, such as an elevated terminal or some installers. Jarvis reports this as an error rather than clicking blindly. Run Jarvis as administrator only if you really need that.
- **UAC prompts** (the dimmed "Do you want to allow…" screen) cannot be clicked by any program. Answer them yourself.
- **Voice** needs `uv sync --extra voice`. The first time you use it, faster-whisper downloads the Whisper model you chose (`base` is about 150 MB).
- **Antivirus** tools may flag a program that sends keystrokes. If yours does, allow Jarvis's Python (`agent\.venv\Scripts\python.exe`).
- **Logs** are in `%LOCALAPPDATA%\Jarvis\Logs\`. Each task has a `steps.jsonl` file and screenshots. Dashboard → Timeline shows them too.

## If something fails

| Symptom | Fix |
|---|---|
| Dashboard says "Agent crashed: … No module named …" | `cd agent; uv sync` |
| "could not start the agent … Is uv installed?" | Reopen PowerShell after installing uv, or set `JARVIS_AGENT_DIR` and check that `uv` is on PATH |
| Clicks land in the wrong place | Run `jarvis-perceive overlay`, then share the output of `jarvis-perceive displays` |
| The model keeps repeating the same thing | Try a bigger model (`qwen3-vl:8b`), or lower `brain.screenshot_max_side` to 1024 on a small GPU |
| Very slow first step | Normal: Ollama is loading the model. It stays loaded for 30 minutes (`brain.keep_alive`) |
