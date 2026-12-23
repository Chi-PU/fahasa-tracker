# Runs one daily collection by hand (Task Scheduler calls Python directly; see register_task.ps1).
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
Push-Location $root
try {
    & $python -m fahasa_tracker run @args
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code
