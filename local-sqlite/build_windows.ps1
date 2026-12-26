$ErrorActionPreference = "Stop"

# Đóng gói bản Local SQLite thành 1 file thực thi .exe duy nhất cho Windows x86_64 (x64)
# Yêu cầu: Python 3.11+ (64-bit) trên Windows

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

python -m venv .build-venv-win
& .\.build-venv-win\Scripts\python.exe -m pip install --upgrade pip pyinstaller

& .\.build-venv-win\Scripts\pyinstaller.exe `
  --noconfirm `
  --clean `
  --onefile `
  --name ftu-qc-demo-windows-x64 `
  ftu_qc_mac_x86.py

Write-Host "==> Kiểm thử 32 ca trực tiếp từ binary Windows x64:"
& .\dist\ftu-qc-demo-windows-x64.exe --test

$Hash = (Get-FileHash .\dist\ftu-qc-demo-windows-x64.exe -Algorithm SHA256).Hash.ToLower()
"$Hash  ftu-qc-demo-windows-x64.exe" | Out-File -Encoding ascii .\dist\ftu-qc-demo-windows-x64.exe.sha256
Write-Host "==> SHA256: $Hash"

Remove-Item -Recurse -Force .build-venv-win, build, ftu-qc-demo-windows-x64.spec
Write-Host "Hoàn tất build Windows x64: $ScriptDir\dist\ftu-qc-demo-windows-x64.exe"
