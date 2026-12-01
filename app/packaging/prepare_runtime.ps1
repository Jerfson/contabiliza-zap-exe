$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$RuntimeDir = Join-Path $Root "runtime"
$Downloads = Join-Path $RuntimeDir "_downloads"

New-Item -ItemType Directory -Force -Path $RuntimeDir, $Downloads | Out-Null

# 1. Node.js LTS Portátil (Windows x64)
$NodeVersion = "v20.18.1"
$NodeDir = Join-Path $RuntimeDir "node"
if (-not (Test-Path (Join-Path $NodeDir "node.exe"))) {
    $NodeZip = Join-Path $Downloads "node-$NodeVersion-win-x64.zip"
    $NodeUrl = "https://nodejs.org/dist/$NodeVersion/node-$NodeVersion-win-x64.zip"
    if (-not (Test-Path $NodeZip)) {
        Write-Host "Baixando Node.js portátil $NodeVersion..."
        Invoke-WebRequest -Uri $NodeUrl -OutFile $NodeZip
    }
    tar.exe -xf $NodeZip -C $Downloads
    Move-Item (Join-Path $Downloads "node-$NodeVersion-win-x64") $NodeDir
}

# 2. PostgreSQL Portátil (EDB binaries zip)
$PgVersion = "16.6-1"
$PgDir = Join-Path $RuntimeDir "pgsql"
if (-not (Test-Path (Join-Path $PgDir "bin\pg_ctl.exe"))) {
    $PgZip = Join-Path $Downloads "postgresql-$PgVersion-windows-x64-binaries.zip"
    $PgUrl = "https://get.enterprisedb.com/postgresql/postgresql-$PgVersion-windows-x64-binaries.zip"
    if (-not (Test-Path $PgZip)) {
        Write-Host "Baixando PostgreSQL portátil $PgVersion..."
        Invoke-WebRequest -Uri $PgUrl -OutFile $PgZip
    }
    tar.exe -xf $PgZip -C $RuntimeDir
}

# 3. Evolution API v2
$EvoDir = Join-Path $RuntimeDir "evolution-api"
if (-not (Test-Path (Join-Path $EvoDir "dist\main.js"))) {
    Write-Host "Preparando Evolution API v2 em $EvoDir..."
    if (-not (Test-Path (Join-Path $EvoDir "package.json"))) {
        git clone --depth 1 --branch 2.2.3 https://github.com/EvolutionAPI/evolution-api.git $EvoDir
    }
    $env:PATH = "$NodeDir;$env:PATH"
    $NpmCmd = Join-Path $NodeDir "npm.cmd"
    Push-Location $EvoDir
    & $NpmCmd ci
    & $NpmCmd run db:generate
    & $NpmCmd run build
    Pop-Location
}

Write-Host "Runtime local pronto em $RuntimeDir!"
