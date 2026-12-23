# setup.ps1 - install everything kicad_release.py needs (Windows).
#   KiCad 9 (via winget), Python packages into KiCad's own Python, Interactive HTML BOM plugin.
# Usage (PowerShell):  powershell -ExecutionPolicy Bypass -File Windows\setup.ps1
$ErrorActionPreference = "Stop"

function Find-KiCadBin {
    $roots = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, "$env:LOCALAPPDATA\Programs")
    foreach ($r in $roots) {
        if (-not $r) { continue }
        $hit = Get-ChildItem -Path (Join-Path $r "KiCad") -Directory -ErrorAction SilentlyContinue |
               Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName "bin" } |
               Where-Object { Test-Path (Join-Path $_ "kicad-cli.exe") } | Select-Object -First 1
        if ($hit) { return $hit }
    }
    return $null
}

$bin = Find-KiCadBin
if (-not $bin) {
    Write-Host "== Installing KiCad 9 with winget" -ForegroundColor Cyan
    winget install --id KiCad.KiCad -e --accept-package-agreements --accept-source-agreements
    $bin = Find-KiCadBin
    if (-not $bin) { throw "KiCad not found after install. Install from https://www.kicad.org/download/windows/" }
}
Write-Host "== KiCad: $bin" -ForegroundColor Cyan
& (Join-Path $bin "kicad-cli.exe") version

$py = Join-Path $bin "python.exe"
Write-Host "== Installing Python packages into KiCad's Python ($py)" -ForegroundColor Cyan
& $py -m pip install --user --upgrade reportlab pypdf pypdfium2 svglib numpy pillow InteractiveHtmlBom

# convenience launcher next to the script
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcher = Join-Path $here "make_release.cmd"
@"
@echo off
REM Usage: make_release.cmd C:\path\to\project   (folder or .kicad_pro)
"$py" "%~dp0..\kicad_release.py" %*
"@ | Set-Content -Encoding ASCII $launcher

Write-Host "== Done. Make a release with:" -ForegroundColor Green
Write-Host "   $launcher C:\path\to\your\kicad\project"

