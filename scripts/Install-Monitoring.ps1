# Installs the monitoring stack on one kind experiment cluster (docs/ALERTING.md):
#   kube-prometheus-stack (Prometheus, Alertmanager, Grafana, kube-state-metrics, node-exporter), Loki, Alloy,
#   OBI (OpenTelemetry eBPF Instrumentation: per-service request metrics for the boutique namespace, measured from the
#   kernel, observe only), and the LogQL alert rules for what Online Boutique users see (monitoring/loki-rules-boutique.yaml).
# Everything goes into namespace "monitoring". Helm runs from a pinned container image on the kind network; nothing
# is installed on this machine. Safe to run again (helm upgrade --install, idempotent edits).
#
# Before installing, the control plane's metrics endpoints are opened to the node address (kubeadm binds
# kube-controller-manager, kube-scheduler, etcd metrics and kube-proxy metrics to 127.0.0.1, so Prometheus, running
# in a pod, cannot reach them). The original static pod manifests are kept on the node in
# /etc/kubernetes/manifests-backup, the original kube-proxy config in .local\monitoring\<cluster>\. -SkipControlPlane
# leaves the control plane as it is.
#
#   .\scripts\Install-Monitoring.ps1 -Cluster sop-lab-3
param(
    [Parameter(Mandatory = $true)][string]$Cluster,
    [string]$KindExe = '',
    [switch]$SkipControlPlane
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_cluster.ps1')
function Need($ok, $msg) { if (-not $ok) { throw $msg } }

$HelmImage = 'alpine/helm:3.19.0'
$Ns = 'monitoring'
$Repos = @(
    @('prometheus-community', 'https://prometheus-community.github.io/helm-charts'),
    @('grafana', 'https://grafana.github.io/helm-charts'),
    @('open-telemetry', 'https://open-telemetry.github.io/opentelemetry-helm-charts')
)
$Releases = @(
    @{ Name = 'kps';   Chart = 'prometheus-community/kube-prometheus-stack'; Version = '93.10.0'; Values = 'kps-values.yaml' },
    @{ Name = 'loki';  Chart = 'grafana/loki';  Version = '7.7.0';  Values = 'loki-values.yaml' },
    @{ Name = 'alloy'; Chart = 'grafana/alloy'; Version = '1.16.0'; Values = 'alloy-values.yaml' },
    @{ Name = 'obi';   Chart = 'open-telemetry/opentelemetry-ebpf-instrumentation'; Version = '0.16.7'; Values = 'obi-values.yaml' }
)

Need ($Cluster -ne 'sg-prod-01') 'sg-prod-01 is not one of this project''s experiment clusters'
$cc = Resolve-ClusterConfig $Repo $Cluster $KindExe ''
$kc = $cc.Kubeconfig
Need ($cc.Kind -and (Test-Path -LiteralPath $cc.Kind)) 'kind.exe not found (install kind, put it on PATH, or pass -KindExe)'
Need (Test-Path -LiteralPath $kc) "admin kubeconfig not found: $kc"
$node = "$Cluster-control-plane"
Need ((& docker inspect -f '{{.State.Running}}' $node 2>$null) -eq 'true') "node container $node is not running"

$local = Join-Path $Repo ".local\monitoring\$Cluster"
$helmHome = Join-Path $Repo '.local\helm'
New-Item -ItemType Directory -Force $local, $helmHome | Out-Null
function Kube { & kubectl --kubeconfig $kc @args; if ($LASTEXITCODE -ne 0) { throw "kubectl $($args -join ' ') failed" } }

# helm runs in a container on the kind network, so it needs the cluster-internal API address
$internal = Join-Path $local 'admin-internal.kubeconfig'
$text = (& $cc.Kind get kubeconfig --internal --name $Cluster 2>$null) -join "`n"
Need ($LASTEXITCODE -eq 0 -and $text) 'kind get kubeconfig --internal failed'
[System.IO.File]::WriteAllText($internal, $text, (New-Object System.Text.UTF8Encoding($false)))

function Wait-ApiReady([int]$Seconds = 180) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    Start-Sleep -Seconds 5
    while ((Get-Date) -lt $deadline) {
        & kubectl --kubeconfig $kc get --raw /readyz 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return }
        Start-Sleep -Seconds 5
    }
    throw "API server of $Cluster not ready after $Seconds s"
}

