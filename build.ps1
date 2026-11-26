#Requires -Version 5.1
# 将 MP3 标签工具打包为 Windows 图形界面 EXE。
param([switch]$OneDir)

$ErrorActionPreference = 'Stop'
$projectPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$mode = if ($OneDir) { '--onedir' } else { '--onefile' }
$entry = Join-Path $PSScriptRoot 'AddLrcToMP3s.py'
Push-Location -LiteralPath $PSScriptRoot
try {
    $distPath = if ($OneDir) { 'build\smoke-dist' } else { 'dist' }
    & $projectPython -m PyInstaller $mode --windowed --noconfirm --name 'AddLrcToMP3s' --distpath $distPath --specpath build $entry
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE." }
}
finally {
    Pop-Location
}
