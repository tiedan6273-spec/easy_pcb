[CmdletBinding()]
param([string] $SkillsDirectory)

$ErrorActionPreference = "Stop"
$source = (Get-Item -LiteralPath (Join-Path $PSScriptRoot "..")).FullName
if (-not $SkillsDirectory) {
    $codexRoot = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path ([Environment]::GetFolderPath("UserProfile")) ".codex" }
    $SkillsDirectory = Join-Path $codexRoot "skills"
}
$parent = [IO.Path]::GetFullPath($SkillsDirectory)
$target = Join-Path $parent "pcb-design-workbench"
$manifestFile = "package-manifest.json"
$manifest = Get-Content -LiteralPath (Join-Path $source $manifestFile) -Encoding UTF8 -Raw | ConvertFrom-Json
if ($manifest.name -ne "pcb-design-workbench" -or $manifest.files.Count -lt 1) { throw "Invalid package manifest." }

function Resolve-PackageFile([string] $root, [string] $relative) {
    if ([IO.Path]::IsPathRooted($relative)) { throw "Expected a relative path." }
    $path = [IO.Path]::GetFullPath((Join-Path $root $relative))
    if (-not $path.StartsWith(($root.TrimEnd('\') + '\'), [StringComparison]::OrdinalIgnoreCase)) { throw "Invalid manifest path." }
    return $path
}
# Use .NET directly so the native Windows PowerShell child does not depend on
# the calling shell's PSModulePath for Get-FileHash module discovery.
function Get-PackageSha256([string] $path) {
    $stream = [IO.File]::OpenRead($path)
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
        finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
}

function Test-PackageFiles([string] $root) {
    foreach ($file in $manifest.files) {
        $path = Resolve-PackageFile $root $file.path
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
        if ((Get-PackageSha256 $path) -ne $file.sha256) { return $false }
    }
    return $true
}

if (Test-Path -LiteralPath $target) {
    $currentManifest = Join-Path $target $manifestFile
    if ((Test-Path -LiteralPath $currentManifest -PathType Leaf) -and
        (Get-PackageSha256 $currentManifest) -eq (Get-PackageSha256 (Join-Path $source $manifestFile)) -and
        (Test-PackageFiles $target)) {
        Write-Output "Verified existing installation: $target"
        return
    }
    throw "Destination already exists and differs. Back it up or choose -SkillsDirectory to install a separate copy: $target"
}
[IO.Directory]::CreateDirectory($parent) | Out-Null
$staging = Join-Path $parent (".pcb-workbench-" + [Guid]::NewGuid().ToString("N"))
[IO.Directory]::CreateDirectory($staging) | Out-Null
try {
    foreach ($file in $manifest.files) {
        $from = Resolve-PackageFile $source $file.path
        $to = Resolve-PackageFile $staging $file.path
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to)) | Out-Null
        [IO.File]::Copy($from, $to)
    }
    if (-not (Test-PackageFiles $staging)) { throw "Package verification failed." }
    Copy-Item -LiteralPath (Join-Path $source $manifestFile) -Destination (Join-Path $staging $manifestFile)
    [IO.Directory]::Move($staging, $target)
    Write-Output "Installed and verified: $target"
} finally {
    if (Test-Path -LiteralPath $staging) {
        $actual = (Get-Item -LiteralPath $staging).FullName
        if ([IO.Path]::GetDirectoryName($actual) -eq $parent -and [IO.Path]::GetFileName($actual) -match '^\.pcb-workbench-[0-9a-f]{32}$') {
            Remove-Item -LiteralPath $actual -Recurse -Force
        }
    }
}
