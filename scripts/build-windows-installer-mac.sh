#!/usr/bin/env bash
# Cross-compile the Jarvis Windows installer (setup.exe) on macOS.
# Tauri calls cross-compiling a last resort; building on Windows
# (scripts/build-windows-installer.ps1) is the supported path.
#
# One-time prerequisites (downloads; cargo-xwin fetches the Microsoft CRT/SDK,
# which means accepting Microsoft's license):
#   brew install nsis llvm lld
#   rustup target add x86_64-pc-windows-msvc
#   cargo install --locked cargo-xwin
#
# Output: app/src-tauri/target/x86_64-pc-windows-msvc/release/bundle/nsis/Jarvis_<version>_x64-setup.exe
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$ROOT/app/src-tauri/binaries"
UV_TARGET="$BIN/uv-x86_64-pc-windows-msvc.exe"
export PATH="/opt/homebrew/opt/llvm/bin:$HOME/.cargo/bin:$PATH"
# makensis 3.13 (Homebrew) crashes with std::bad_alloc without a UTF-8 locale
export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8

for tool in makensis llvm-rc lld-link cargo-xwin npm; do
  command -v "$tool" >/dev/null || { echo "missing: $tool (see the prerequisites at the top of this script)"; exit 1; }
done

if [[ ! -f "$UV_TARGET" ]]; then
  echo "Downloading uv for Windows..."
  mkdir -p "$BIN"
  tmp="$(mktemp -d)"
  base="https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
  curl -fsSL "$base" -o "$tmp/uv.zip"
  expected="$(curl -fsSL "$base.sha256" | awk '{print $1}')"
  actual="$(shasum -a 256 "$tmp/uv.zip" | awk '{print $1}')"
  [[ "$expected" == "$actual" ]] || { echo "uv checksum mismatch"; exit 1; }
  unzip -q "$tmp/uv.zip" uv.exe -d "$tmp"
  mv "$tmp/uv.exe" "$UV_TARGET"
  rm -rf "$tmp"
fi

find "$ROOT/agent/jarvis_agent" -name __pycache__ -type d -prune -exec rm -rf {} +

cd "$ROOT/app"
npm ci
npm run tauri build -- --runner cargo-xwin --target x86_64-pc-windows-msvc

ls -lh "$ROOT"/app/src-tauri/target/x86_64-pc-windows-msvc/release/bundle/nsis/*-setup.exe
