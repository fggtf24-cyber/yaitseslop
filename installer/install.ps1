# Yaitseslop - install from scratch: uv -> Python 3.12 -> libraries -> ffmpeg.
# Run by the installer from the program folder. ASCII only: PowerShell 5.1 reads BOM-less scripts as ANSI.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if ((Split-Path -Leaf $root) -eq 'installer') { $root = Split-Path -Parent $root }  # script lives in <app>\installer
Set-Location -LiteralPath $root
$env:UV_CACHE_DIR = "$root\tools\uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$root\tools\python"
$env:UV_HTTP_TIMEOUT = '300'
$env:UV_NO_PROGRESS = '1'
$uv = "$root\tools\uv\uv.exe"
$py = "$root\.venv\Scripts\python.exe"

function Get-Zip($url, $name) {
    $zip = Join-Path $env:TEMP "yaitseslop-$name.zip"
    for ($i = 1; $i -le 3; $i++) {
        try { Invoke-WebRequest -UseBasicParsing $url -OutFile $zip; return $zip }
        catch { if ($i -eq 3) { throw }; Write-Output "  retry $i..."; Start-Sleep 3 }
    }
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
    Write-Output '[1/4] uv (Python manager)'
    if (-not (Test-Path -LiteralPath $uv)) {
        $z = Get-Zip 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' 'uv'
        Expand-Archive -Force $z "$root\tools\uv"; Remove-Item $z
    }

    Write-Output '[2/4] Python 3.12'
    if (-not (Test-Path -LiteralPath $py)) {
        Invoke-Native 'could not create the Python environment' $uv venv --python 3.12 --python-preference only-managed "$root\.venv"
    }

    Write-Output '[3/4] Libraries (window, images)'
    Invoke-Native 'could not install libraries' $uv pip install --python $py -r "$root\requirements.txt"

    Write-Output '[4/4] ffmpeg (~90 MB)'
    if (-not (Test-Path -LiteralPath "$root\tools\ffmpeg\bin\ffprobe.exe")) {
        $z = Get-Zip 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' 'ffmpeg'
        $t = Join-Path $env:TEMP 'yaitseslop-ffmpeg'
        if (Test-Path $t) { Remove-Item -Recurse -Force $t }
        Expand-Archive -Force $z $t
        $bin = (Get-ChildItem $t -Directory | Select-Object -First 1).FullName + '\bin'
        New-Item -ItemType Directory -Force "$root\tools\ffmpeg\bin" | Out-Null
        Copy-Item "$bin\ffmpeg.exe", "$bin\ffprobe.exe" "$root\tools\ffmpeg\bin"
        Remove-Item -Recurse -Force $t, $z
    }
    Remove-Item -Recurse -Force "$root\tools\uv-cache" -ErrorAction SilentlyContinue
    Write-Output 'Done'
    exit 0
} catch {
    Write-Output "ERROR: $_"
    exit 1
}
