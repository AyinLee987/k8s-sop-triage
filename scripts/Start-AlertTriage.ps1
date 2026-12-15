# Starts alert-triggered triage on one kind experiment cluster (docs/ALERTING.md section 8):
#   alert-triage-holmes-<cluster>  HolmesGPT's HTTP server with the experiment's agent (docker/holmes-server.Dockerfile,
#                                  scripts/holmes_server.py): v4 prompt settings, basic SOP, metrics tool, read-only account
#   alert-triage-<cluster>         the Alertmanager webhook receiver (scripts/alert_receiver.py)
# and the Service monitoring/alert-triage (ExternalName -> alert-triage-<cluster>) that the Alertmanager route in
# monitoring/kps-values.yaml posts to. Needs the monitoring stack (scripts/Install-Monitoring.ps1).
#
# Both containers carry the label k8s-sop.cluster=<cluster>, so Run-Laptop.ps1 refuses to start an experiment on the
# cluster while they run (an injected fault would start a second investigation at the same time), and the usual
#   docker stop $(docker ps -q --filter "label=k8s-sop.cluster=<cluster>")
# stops them too. Docker restarting does not restart them; run this script again.
# Each alert-triggered investigation calls the model (the user agreed these need no quote beforehand; report the cost).
# Records: results\alert_triage\<cluster>\ (one folder per incident with report.md and incident.json, events.jsonl).
#
#   .\scripts\Start-AlertTriage.ps1 -Cluster sop-lab-3
#   .\scripts\Stop-AlertTriage.ps1 -Cluster sop-lab-3
#
# -RecordOnly -Tag <tag> (alert coverage, docs/ALERTING.md section 9): only the receiver, with --record-only: it handles
# every alert as above but calls no agent. Records go to results\alert_batch\<tag>\receiver-<cluster>\. Then
#   .\scripts\Run-Laptop.ps1 -Action alertbatch -Cluster sop-lab-3 -Tag <tag> -Scenarios ...
# is the only run that may start next to it.
param(
    [Parameter(Mandatory = $true)][string]$Cluster,
    [int]$Hours = 72,        # lifetime of the read-only token and the metrics token; run this script again before it ends
    [switch]$RecordOnly,
    [string]$Tag = '',
    [string]$KindExe = '',
    [switch]$OfflineReview
)
# Not 'Stop': in Windows PowerShell 5.1 a native command's stderr line becomes a terminating error under 'Stop'.
$ErrorActionPreference = 'Continue'
$Repo = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_cluster.ps1')
function Need($ok, $msg) { if (-not $ok) { throw $msg } }
function Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

$Runner = 'k8s-sop-runner'
$Image = 'k8s-sop-holmes-server'
$HolmesName = "alert-triage-holmes-$Cluster"
$ReceiverName = "alert-triage-$Cluster"

Need ($Cluster -ne 'sg-prod-01') 'sg-prod-01 is not one of this project''s experiment clusters'
Need (-not $RecordOnly -or $Tag -match '^[\w.-]+$') '-RecordOnly needs -Tag (letters, digits, . _ -)'
$cc = Resolve-ClusterConfig $Repo $Cluster $KindExe ''
$kc = $cc.Kubeconfig
Need ($cc.Kind -and (Test-Path -LiteralPath $cc.Kind)) 'kind.exe not found (install kind, put it on PATH, or pass -KindExe)'
Need (Test-Path -LiteralPath $kc) "admin kubeconfig not found: $kc"
Need (Test-Path -LiteralPath (Join-Path $Repo '.env')) ".env missing in $Repo"
Need ((& docker inspect -f '{{.State.Running}}' "$Cluster-control-plane" 2>$null) -eq 'true') "node container $Cluster-control-plane is not running"
& kubectl --kubeconfig $kc get --raw /readyz 2>&1 | Out-Null
Need ($LASTEXITCODE -eq 0) "API server of $Cluster is not ready"
& kubectl --kubeconfig $kc -n monitoring get statefulset alertmanager-kps-alertmanager 2>&1 | Out-Null
Need ($LASTEXITCODE -eq 0) "no Alertmanager in namespace monitoring: run .\scripts\Install-Monitoring.ps1 -Cluster $Cluster first"

Step 'no experiment running on this cluster'
$others = @(& docker ps --filter "ancestor=$Runner" --format '{{.Names}}|{{.Label "k8s-sop.cluster"}}|{{.Label "k8s-sop.role"}}' |
    Where-Object { $_ } | ForEach-Object { $n, $c, $r = $_ -split '\|'; if ($r -ne 'alert-triage' -and ($c -eq $Cluster -or -not $c)) { $n } })
Need ($others.Count -eq 0) "an experiment is running on cluster '$Cluster' (container $($others -join ', ')); wait for it or stop it first"

Step 'Alertmanager routes the Boutique alerts to the receiver'
$amConf = (& kubectl --kubeconfig $kc -n monitoring get secret alertmanager-kps-alertmanager -o 'jsonpath={.data.alertmanager\.yaml}' 2>$null | Out-String).Trim()
$amText = if ($amConf) { [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($amConf)) } else { '' }
Need ($amText -match 'holmes-triage') "Alertmanager on $Cluster has no holmes-triage route yet: run .\scripts\Install-Monitoring.ps1 -Cluster $Cluster (applies monitoring\kps-values.yaml)"