if (-not $SkipControlPlane) {
    Write-Host "== control plane metrics on the node address ($node)"
    # Edits go through a temp file in the same filesystem and a rename, so kubelet never reads a half-written manifest;
    # an unchanged manifest is left alone (kubelet would not restart the pod anyway).
    $sh = @'
set -e
M=/etc/kubernetes/manifests
B=/etc/kubernetes/manifests-backup
T=/etc/kubernetes/manifests-edit
mkdir -p $B $T
changed=""
edit() {
  f=$1
  [ -f $B/$f ] || cp -p $M/$f $B/$f
  sed "$2" $M/$f > $T/$f
  if cmp -s $M/$f $T/$f; then rm -f $T/$f; else mv $T/$f $M/$f; changed="$changed $f"; fi
}
edit kube-controller-manager.yaml 's#--bind-address=127.0.0.1#--bind-address=0.0.0.0#'
edit kube-scheduler.yaml 's#--bind-address=127.0.0.1#--bind-address=0.0.0.0#'
edit etcd.yaml 's#--listen-metrics-urls=http://127.0.0.1:2381#--listen-metrics-urls=http://0.0.0.0:2381#'
rmdir $T 2>/dev/null || true
echo "manifests changed:${changed:- none}"
'@
    $out = ($sh -replace "`r", '') | & docker exec -i $node sh -s
    Need ($LASTEXITCODE -eq 0) "editing the static pod manifests on $node failed: $out"
    Write-Host "  $out"
    if ($out -notmatch 'none$') { Wait-ApiReady }

    $cm = (& kubectl --kubeconfig $kc -n kube-system get configmap kube-proxy -o json | Out-String) | ConvertFrom-Json
    $conf = $cm.data.'config.conf'
    Need ($conf -match '(?m)^metricsBindAddress:') 'kube-proxy config has no metricsBindAddress line'
    if ($conf -notmatch '(?m)^metricsBindAddress:\s*0\.0\.0\.0:10249\s*$') {
        $orig = Join-Path $local 'kube-proxy-config.conf.orig'
        if (-not (Test-Path -LiteralPath $orig)) { [System.IO.File]::WriteAllText($orig, $conf, (New-Object System.Text.UTF8Encoding($false))) }
        $new = $conf -replace '(?m)^metricsBindAddress:.*$', 'metricsBindAddress: 0.0.0.0:10249'
        $patch = Join-Path $local 'kube-proxy-patch.json'
        [System.IO.File]::WriteAllText($patch, (@{ data = @{ 'config.conf' = $new } } | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
        Kube -n kube-system patch configmap kube-proxy --type merge --patch-file $patch | Out-Null
        Remove-Item -LiteralPath $patch
        Kube -n kube-system rollout restart daemonset/kube-proxy | Out-Null
        Kube -n kube-system rollout status daemonset/kube-proxy --timeout=180s | Out-Null
        Write-Host '  kube-proxy metrics on 0.0.0.0:10249'
    } else { Write-Host '  kube-proxy metrics already on 0.0.0.0:10249' }
}

Write-Host "== namespace $Ns and the Grafana admin secret"
& kubectl --kubeconfig $kc create namespace $Ns --dry-run=client -o yaml | & kubectl --kubeconfig $kc apply -f - | Out-Null
$pwFile = Join-Path $local 'grafana-admin-password'
if (-not (Test-Path -LiteralPath $pwFile)) {
    $bytes = New-Object byte[] 18
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    $pw = [Convert]::ToBase64String($bytes) -replace '[+/=]', 'x'
    [System.IO.File]::WriteAllText($pwFile, $pw, (New-Object System.Text.UTF8Encoding($false)))
}
& kubectl --kubeconfig $kc -n $Ns create secret generic grafana-admin --from-literal=admin-user=admin "--from-file=admin-password=$pwFile" --dry-run=client -o yaml | & kubectl --kubeconfig $kc apply -f - | Out-Null
Write-Host "  Grafana user admin, password in $pwFile"

function Invoke-Helm {
    & docker run --rm --network kind `
        -v "${helmHome}:/helm" -v "$(Join-Path $Repo 'monitoring'):/values:ro" -v "${internal}:/kube/config:ro" `
        -e HELM_CACHE_HOME=/helm/cache -e HELM_CONFIG_HOME=/helm/config -e HELM_DATA_HOME=/helm/data -e KUBECONFIG=/kube/config `
        $HelmImage @args
    if ($LASTEXITCODE -ne 0) { throw "helm $($args -join ' ') failed" }
}

Write-Host '== helm repositories'
foreach ($r in $Repos) { Invoke-Helm repo add $r[0] $r[1] --force-update | Out-Null }
Invoke-Helm repo update | Out-Null

foreach ($rel in $Releases) {
    Write-Host "== $($rel.Name): $($rel.Chart) $($rel.Version)"
    Invoke-Helm upgrade --install $rel.Name $rel.Chart --version $rel.Version --namespace $Ns `
        -f "/values/$($rel.Values)" --wait --timeout 15m | Select-String -Pattern '^(STATUS|REVISION):' | ForEach-Object { "  $($_.Line)" }
}

# helm --wait counts a DaemonSet as ready before its pod runs
Kube -n $Ns rollout status daemonset/obi --timeout=300s | Out-Null

Write-Host '== Loki alert rules'
Kube apply -f (Join-Path $Repo 'monitoring\loki-rules-boutique.yaml') | Out-Null

Write-Host "== pods in $Ns"
Kube -n $Ns get pods
