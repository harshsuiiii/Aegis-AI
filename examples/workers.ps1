# PowerShell 7. Run from the repository root with the local services healthy.
$ErrorActionPreference = 'Stop'
if (!$env:AEGIS_OWNER) { throw 'Set AEGIS_OWNER privately first.' }
$headers = @{Authorization="Bearer $env:AEGIS_OWNER"}
$root = 'http://127.0.0.1:18081'
$api = "$root/api/v1"
function Start-AegisTestApi {
    Start-Process -FilePath .venv/Scripts/python.exe -ArgumentList '-m','uvicorn','aegis_api.main:create_app','--factory','--no-access-log','--port','18081' -WindowStyle Hidden -PassThru
}
function Wait-AegisApi($Process) {
    foreach ($i in 1..120) {
        if ($Process.HasExited) { throw 'API exited during startup' }
        try { Invoke-RestMethod "$root/ready" | Out-Null; return } catch { Start-Sleep -Seconds 1 }
    }
    throw 'Readiness timed out'
}
function Submit-AegisRecord($Url,$Auth,$Data) {
    Invoke-RestMethod -Method Post -Uri $Url -Headers $Auth -ContentType application/json -Body ($Data | ConvertTo-Json -Depth 10)
}
function Wait-AegisJob($Id,$State) {
    $end = [DateTime]::UtcNow.AddSeconds(120)
    do {
        $job = Invoke-RestMethod "$api/jobs/${Id}?$query" -Headers $read
        if ($job.state -eq $State) {return $job}
        if ($job.state -in 'completed','failed','cancelled') {throw "Unexpected state $($job.state) $($job.error_code)"}
        Start-Sleep -Milliseconds 20
    } while ([DateTime]::UtcNow -lt $end)
    throw "Timed out in $($job.state)"
}
$server = Start-AegisTestApi
$worker = $null
$project = $null
$log = Join-Path ([IO.Path]::GetTempPath()) ("aegis-" + [guid]::NewGuid() + ".log")
try {
    Wait-AegisApi $server
    $project = Submit-AegisRecord "$api/projects" $headers @{name='Local queue test'}
    $keys = "$api/projects/$($project.id)/keys"
    $query = "project_id=$($project.id)"
    $read = @{Authorization='Bearer ' + (Submit-AegisRecord $keys $headers @{scope='read'}).token}
    $write = @{Authorization='Bearer ' + (Submit-AegisRecord $keys $headers @{scope='write'}).token}
    $dataset = Submit-AegisRecord "$api/datasets?$query" $write @{name='All development cases'}
    $lines = Get-Content datasets/refunds-dev-v1.jsonl -Raw
    $version = Submit-AegisRecord "$api/datasets/$($dataset.id)/versions?$query" $write @{format='jsonl';content=$lines}
    $exp = Submit-AegisRecord "$api/experiments?$query" $write @{name='Recovery'}
    $path = "$api/experiments/$($exp.id)"
    $prompt = Submit-AegisRecord "$path/prompts?$query" $write @{}
    $body = @{version_id=$version.id;prompt_id=$prompt.id;model='fixture-v1'}
    $runs = "$path/runs?$query"
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $inline = Submit-AegisRecord "$runs&queued=false" ($write + @{'Idempotency-Key'='inline'}) $body
    "Inline submit to completion $($timer.ElapsedMilliseconds) ms"
    $work = Submit-AegisRecord $runs ($write + @{'Idempotency-Key'='restart'}) $body
    if ($work.status -ne 'pending') { throw 'Expected pending' }
    $worker = Start-Process -FilePath .venv/Scripts/python.exe -ArgumentList '-m','aegis_worker' -RedirectStandardError $log -WindowStyle Hidden -PassThru
    $running = Wait-AegisJob $work.id 'running'
    Stop-Process -Id $server.Id
    $server.WaitForExit()
    "Stopped API while running at $($running.processed)/50"
    $server = Start-AegisTestApi
    Wait-AegisApi $server
    $done = Wait-AegisJob $work.id 'completed'
    $saved = Invoke-RestMethod "$api/runs/$($work.id)?$query" -Headers $read
    if ($done.processed -ne 50 -or $saved.summary.scheduled -ne 50 -or $saved.summary.passes -ne $inline.summary.passes -or $saved.summary.unavailable -ne 45) {throw 'Restart mismatch'}
    $timer.Restart()
    $timed = Submit-AegisRecord $runs ($write + @{'Idempotency-Key'='timed'}) $body
    $submit = $timer.ElapsedMilliseconds
    $finished = Wait-AegisJob $timed.id 'completed'
    "Queued submit $submit ms, submit to observed completion $($timer.ElapsedMilliseconds) ms"
    $duplicate = .venv/Scripts/python.exe -c "import sys; from aegis_worker.__main__ import task; print(task.delay(sys.argv[1]).id)" $work.id
    if ($LASTEXITCODE -ne 0 -or !$duplicate) {throw 'Publish failed'}
    foreach ($i in 1..60) {
        if (Select-String -Quiet -LiteralPath $log -SimpleMatch "[$duplicate] succeeded") {break}
        Start-Sleep -Milliseconds 500
    }
    if (!(Select-String -Quiet -LiteralPath $log -SimpleMatch "[$duplicate] succeeded")) {throw 'Delivery not confirmed'}
    $again = Wait-AegisJob $work.id 'completed'
    $rows = (Invoke-RestMethod "$api/runs/$($work.id)/results?$query&limit=100" -Headers $read).items
    if ($again.attempts -ne 1 -or $rows.Count -ne 50 -or ($rows.case_id | Sort-Object -Unique).Count -ne 50) {throw 'Duplicate result'}
    "Restart and duplicate verified, 50 unique results, $($saved.summary.passes) passes, 45 unavailable"
    $stop = Submit-AegisRecord $runs ($write + @{'Idempotency-Key'='cancel'}) $body
    Wait-AegisJob $stop.id 'running' | Out-Null
    $cancelled = Invoke-RestMethod "$api/jobs/$($stop.id)/cancel?$query" -Method Post -Headers $write
    $partial = (Invoke-RestMethod "$api/runs/$($stop.id)/results?$query&limit=100" -Headers $read).items
    if ($cancelled.state -ne 'cancelled' -or $cancelled.processed -ne $partial.Count -or $partial.Count -ge 50) {throw 'Cancellation mismatch'}
    "Cancelled at $($partial.Count)/50 committed rows"
    $metrics = (Invoke-WebRequest "$root/metrics").Content
    if ($metrics -notmatch 'aegis_cases_total' -or $metrics.Contains($project.id)) {throw 'Metrics mismatch'}
    if (!(Select-String -Quiet -LiteralPath $log -SimpleMatch 'job.chunk')) {throw 'Missing worker spans'}
    "Worker spans and metrics verified. Local log $log"
    Start-Sleep -Seconds 7
    if ($env:AEGIS_CHECK_MONITORING) {
        $up = (Invoke-RestMethod 'http://127.0.0.1:19090/api/v1/targets').data.activeTargets[0]
        if ($up.health -ne 'up') {throw $up.lastError}
        $board = (Invoke-RestMethod 'http://127.0.0.1:13000/api/dashboards/uid/aegis-runs').dashboard
        foreach ($panel in $board.panels) {
            $q = [uri]::EscapeDataString($panel.targets[0].expr)
            $response = Invoke-RestMethod "http://127.0.0.1:19090/api/v1/query?query=$q"
            if ($response.status -ne 'success') {throw 'PromQL failed'}
        }
        "Prometheus up, $($board.panels.Count) Grafana queries checked"
    }
} finally {
    if ($project -and !$server.HasExited) {
        try { Invoke-RestMethod "$api/projects/$($project.id)" -Method Delete -Headers $headers | Out-Null } catch { Write-Warning 'Demo archive failed' }
    }
    if (!$server.HasExited) {Stop-Process -Id $server.Id}
    if ($worker -and !$worker.HasExited) {Stop-Process -Id $worker.Id}
}
