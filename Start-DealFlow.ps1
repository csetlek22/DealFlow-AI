param([switch]$ClassifyInbox, [switch]$OpenBrowser, [switch]$UseMainDatabase)

$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$frontend = Join-Path $PSScriptRoot 'src\frontend'
$next = Join-Path $frontend 'node_modules\next\dist\bin\next'
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $next)) {
    throw 'Install the Python and frontend dependencies first. See README.md.'
}
$node = (Get-Command node.exe).Source
$previous = $env:DEALFLOW_CLASSIFY_INBOX
$previousInbox = $env:DEALFLOW_FRESH_INBOX
$previousMarker = $env:DEALFLOW_LAUNCH_FILE
$marker = New-TemporaryFile
$env:DEALFLOW_LAUNCH_FILE = $marker.FullName
$status = $null
try {
    $env:DEALFLOW_FRESH_INBOX = if ($UseMainDatabase) { '0' } else { '1' }
    if (!$UseMainDatabase) { Write-Host 'Fresh inbox mode - dealflow-inbox.db' }
    if ($ClassifyInbox) { $env:DEALFLOW_CLASSIFY_INBOX = '1' }
    $api = Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -ArgumentList @(
        'src/serve_dealflow.py', $PID
    )
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if ($api.HasExited) { throw 'API startup failed. Check port 8000 and Python dependencies.' }
        try {
            $status = Invoke-RestMethod 'http://127.0.0.1:8000/api/sync/status' -TimeoutSec 2
            if ($status.launch_id -eq $marker.Name -and $status.automation_ready -and
                $status.scoped_imports -and $status.fresh_inbox -eq (!$UseMainDatabase)) { break }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    if ($attempt -ge 60 -or $api.HasExited) { throw 'The requested DealFlow API did not start. Check port 8000.' }
    Write-Host 'http://localhost:3000/conversations - Press Ctrl+C to stop.'
    if ($OpenBrowser) {
        $browserJob = Start-Job -ScriptBlock {
            $url = 'http://localhost:3000/conversations'
            for ($attempt = 0; $attempt -lt 30; $attempt++) {
                try {
                    $page = Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 10
                    if ($page.StatusCode -eq 200) {
                        Start-Process -FilePath $url
                        return
                    }
                } catch { }
                Start-Sleep -Seconds 1
            }
        }
    }
    Push-Location $frontend
    try {
        & $node $next dev --hostname 127.0.0.1 --port 3000
        if ($LASTEXITCODE -ne 0) { throw 'Frontend startup failed. Check port 3000.' }
    }
    finally { Pop-Location }
} finally {
    $env:DEALFLOW_FRESH_INBOX = $previousInbox
    $env:DEALFLOW_CLASSIFY_INBOX = $previous
    if ($browserJob) { Remove-Job -Job $browserJob -Force -ErrorAction SilentlyContinue }
    $env:DEALFLOW_LAUNCH_FILE = $previousMarker
    Remove-Item -LiteralPath $marker.FullName -ErrorAction SilentlyContinue
    if ($api -and !$api.HasExited) { [void]$api.WaitForExit(5000) }
}
