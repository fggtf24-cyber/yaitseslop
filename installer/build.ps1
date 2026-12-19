# Build dist\Yaitseslop-Setup.exe (needs NSIS 3: winget install NSIS.NSIS). Version is taken from version.txt.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$ver = (Get-Content -LiteralPath "$here\..\version.txt" -Raw).Trim()
$nsis = @("${env:ProgramFiles(x86)}\NSIS\makensis.exe", "$env:ProgramFiles\NSIS\makensis.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $nsis) { throw 'NSIS not found: winget install NSIS.NSIS' }
$dist = New-Item -ItemType Directory -Force "$here\..\dist"
$setup = Join-Path $dist.FullName 'Yaitseslop-Setup.exe'
# Keep the previous installer for downgrades before NSIS replaces the unversioned release asset.
if (Test-Path -LiteralPath $setup) {
    $previous = (Get-Item -LiteralPath $setup).VersionInfo.ProductVersion
    if ($previous -match '^\d+\.\d+\.\d+$' -and $previous -ne $ver) {
        $backup = Join-Path $dist.FullName "Yaitseslop-Setup-$previous.exe"
        if (-not (Test-Path -LiteralPath $backup)) { Copy-Item -LiteralPath $setup -Destination $backup }
    }
}
$flags = @('/INPUTCHARSET', 'UTF8', "/DVERSION=$ver")
# Include the last stable version for a fresh installation. An in-place upgrade also saves the local copy.
$baseline = Join-Path $dist.FullName 'base-1.4.0.zip'
if (Get-Command git -ErrorAction SilentlyContinue) {
    & git -C "$here\.." archive --format=zip "--output=$baseline" 7f0b57d71f2e168a7ab8b1d5f05f98673ea21bf7 -- app.py core.py stocks.py update.py version.txt requirements.txt README.md icon.ico installer/install.ps1 ui/index.html ui/logo.png
    if ($LASTEXITCODE) { Write-Warning 'No local history for 1.4.0. Only previously installed versions will be available.' }
}
if (Test-Path -LiteralPath $baseline) { $flags += '/DBASE_ROLLBACK' }
& $nsis @flags "$here\yaitseslop.nsi"
if ($LASTEXITCODE) { throw "makensis failed ($LASTEXITCODE)" }
Copy-Item -LiteralPath $setup -Destination (Join-Path $dist.FullName "Yaitseslop-Setup-$ver.exe") -Force
Write-Output "dist\Yaitseslop-Setup.exe  v$ver"
