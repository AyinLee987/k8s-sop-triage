# Stops alert-triggered triage on one cluster (docs/ALERTING.md section 8): the HolmesGPT server and the receiver.
# The containers are kept (docker logs still works) until the next Start-AlertTriage.ps1 replaces them. An
# investigation that is running is cut off; its record is not written. Alertmanager keeps routing the Boutique alerts
# to monitoring/alert-triage; the webhook fails and is retried, nothing else happens.
#
#   .\scripts\Stop-AlertTriage.ps1 -Cluster sop-lab-3
param([Parameter(Mandatory = $true)][string]$Cluster)
$ErrorActionPreference = 'Continue'
foreach ($n in "alert-triage-$Cluster", "alert-triage-holmes-$Cluster") {
    $running = (& docker inspect -f '{{.State.Running}}' $n 2>$null | Out-String).Trim()
    if ($running -eq 'true') {
        & docker stop $n | Out-Null
        Write-Host "stopped $n"
    } else {
        Write-Host "$n is not running"
    }
}
