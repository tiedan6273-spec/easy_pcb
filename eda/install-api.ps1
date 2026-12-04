[CmdletBinding()]
param(
    [string]$Destination = (Join-Path $env:LOCALAPPDATA 'pcb-design-workbench\easyeda-api-0394d633')
)
$ErrorActionPreference = 'Stop'
$revision = '0394d633a54f62979544dc0006df5d26efc424d5'
$repository = 'https://github.com/easyeda/easyeda-api-skill.git'
$target = [IO.Path]::GetFullPath($Destination)
$git = (Get-Command git -CommandType Application | Select-Object -First 1).Source
$npm = (Get-Command npm.cmd -CommandType Application | Select-Object -First 1).Source
$node = (Get-Command node -CommandType Application | Select-Object -First 1).Source
function Invoke-Checked([string]$Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable returned $LASTEXITCODE" }
}
if (Test-Path -LiteralPath $target) {
    throw "Destination already exists. Choose a new directory: $target"
}
$null = New-Item -ItemType Directory -Force -Path ([IO.Path]::GetDirectoryName($target))
$null = New-Item -ItemType Directory -Path $target
Push-Location -LiteralPath $target
try {
    Invoke-Checked $git @('init','--quiet')
    Invoke-Checked $git @('remote','add','origin',$repository)
    Invoke-Checked $git @('fetch','--quiet','--depth=1','origin',$revision)
    Invoke-Checked $git @('checkout','--quiet','--detach','FETCH_HEAD')
    $head = & $git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $head -ne $revision) { throw "Unexpected source revision: $head" }
    Invoke-Checked $npm @('ci','--ignore-scripts','--no-audit','--no-fund')
    Invoke-Checked $node @((Join-Path $PSScriptRoot 'repair-bridge-select.mjs'), $target)
    Invoke-Checked $node @('--check','scripts/bridge-server.mjs')
    Invoke-Checked $node @('--input-type=module','-e',"await import('ws')")
    Write-Output "Installed EasyEDA API $revision in $target"
} finally {
    Pop-Location
}
