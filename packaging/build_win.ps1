# Windows .exe 빌드 후 commander-win64.zip 생성. 사용: pwsh packaging/build_win.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$python = if (Test-Path ".venv/Scripts/python.exe") { ".venv/Scripts/python.exe" } else { "python" }

New-Item -ItemType Directory -Force -Path build | Out-Null
$env:QT_QPA_PLATFORM = "offscreen"
& $python -c "from PySide6.QtWidgets import QApplication; from commander.app import app_icon; app = QApplication([]); assert app_icon(256).pixmap(256, 256).save('build/Commander.ico', 'ICO')"

$koQm = & $python -c "from PySide6.QtCore import QLibraryInfo; from pathlib import Path; p = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)) / 'qtbase_ko.qm'; print(p if p.is_file() else '')"
if (-not $koQm -or -not (Test-Path $koQm)) {
    throw "qtbase_ko.qm not found in PySide6 translations"
}

& $python -m PyInstaller --noconfirm --windowed --name commander `
  --icon build/Commander.ico `
  --paths src `
  --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtQml `
  --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtQuick `
  --add-data "$koQm;translations" `
  packaging/launcher.py

if (-not (Get-ChildItem dist/commander -Recurse -Filter "qtbase_ko.qm")) {
    throw "qtbase_ko.qm is missing from the Windows package"
}

if (Test-Path dist/commander-win64.zip) {
    Remove-Item -Force dist/commander-win64.zip
}
Compress-Archive -Path dist/commander -DestinationPath dist/commander-win64.zip -Force
Get-Item dist/commander-win64.zip
