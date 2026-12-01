$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$DistDir = Join-Path $Root "dist"
$OutAppDir = Join-Path $DistDir "desktop.dist"

Push-Location $Root

Write-Host "Compilando ContabilizaZap com Nuitka..."
python -m nuitka `
  --standalone `
  --assume-yes-for-downloads `
  --windows-console-mode=disable `
  --enable-plugin=anti-bloat `
  --include-package=app `
  --include-package=uvicorn `
  --include-package=fastapi `
  --include-package=pystray `
  --output-dir="$DistDir" `
  app/desktop.py
if ($LASTEXITCODE -ne 0) {
    Pop-Location
    exit $LASTEXITCODE
}

Write-Host "Copiando arquivos estáticos (public/)..."
Copy-Item -Path (Join-Path $Root "public") -Destination (Join-Path $OutAppDir "public") -Recurse -Force

$RuntimeSrc = Join-Path $Root "runtime"
if (Test-Path $RuntimeSrc) {
    Write-Host "Copiando runtime portátil (node, pgsql, evolution-api)..."
    $RuntimeDst = Join-Path $OutAppDir "runtime"
    New-Item -ItemType Directory -Force -Path $RuntimeDst | Out-Null
    foreach ($sub in @("node", "pgsql", "evolution-api")) {
        $src = Join-Path $RuntimeSrc $sub
        if (Test-Path $src) {
            Copy-Item -Path $src -Destination (Join-Path $RuntimeDst $sub) -Recurse -Force
        }
    }
}

Pop-Location
Write-Host "Build desktop concluído em: $OutAppDir"
