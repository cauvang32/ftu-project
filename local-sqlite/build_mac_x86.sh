#!/usr/bin/env bash
set -euo pipefail

# Đóng gói bản Local SQLite thành 1 file thực thi nhị phân macOS duy nhất.
# Mặc định: universal2 (gồm CẢ x86_64 Intel và arm64 Apple Silicon trong 1 binary).
# Tùy chọn: ./build_mac_x86.sh x86_64   hoặc   ./build_mac_x86.sh arm64

ARCH="${1:-universal2}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Cảnh báo: Script này phải chạy trên macOS (hoặc dùng GitHub Actions .github/workflows/build-macos-universal.yml)." >&2
  exit 1
fi

PYTHON_BIN="${PYTHON_BIN:-python3}"
if [[ -x "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3" ]]; then
  PYTHON_BIN="/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
elif [[ -x "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3" ]]; then
  PYTHON_BIN="/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
fi

echo "==> Sử dụng Python: $PYTHON_BIN"
echo "==> Kiến trúc interpreter: $(lipo -archs "$PYTHON_BIN" 2>/dev/null || uname -m)"

"$PYTHON_BIN" -m venv .build-venv
# shellcheck disable=SC1091
source .build-venv/bin/activate
python -m pip install --upgrade pip pyinstaller

pyinstaller \
  --noconfirm \
  --clean \
  --onefile \
  --target-arch "$ARCH" \
  --name ftu-qc-demo \
  ftu_qc_mac_x86.py

echo "==> Kiểm tra kiến trúc Mach-O:"
lipo -archs dist/ftu-qc-demo || true
file dist/ftu-qc-demo

echo "==> Chạy kiểm thử 32 ca trực tiếp từ binary:"
./dist/ftu-qc-demo --test

deactivate || true
rm -rf .build-venv build ftu-qc-demo.spec

echo "Hoàn tất build ($ARCH): $SCRIPT_DIR/dist/ftu-qc-demo"
