; Jarvis installer hooks (Tauri NSIS). Developer: Momen Shili.
;
; After the files are copied:
;   1. set up the agent's Python environment with the bundled uv.exe
;      (downloads CPython 3.12 + packages into %LOCALAPPDATA%\Jarvis\runtime);
;   2. offer to install Ollama (winget, else the download page).
; The model itself is chosen and downloaded in the app's setup wizard, which
; recommends one from the detected hardware.
;
; Paths must match app/src-tauri/src/paths.rs (runtime_dir) and supervisor.rs.

!define JARVIS_RUNTIME "$LOCALAPPDATA\Jarvis\runtime"

!macro JARVIS_SET_UV_ENV
  System::Call 'Kernel32::SetEnvironmentVariable(t "UV_PROJECT_ENVIRONMENT", t "${JARVIS_RUNTIME}\agent-env")i'
  System::Call 'Kernel32::SetEnvironmentVariable(t "UV_PYTHON_INSTALL_DIR", t "${JARVIS_RUNTIME}\python")i'
  System::Call 'Kernel32::SetEnvironmentVariable(t "UV_CACHE_DIR", t "${JARVIS_RUNTIME}\uv-cache")i'
  System::Call 'Kernel32::SetEnvironmentVariable(t "UV_PYTHON_PREFERENCE", t "only-managed")i'
  System::Call 'Kernel32::SetEnvironmentVariable(t "UV_NO_PROGRESS", t "1")i'
!macroend

!macro NSIS_HOOK_PREINSTALL
  ; stale bytecode from an older version
  RMDir /r "$INSTDIR\agent\jarvis_agent"
!macroend

!macro NSIS_HOOK_POSTINSTALL
  !insertmacro JARVIS_SET_UV_ENV
  CreateDirectory "${JARVIS_RUNTIME}"

  DetailPrint "Setting up the Jarvis agent (downloads Python and packages, about 150 MB)..."
  nsExec::ExecToLog '"$INSTDIR\uv.exe" sync --frozen --no-dev --project "$INSTDIR\agent"'
  Pop $0
  ${If} $0 != 0
    DetailPrint "Agent setup failed (exit code $0). Jarvis will retry when it starts."
    MessageBox MB_OK|MB_ICONEXCLAMATION "Jarvis could not finish setting up its Python environment (code $0).$\r$\n$\r$\nCheck your internet connection. Jarvis retries automatically the first time it starts." /SD IDOK
  ${Else}
    DetailPrint "Agent environment ready."
  ${EndIf}

  ; ---- Ollama (local AI runtime) ----
  StrCpy $1 ""
  ${If} ${FileExists} "$LOCALAPPDATA\Programs\Ollama\ollama.exe"
    StrCpy $1 "yes"
  ${Else}
    nsExec::ExecToStack 'where ollama'
    Pop $0
    Pop $2
    ${If} $0 == 0
      StrCpy $1 "yes"
    ${EndIf}
  ${EndIf}

  ${If} $1 == "yes"
    DetailPrint "Ollama is already installed."
  ${Else}
    MessageBox MB_YESNO|MB_ICONQUESTION "Jarvis runs its AI model locally with Ollama (free, about 1 GB).$\r$\n$\r$\nInstall Ollama now?$\r$\n$\r$\n(You can also do this later from the setup wizard in Jarvis.)" /SD IDNO IDNO jarvis_skip_ollama
      DetailPrint "Installing Ollama with winget..."
      nsExec::ExecToLog 'winget install --id Ollama.Ollama -e --silent --accept-package-agreements --accept-source-agreements'
      Pop $0
      ${If} $0 != 0
        DetailPrint "winget could not install Ollama (code $0); opening the download page."
        ExecShell "open" "https://ollama.com/download/windows"
      ${Else}
        DetailPrint "Ollama installed."
      ${EndIf}
    jarvis_skip_ollama:
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ; Python, venv and uv cache are regenerated on install: always remove them.
  RMDir /r "${JARVIS_RUNTIME}"
  RMDir /r "$INSTDIR\agent"
  RMDir /r "$INSTDIR\modules"
  ; "Delete app data" ticked: also settings, memory and logs.
  ${If} $DeleteAppDataCheckboxState = 1
    RMDir /r "$APPDATA\Jarvis"
    RMDir /r "$LOCALAPPDATA\Jarvis\Logs"
  ${EndIf}
  RMDir "$LOCALAPPDATA\Jarvis"
!macroend
