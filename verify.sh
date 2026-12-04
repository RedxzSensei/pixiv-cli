#!/usr/bin/env bash
# Periksa integritas Pixiv CLI lalu pasang ulang ke $PREFIX/bin.
#
# Dipakai setelah file diedit agent/editor lain:
#   bash verify.sh
#
# Langkah:
#   1. kompilasi pixiv.py (menangkap error sintaks)
#   2. jalankan unit test
#   3. pasang ulang ke $PREFIX/bin/pixiv
#   4. cek versi yang terpasang
set -euo pipefail

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$ROOT_DIR"

echo "== 1/4 kompilasi =="
python3 -m py_compile pixiv.py
echo "   sintaks OK"

echo "== 2/4 unit test =="
python3 -m unittest discover -s tests 2>&1 | tail -3

echo "== 3/4 pasang ulang =="
bash install.sh

echo "== 4/4 verifikasi =="
INSTALLED="${PREFIX:-/usr/local}/bin/pixiv"
if [[ ! -x "$INSTALLED" ]]; then
  INSTALLED="$HOME/.local/bin/pixiv"
fi
python3 -m py_compile "$INSTALLED"
"$INSTALLED" --version
sha256sum pixiv.py "$INSTALLED" | sed 's/^/   /'
echo "Selesai."
