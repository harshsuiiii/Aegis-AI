#Requires -Version 7.4
[CmdletBinding()]
param([ValidateSet('install','smoke','restore','status','stop')][string]$Action='install')
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Push-Location (Split-Path $PSScriptRoot)
try {
    $private = '.cache/rehearsal.env'
    if ($env:AEGIS_DB_PASSWORD -or $env:COMPOSE_PROJECT_NAME) {
        throw 'Unset AEGIS_DB_PASSWORD and COMPOSE_PROJECT_NAME for this isolated rehearsal.'
    }
    if (!(Test-Path -LiteralPath $private)) {
        if ($Action -ne 'install') { throw 'Missing private rehearsal settings.' }
        $existing = docker volume ls --filter label=com.docker.compose.project=aegis-rehearsal --quiet
        if ($existing) { throw 'Existing release volumes detected. Restore the matching private settings first.' }
        New-Item -ItemType Directory -Path .cache -Force | Out-Null
        $password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
        New-Item -Path $private -ItemType File -Value "AEGIS_DB_PASSWORD=$password" | Out-Null
    }
    $stack = @('compose','--env-file',$private,'-f','compose.release.yaml')
    docker @stack config --quiet
    switch ($Action) {
        install {
            docker @stack build migrate dashboard
            docker @stack up --no-build -d --wait --wait-timeout 240
        }
        status { docker @stack ps -a }
        stop { docker @stack stop }
        restore {
            $script = (Get-Content -Raw infrastructure/recover.sh).Replace("`r", "")
            docker @stack exec -T postgres sh -c $script
        }
        smoke {
            docker @stack run --rm --no-deps seed python examples/deployment.py
            docker @stack exec -T api python examples/custom_grader.py
            docker @stack exec -T api alembic current
            $privateResponse = Invoke-WebRequest http://127.0.0.1:23001/local/projects -SkipHttpErrorCheck
            if ($privateResponse.StatusCode -notin 401,403) { throw 'Anonymous workspace access allowed.' }
            Invoke-WebRequest http://127.0.0.1:23001/demo | Out-Null
            $end = [DateTime]::UtcNow.AddSeconds(40)
            do {
                $up = (Invoke-RestMethod 'http://127.0.0.1:29090/api/v1/query?query=up').data.result
                if ($up.Count -eq 1 -and $up[0].metric.job -eq 'aegis' -and $up[0].value[1] -eq '1') {
                    Write-Output 'Dashboard and Prometheus target passed'
                    return
                }
                Start-Sleep -Seconds 2
            } while ([DateTime]::UtcNow -lt $end)
            throw 'Prometheus scrape failed'
        }
    }
} finally {
    Pop-Location
}
