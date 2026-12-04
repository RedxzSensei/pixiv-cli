#!/usr/bin/env bash
# Pasang Pixiv Downloader CLI ke Termux atau ~/.local/bin.
set -euo pipefail

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SOURCE_FILE="$ROOT_DIR/pixiv.py"

if [[ ! -f "$SOURCE_FILE" ]]; then
  printf 'Error: pixiv.py tidak ditemukan di %s\n' "$ROOT_DIR" >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  printf 'Error: python3 belum tersedia. Jalankan: pkg install python\n' >&2
  exit 1
fi

# Di Termux, PREFIX/bin sudah berada di PATH.
if [[ -n "${PREFIX:-}" && -d "$PREFIX/bin" ]]; then
  BIN_DIR="$PREFIX/bin"
elif [[ -d "/data/data/com.termux/files/usr/bin" ]]; then
  BIN_DIR="/data/data/com.termux/files/usr/bin"
else
  BIN_DIR="$HOME/.local/bin"
fi

mkdir -p "$BIN_DIR"
cp "$SOURCE_FILE" "$BIN_DIR/pixiv"
chmod 0755 "$BIN_DIR/pixiv"

printf '\nPixiv Downloader terpasang:\n  %s\n' "$BIN_DIR/pixiv"
printf 'Coba jalankan:\n  pixiv\n\n'

if python3 -c 'import selenium' >/dev/null 2>&1; then
  printf 'Mode login otomatis: siap (Selenium terpasang).\n\n'
else
  printf 'Mode login otomatis opsional. Untuk mengaktifkannya:\n'
  printf '  pip install selenium\n\n'
fi

if ! command -v pixiv >/dev/null 2>&1; then
  printf 'Catatan: %s belum ada di PATH.\n' "$BIN_DIR"
  printf 'Tambahkan baris ini ke ~/.bashrc:\n  export PATH="$HOME/.local/bin:$PATH"\n' "$BIN_DIR"
else
  pixiv --version
fi
