# Build dist\Yaitseslop-Setup.exe (needs NSIS 3: winget install NSIS.NSIS). Version is taken from version.txt.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$ver = (Get-Content -LiteralPath "$here\..\version.txt" -Raw).Trim()
$nsis = @("${env:ProgramFiles(x86)}\NSIS\makensis.exe", "$env:ProgramFiles\NSIS\makensis.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $nsis) { throw 'NSIS not found: winget install NSIS.NSIS' }
New-Item -ItemType Directory -Force "$here\..\dist" | Out-Null
& $nsis /INPUTCHARSET UTF8 "/DVERSION=$ver" "$here\yaitseslop.nsi"
if ($LASTEXITCODE) { throw "makensis failed ($LASTEXITCODE)" }
Write-Output "dist\Yaitseslop-Setup.exe  v$ver"
