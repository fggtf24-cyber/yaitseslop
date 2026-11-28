# Yaitseslop - install from scratch: uv -> Python 3.12 -> libraries -> ffmpeg.
# Run by the installer from the program folder. ASCII only: PowerShell 5.1 reads BOM-less scripts as ANSI.
# Nothing goes to %TEMP%: with a non-Latin user name it is an 8.3 short path (C:\Users\ABCD~1\...) that
# PowerShell 5.1 can fail to resolve. Downloads and unpacking use <app>\tools\tmp instead.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if ((Split-Path -Leaf $root) -eq 'installer') { $root = Split-Path -Parent $root }  # script lives in <app>\installer
Set-Location -LiteralPath $root
$tmp = "$root\tools\tmp"
$env:TEMP = $tmp; $env:TMP = $tmp  # uv and pip also unpack into TEMP
$env:UV_CACHE_DIR = "$root\tools\uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$root\tools\python"
$env:UV_HTTP_TIMEOUT = '300'
$env:UV_NO_PROGRESS = '1'
$uv = "$root\tools\uv\uv.exe"
$py = "$root\.venv\Scripts\python.exe"

function Get-Zip($url, $name) {
    $zip = "$tmp\$name.zip"
    for ($i = 1; $i -le 3; $i++) {
        try { Invoke-WebRequest -UseBasicParsing $url -OutFile $zip; return $zip }
        catch { if ($i -eq 3) { throw }; Write-Output "  retry $i..."; Start-Sleep 3 }
    }
}

function Expand-To($zip, $dest) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $dest)
}

function Invoke-Native {
    # $args[0] = error message, the rest = command. uv prints progress to stderr: in PS 5.1 with 'Stop'
    # every stderr line would become a terminating error, so only the exit code counts here.
    $ErrorActionPreference = 'Continue'
    $msg, $exe, $rest = $args
    & $exe @rest 2>&1 | ForEach-Object { Write-Output "  $_" }
    if ($LASTEXITCODE) { throw $msg }
}

try {
    New-Item -ItemType Directory -Force $tmp | Out-Null

    Write-Output '[1/4] uv (Python manager)'
    if (-not (Test-Path -LiteralPath $uv)) {
        Expand-To (Get-Zip 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' 'uv') "$root\tools\uv"
    }

    Write-Output '[2/4] Python 3.12'
    if (-not (Test-Path -LiteralPath $py)) {
        Invoke-Native 'could not create the Python environment' $uv venv --python 3.12 --python-preference only-managed "$root\.venv"
    }

    Write-Output '[3/4] Libraries (window, images)'
    Invoke-Native 'could not install libraries' $uv pip install --python $py -r "$root\requirements.txt"

    Write-Output '[4/4] ffmpeg (~90 MB)'
    if (-not (Test-Path -LiteralPath "$root\tools\ffmpeg\bin\ffprobe.exe")) {
        $x = "$tmp\ffmpeg"
        Expand-To (Get-Zip 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' 'ffmpeg') $x
        $bin = (Get-ChildItem -LiteralPath $x -Directory | Select-Object -First 1).FullName + '\bin'
        New-Item -ItemType Directory -Force "$root\tools\ffmpeg\bin" | Out-Null
        Copy-Item -LiteralPath "$bin\ffmpeg.exe", "$bin\ffprobe.exe" -Destination "$root\tools\ffmpeg\bin"
    }
    Remove-Item -LiteralPath $tmp, "$root\tools\uv-cache" -Recurse -Force -ErrorAction SilentlyContinue
    Write-Output 'Done'
    exit 0
} catch {
    Write-Output "ERROR: $_ (line $($_.InvocationInfo.ScriptLineNumber))"
    exit 1
}
