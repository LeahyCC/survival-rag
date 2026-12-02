# Starts the Corpus Picker and prints its address.
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-picker.ps1
# Staging lives in the folder set by RAG_PICKER_STAGING_DIR (see config.py), so set that first to use another.

# Stop at the first failed step. Without this PowerShell would go on to start the server on a half-built page.
$ErrorActionPreference = 'Stop'

# The repo is the folder above scripts\. Found from this file's own location, so the script works from any
# current folder and on any drive letter (drive letters have moved on this PC before).
$repo = Split-Path -Parent $PSScriptRoot
$web = Join-Path $repo 'web'

# Native commands do not stop the script when they fail, so check each exit code by hand.
function Assert-Ok([string]$step) {
    if ($LASTEXITCODE -ne 0) { throw "$step failed (exit code $LASTEXITCODE)" }
}

# The server serves the built page, not the source. Build only when it is missing, so a normal start is fast.
# Delete web\dist to force a rebuild after changing the front end.
if (-not (Test-Path (Join-Path $web 'dist\picker.html'))) {
    # A fresh clone has no node_modules, and the build cannot run without them.
    if (-not (Test-Path (Join-Path $web 'node_modules'))) {
        npm --prefix $web install
        Assert-Ok 'npm install'
    }
    npm --prefix $web run build
    Assert-Ok 'npm run build'
}

# uv looks for pyproject.toml in the current folder, so run from the repo whatever folder we were called from.
Set-Location $repo

# `rag picker` listens on 127.0.0.1 only (port 8001, since 8000 is `rag serve`) and prints the address.
uv run rag picker
Assert-Ok 'rag picker'
