param([string]$OutputDirectory = (Join-Path $PSScriptRoot 'dist'))

$ErrorActionPreference = 'Stop'
$backend = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path (Split-Path -Parent $backend) 'medics_frontend'
$scratch = Join-Path $env:TEMP ('emedic-designer-build-' + [guid]::NewGuid())
$assets = Join-Path $scratch 'www'
New-Item -ItemType Directory -Path $assets -Force | Out-Null
$scripts = Join-Path $frontend 'node_modules\stimulsoft-reports-js\Scripts'

Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'designer.html'), (Join-Path $PSScriptRoot 'designer.js'), (Join-Path $PSScriptRoot 'sample.json'), (Join-Path $backend 'app\report_templates\prescription.mrt') -Destination $assets
foreach ($asset in @('reports', 'viewer', 'designer', 'blockly.editor')) {
    Copy-Item -LiteralPath (Join-Path $scripts "stimulsoft.$asset.pack.js") -Destination $assets
}
Copy-Item -LiteralPath (Join-Path (Split-Path -Parent $scripts) 'LICENSE.md') -Destination (Join-Path $assets 'Stimulsoft-LICENSE.md')
python -m PyInstaller --noconfirm --onefile --windowed --name 'E-Medic Prescription Designer' --add-data "$assets;www" --distpath $OutputDirectory --workpath (Join-Path $scratch 'build') --specpath $scratch (Join-Path $PSScriptRoot 'launcher.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller could not build the prescription designer.' }
