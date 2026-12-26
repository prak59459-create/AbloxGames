# Installs everything JARVIS needs. It can be run again at any time: what is there already stays.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location $PSScriptRoot

function Find-Program($name, $places) {
    $found = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    return $places | Where-Object { Test-Path $_ } | Select-Object -First 1
}

function Install-Program($title, $name, $places, $installer) {
    $program = Find-Program $name $places
    if ($program) {
        Write-Host "$title は入っています: $program"
        return $program
    }
    Write-Host "$title を入れています…（$installer）"
    # The official installer, in a process of its own so that it can't change this one.
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm $installer | iex" | Out-Host
    $program = Find-Program $name $places
    if (-not $program) { throw "$title を入れられませんでした。" }
    return $program
}

try {
    if (-not [Environment]::Is64BitOperatingSystem) { throw "64 ビット版の Windows が必要です。" }

    $uv = Install-Program "uv（Python の管理）" "uv" @("$env:USERPROFILE\.local\bin\uv.exe") "https://astral.sh/uv/install.ps1"
    Install-Program "Ollama（AI モデルの実行）" "ollama" @("$env:LOCALAPPDATA\Programs\Ollama\ollama.exe") "https://ollama.com/install.ps1" | Out-Null

    Write-Host "Python と部品を入れています…"
    & $uv sync --locked --no-dev
    if ($LASTEXITCODE) { throw "Python の部品を入れられませんでした。" }

    $env:PYTHONUTF8 = "1"
    & ".venv\Scripts\jarvis.exe" setup
    if ($LASTEXITCODE) { throw "準備が終わっていません。上の [NG] を確認して、もう一度 setup.bat を実行してください。" }
    Write-Host "準備ができました。jarvis.bat で起動します。" -ForegroundColor Green
} catch {
    Write-Host "$_" -ForegroundColor Red
    exit 1
}
