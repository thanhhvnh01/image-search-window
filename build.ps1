# Builds ImageSearch.zip in $Out. Needs Python 3.12 x64.
param([string]$Out = 'dist')
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
function Invoke-Checked { & $args[0] $args[1..($args.Count - 1)]; if ($LASTEXITCODE) { throw "Failed: $args" } }

if (-not (Test-Path .venv)) { Invoke-Checked python -m venv .venv }
$py = '.venv\Scripts\python.exe'
Invoke-Checked $py -m pip install -q --disable-pip-version-check -r requirements.txt
Invoke-Checked $py -m PyInstaller --noconfirm --clean --log-level ERROR --windowed --name ImageSearch --distpath $Out `
    --collect-data rapidocr --add-data 'models;models' --exclude-module sympy app.py

# RapidOCR's own detection/recognition models are replaced by the ones in models\
Remove-Item "$Out\ImageSearch\_internal\rapidocr\models\PP-OCRv6_*.onnx"
Copy-Item README.md, LICENSE, LICENSE-THIRD-PARTY.md "$Out\ImageSearch"
Compress-Archive -Force "$Out\ImageSearch" "$Out\ImageSearch.zip"
'{0:N0} MB' -f ((Get-Item "$Out\ImageSearch.zip").Length / 1MB)