Step "read-only kubeconfig and metrics token ($Hours h)"
$clusterDir = Join-Path $Repo ".local\clusters\$Cluster"
New-Item -ItemType Directory -Force -Path $clusterDir | Out-Null
$internal = (& $cc.Kind get kubeconfig --internal --name $Cluster 2>$null) -join "`n"
Need ($LASTEXITCODE -eq 0 -and $internal) 'kind get kubeconfig --internal failed'
# UTF-8 without BOM: kubectl in the container rejects a BOM (same file scripts/Run-Laptop.ps1 writes)
[System.IO.File]::WriteAllText((Join-Path $clusterDir 'admin-internal.kubeconfig'), $internal + "`n", (New-Object System.Text.UTF8Encoding($false)))
& docker run --rm --network kind -v "${Repo}:/work" -e "ADMIN_CONTEXT=kind-$Cluster" -e "DIAG_HOURS=$Hours" $Runner mint
Need ($LASTEXITCODE -eq 0) 'minting the read-only kubeconfig failed'
$diag = Join-Path $clusterDir 'diag.kubeconfig'
$token = Join-Path $clusterDir 'metrics.token'
Need ((Test-Path -LiteralPath $diag) -and (Test-Path -LiteralPath $token)) "diag.kubeconfig or metrics.token missing in $clusterDir"

Step "image $Image (on top of $Runner)"
& docker build -q -t $Image -f (Join-Path $Repo 'docker\holmes-server.Dockerfile') (Join-Path $Repo 'docker') | Out-Null
Need ($LASTEXITCODE -eq 0) "docker build of $Image failed"

Step 'containers'
foreach ($n in $HolmesName, $ReceiverName) { & docker rm -f $n 2>&1 | Out-Null }
$results = if ($RecordOnly) { Join-Path $Repo "results\alert_batch\$Tag\receiver-$Cluster" } else { Join-Path $Repo "results\alert_triage\$Cluster" }
New-Item -ItemType Directory -Force -Path $results | Out-Null
# The repo is mounted read-only with .local hidden (the admin kubeconfig lives there); the containers get only the
# read-only kubeconfig and the metrics token. The receiver writes its records to results\alert_triage\<cluster>.
$common = @('--network', 'kind', '--label', "k8s-sop.cluster=$Cluster", '--label', 'k8s-sop.role=alert-triage',
            '-v', "${Repo}:/work:ro", '--tmpfs', '/work/.local', '-v', "${diag}:/creds/diag.kubeconfig:ro")
if ($RecordOnly) {
    $mode = @('--record-only')
} else {
    & docker run -d --name $HolmesName @common -v "${token}:/creds/metrics.token:ro" $Image /work/scripts/holmes_server.py | Out-Null
    Need ($LASTEXITCODE -eq 0) "could not start $HolmesName"
    $ok = $false
    for ($i = 0; $i -lt 60; $i++) {
        & docker exec $HolmesName curl -fsS -o /dev/null http://127.0.0.1:5050/readyz 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) { $ok = $true; break }
        if ((& docker inspect -f '{{.State.Running}}' $HolmesName 2>$null) -ne 'true') { break }
        Start-Sleep -Seconds 3
    }
    if (-not $ok) { & docker logs --tail 40 $HolmesName; throw "$HolmesName did not become ready" }
    $mode = @('--holmes-url', "http://${HolmesName}:5050")
    if ($OfflineReview) { $mode += '--offline-review' }
}
& docker run -d --name $ReceiverName @common -v "${results}:/out" $Image /work/scripts/alert_receiver.py `
    --cluster $Cluster @mode --out /out | Out-Null
Need ($LASTEXITCODE -eq 0) "could not start $ReceiverName"
$ok = $false
for ($i = 0; $i -lt 20; $i++) {
    & docker exec $ReceiverName curl -fsS -o /dev/null http://127.0.0.1:8080/healthz 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { $ok = $true; break }
    Start-Sleep -Seconds 2
}
if (-not $ok) { & docker logs --tail 40 $ReceiverName; throw "$ReceiverName did not become ready" }

Step "Service monitoring/alert-triage -> $ReceiverName"
$svc = @"
apiVersion: v1
kind: Service
metadata:
  name: alert-triage
  namespace: monitoring
  labels:
    app.kubernetes.io/part-of: alert-triage
  annotations:
    k8s-sop/what: "Alertmanager webhook target; the receiver runs in Docker on the kind network (scripts/Start-AlertTriage.ps1)"
spec:
  type: ExternalName
  externalName: $ReceiverName
"@
$svc | & kubectl --kubeconfig $kc apply -f - | Out-Null
Need ($LASTEXITCODE -eq 0) 'applying Service monitoring/alert-triage failed'
$probe = (& kubectl --kubeconfig $kc -n monitoring exec alertmanager-kps-alertmanager-0 -c alertmanager -- wget -qO- -T 5 http://alert-triage.monitoring.svc:8080/healthz 2>&1 | Out-String).Trim()
Need ($probe -eq '"ok"') "Alertmanager cannot reach the receiver through alert-triage.monitoring.svc (got: $probe)"

Write-Host ''
if ($RecordOnly) {
    Write-Host "Record-only receiver is on for $Cluster (no agent is called)." -ForegroundColor Green
    Write-Host "  next:     .\scripts\Run-Laptop.ps1 -Action alertbatch -Cluster $Cluster -Tag $Tag -Scenarios <ids>"
} else {
    Write-Host "Alert-triggered triage is on for $Cluster." -ForegroundColor Green
}
Write-Host "  records:  $results"
Write-Host "  status:   docker exec $ReceiverName curl -s http://127.0.0.1:8080/status"
Write-Host "  logs:     docker logs -f $ReceiverName$(if (-not $RecordOnly) { "   /   docker logs -f $HolmesName" })"
Write-Host "  tokens valid for $Hours h; stop with .\scripts\Stop-AlertTriage.ps1 -Cluster $Cluster"
