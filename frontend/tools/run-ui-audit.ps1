param(
    [string]$Project = "New"
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$runtime = Join-Path $root "diagnostics\ui-audit-runtime"
$destination = Join-Path $root "diagnostics\ui-audit"
$version = "1.51.1"
$node = Get-Command node.exe -ErrorAction SilentlyContinue
$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (!$node -or !$npm) {
    throw "Node.js 18+ and npm are required on Windows. Install Node.js LTS, reopen PowerShell and rerun this script."
}
$nodeMajor = [int]((& $node.Source --version).TrimStart("v").Split(".")[0])
if ($nodeMajor -lt 18) { throw "Node.js 18+ is required." }

# Confirm that the real application is already available; never start jobs.
foreach ($url in @("http://127.0.0.1:8000/health", "http://localhost:5173")) {
    try {
        $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 10
        if ($response.StatusCode -ne 200) { throw "Unexpected HTTP status" }
    } catch {
        throw "Application unavailable: $url. Start the existing API and web containers first."
    }
}

New-Item -ItemType Directory -Force -Path $runtime, $destination | Out-Null
$module = Join-Path $runtime "node_modules\playwright"
$installed = Join-Path $module "package.json"
$installNeeded = $true
if (Test-Path $installed) {
    $metadata = Get-Content $installed -Raw | ConvertFrom-Json
    $installNeeded = $metadata.version -ne $version
}
if ($installNeeded) {
    & $npm.Source install --prefix $runtime --no-save --no-package-lock --no-audit --no-fund "playwright@$version"
    if ($LASTEXITCODE -ne 0) { throw "Playwright installation failed." }
}

$previousBrowsersPath = $env:PLAYWRIGHT_BROWSERS_PATH
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $runtime "browsers"
try {
    & $node.Source (Join-Path $module "cli.js") install chromium
    if ($LASTEXITCODE -ne 0) { throw "Chromium installation failed." }

    $stamp = Get-Date -Format "yyyyMMdd-HHmmss-fff"
    $out = Join-Path $destination $stamp
    $zip = "$out.zip"
    New-Item -ItemType Directory -Force -Path $out | Out-Null

    $script = Join-Path $PSScriptRoot "ui-audit.cjs"
    & $node.Source --check $script
    if ($LASTEXITCODE -ne 0) { throw "Audit script syntax check failed." }

    & $node.Source $script $module $out $Project
    $auditExit = $LASTEXITCODE

    if (Get-Command git.exe -ErrorAction SilentlyContinue) {
        & git.exe -C $root rev-parse HEAD | Set-Content (Join-Path $out "local-revision.txt") -Encoding ascii
    }
    # Keep partial reports even if a UI step fails.
    Compress-Archive -Path (Join-Path $out "*") -DestinationPath $zip -Force
    Write-Host ""
    Write-Host "PRIVATE AUDIT ARCHIVE: $zip"
    Write-Host "Audit exit code: $auditExit"
    if ($auditExit -ne 0) {
        Write-Warning "Some audit checks failed. Send the archive anyway; it contains the diagnostic evidence."
    }
    Write-Host "No paid comparison or save/approve action was requested by the audit."
    Invoke-Item $destination
    exit $auditExit
} finally {
    $env:PLAYWRIGHT_BROWSERS_PATH = $previousBrowsersPath
}
