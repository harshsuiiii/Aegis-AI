# Requires PowerShell 7. Run with a local API and a private AEGIS_OWNER environment variable.
$ErrorActionPreference = 'Stop'
if (!$env:AEGIS_OWNER) { throw 'Capture the local owner token as described in README.md.' }
$api = 'http://127.0.0.1:18081/api/v1'
$owner = @{ Authorization = "Bearer $env:AEGIS_OWNER" }

function Submit-AegisRecord($Url, $Headers, $Data) {
    Invoke-RestMethod -Method Post -Uri $Url -Headers $Headers -ContentType 'application/json' -Body ($Data | ConvertTo-Json -Depth 16)
}

$project = Submit-AegisRecord "$api/projects" $owner @{ name = 'Refund comparison' }
$keys = "$api/projects/$($project.id)/keys"
$query = "project_id=$($project.id)"
$issued = @()
try {
    $issued += Submit-AegisRecord $keys $owner @{ scope = 'read' }
    $issued += Submit-AegisRecord $keys $owner @{ scope = 'write' }
    $read = @{ Authorization = "Bearer $($issued[0].token)" }
    $write = @{ Authorization = "Bearer $($issued[1].token)" }
    $dataset = Submit-AegisRecord "$api/datasets?$query" $write @{ name = 'Refund smoke test' }
    $versions = "$api/datasets/$($dataset.id)/versions?$query"
    $lines = Get-Content (Join-Path $PSScriptRoot '../datasets/refunds-dev-v1.jsonl') -TotalCount 5
    $version = Submit-AegisRecord $versions $write @{format='jsonl'; content=($lines -join "`n")}
    $experiment = Submit-AegisRecord "$api/experiments?$query" $write @{ name = 'Confirmation check' }
    $root = "$api/experiments/$($experiment.id)"
    $prompt = Submit-AegisRecord "$root/prompts?$query" $write @{ template='Check order {case_id}' }
    $settings = @{version_id=$version.id; prompt_id=$prompt.id}
    $runs = "$root/runs?$query"
    $baseline = Submit-AegisRecord $runs ($write + @{'Idempotency-Key'='baseline'}) ($settings + @{model='fixture-v1'})
    $variant = $settings + @{model='fixture-candidate-v1'}
    $candidate = Submit-AegisRecord $runs ($write + @{'Idempotency-Key'='candidate'}) $variant
    $compare = "$api/compare?$query&baseline=$($baseline.id)&candidate=$($candidate.id)"
    $original = (Invoke-WebRequest $compare -Headers $read).Content
    $report = $original | ConvertFrom-Json
    if ($report.baseline.summary.passes -ne 5 -or $report.candidate.summary.passes -ne 4 -or
        !$report.complete -or $report.paired_count -ne 5 -or ($report.regressions -join ',') -ne 'S-104') {
        throw 'Unexpected paired results'
    }
    $missing = Submit-AegisRecord $runs ($write + @{'Idempotency-Key'='missing'}) ($variant + @{withhold=@('S-104')})
    $partial = Invoke-RestMethod "$api/compare?$query&baseline=$($baseline.id)&candidate=$($missing.id)" -Headers $read
    if ($partial.complete -or $partial.paired_count -ne 4 -or $partial.candidate.summary.coverage -ne 0.8 -or
        ($partial.exclusions -join ',') -ne 'S-104') { throw 'Missing evidence was hidden' }
    $revised = ($lines -join "`n").Replace('"ordinary"', '"reviewed"')
    $next = Submit-AegisRecord $versions $write @{format='jsonl'; content=$revised}
    if ($next.digest -eq $version.digest -or (Invoke-WebRequest $compare -Headers $read).Content -cne $original) {
        throw 'Snapshot check failed'
    }
    $folder = Join-Path $PSScriptRoot "../reports/$($experiment.id)"
    New-Item -ItemType Directory -Path $folder | Out-Null
    Set-Content -LiteralPath "$folder/comparison.json" -Value $original -Encoding utf8NoBOM
    Invoke-WebRequest "$compare&format=csv" -Headers $read -OutFile "$folder/changes.csv"
    if (((Import-Csv "$folder/changes.csv").case_id -join ',') -ne 'S-104') { throw 'CSV mismatch' }
    "Baseline 5/5, candidate 4/5, 5 paired. S-104 regressed. Withheld coverage 4/5. Version 2 preserved the original comparison."
    "Project $($project.id)"
    (Resolve-Path $folder).Path
} finally {
    foreach ($credential in $issued) {
        Invoke-RestMethod "$keys/$($credential.id)" -Method Delete -Headers $owner | Out-Null
    }
}
