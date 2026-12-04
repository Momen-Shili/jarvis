# Build the Jarvis Windows installer (setup.exe) on a Windows PC.
#
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows-installer.ps1
#
# Needs: Rust (https://rustup.rs, MSVC toolchain + "Desktop development with C++"),
# Node.js 20+, and internet access (downloads uv.exe from GitHub and npm packages).
# Output: app\src-tauri\target\release\bundle\nsis\Jarvis_<version>_x64-setup.exe

$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
$Bin = Join-Path $Root "app\src-tauri\binaries"
$UvTarget = Join-Path $Bin "uv-x86_64-pc-windows-msvc.exe"

foreach ($tool in "cargo", "npm") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "$tool was not found. Install Rust (https://rustup.rs) and Node.js (https://nodejs.org), then open a new terminal."
    }
}

# 1. uv.exe, shipped next to jarvis.exe (sets up Python for the agent on the user's PC)
if (-not (Test-Path $UvTarget)) {
    Write-Host "Downloading uv for Windows..."
    New-Item -ItemType Directory -Force $Bin | Out-Null
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("jarvis-uv-" + [Guid]::NewGuid())
    New-Item -ItemType Directory $tmp | Out-Null
    $zip = Join-Path $tmp "uv.zip"
    $base = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
    Invoke-WebRequest $base -OutFile $zip -UseBasicParsing
    $expected = ((Invoke-WebRequest "$base.sha256" -UseBasicParsing).Content -split "\s+")[0].Trim().ToLower()
    $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($expected -ne $actual) { throw "uv download checksum mismatch ($actual != $expected)" }
    Expand-Archive $zip -DestinationPath $tmp
    Copy-Item (Join-Path $tmp "uv.exe") $UvTarget
    Remove-Item -Recurse -Force $tmp
}
& $UvTarget --version

# 2. no stale bytecode in the bundle
Get-ChildItem (Join-Path $Root "agent\jarvis_agent") -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

# 3. build (tauri.windows.conf.json adds the NSIS settings, uv sidecar and agent resources)
Push-Location (Join-Path $Root "app")
try {
    npm ci
    npm run tauri build
} finally {
    Pop-Location
}

$out = Get-ChildItem (Join-Path $Root "app\src-tauri\target\release\bundle\nsis") -Filter "*-setup.exe" |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
Write-Host ""
Write-Host "Installer: $($out.FullName)" -ForegroundColor Green
