# Run the HolmesGPT experiments on this Windows machine, against the existing kind cluster.
#
# Which cluster: -Cluster, else ADMIN_CONTEXT=kind-<name> in .env, else sg-prod-01 (see scripts\_cluster.ps1).
# The laptop's .env has ADMIN_CONTEXT=kind-tiktok-k8s-lab, so it keeps using that cluster without any flag.
# Without the tiktok-k8s-lab folder next to this repo the lab app is skipped and only Online Boutique scenarios run.
#
#   .\scripts\Run-Laptop.ps1 -Action check                       # first time: cluster + runner image + tests
#   .\scripts\Run-Laptop.ps1 -Action pilot -Scenario R06         # one scenario
#   .\scripts\Run-Laptop.ps1 -Action batch                       # dev split x 3 repeats (about 1-2 hours)
#   .\scripts\Run-Laptop.ps1 -Action batch -Scenarios R06,R09 -Repeats 2 -Tag try1
#   .\scripts\Run-Laptop.ps1 -Action loop -Scenarios BH01,BH12 -Rounds 3 -MaxSteps 100 -Tag loop-pilot   # diagnose, fix, verify, repeat
#   .\scripts\Run-Laptop.ps1 -Action metrics                   # print the container metrics table (CPU throttling, memory, network counters)
#   .\scripts\Run-Laptop.ps1 -Action fix -Scenarios BH01,BH02 -Tag fix-v1    # no model: apply the correct fix step by step and record what users see
#   .\scripts\Run-Laptop.ps1 -Action noise                       # check the ambient noise applies and removes cleanly
#   .\scripts\Run-Laptop.ps1 -Action batch -Noise random -Tag noise1   # same scenarios with ambient noise
#   .\scripts\Run-Laptop.ps1 -Action alertbatch -Scenarios FL01,FL02 -Tag cov1 -Cluster sop-lab-3   # no model: which alerts fire
#       (needs .\scripts\Start-AlertTriage.ps1 -Cluster sop-lab-3 -RecordOnly -Tag cov1 first; docs/ALERTING.md section 9)
#
# Two clusters at once (docs/PARALLEL.md): the same batch in two windows, one per cluster, same tag, -Shard 1/2 and 2/2:
#   .\scripts\Run-Laptop.ps1 -Action batch -Scenarios FV01,FL01 -Repeats 4 -Tag x -Shard 1/2
#   .\scripts\Run-Laptop.ps1 -Action batch -Scenarios FV01,FL01 -Repeats 4 -Tag x -Shard 2/2 -Cluster sop-lab-2
# Each cluster runs one experiment at a time; files that belong to a cluster live in .local\clusters\<cluster>\.
#
# HolmesGPT and the harness run in a Linux container (docker/runner.Dockerfile) on Docker's "kind" network.
# The LLM key is read from this repo's .env inside the container; it is never printed or passed on a command line.
# Safety (same rules as tiktok-k8s-lab AGENTS.md): Docker Desktop is only started normally, never force-killed;
# no WSL shutdown; no PVC, namespace or cluster deletion.
[CmdletBinding()]
param(
    [ValidateSet('check', 'pilot', 'batch', 'loop', 'fix', 'metrics', 'validate', 'alertbatch', 'noise', 'shell', 'sweep', 'admission', 'anchoring')][string]$Action = 'check',
    [string]$Scenario = 'R06',
    [string]$Scenarios = '',
    [int]$Repeats = 3,
    [ValidateRange(1, 2147483647)][int]$MaxStarts, # batch/admission: persisted start cap per tag
    [switch]$AcceptLegacy, # batch: first adoption of reviewed pre-journal records only
    [switch]$LogWindowMs, # pilot/batch: opt in to the pinned fixed-time log experiment
    [switch]$LogFeedback, # pilot/batch: opt in to log query feedback
    [switch]$EndpointFeedback, # pilot/batch: EndpointSlice query hints for V4 Boutique learning only
    [switch]$CoachFeedback, # pilot/batch: verified tool error hints for V4 Boutique learning only
    [switch]$CoachFeedbackV2, # pilot/batch: also check unquoted query values on V4 Boutique learning runs
    [switch]$CartFeedback, # pilot/batch: cart log hints for V4 Boutique learning only
    [switch]$LogAssertions, # pilot/batch: V4 Boutique learning scenarios only
    [switch]$RouteCounts, # pilot/batch: include counts from the same frontend observation
    [switch]$SlowCheckoutCount, # pilot/batch: include only the slow checkout count for the same poll
    [switch]$SampleSummary, # pilot/batch: local Boutique summaries for new starts only, never backfill or replay
    [switch]$RetryFailed, # batch/admission: only after checking billing and reset
    [string]$Tag = '',
    [string]$Noise = '',        # batch/pilot: none | random | comma-separated ids from scenarios/noise.yaml
    [string]$Skills = '',       # batch/pilot: skill dirs relative to the repo, comma-separated; empty = no SOP
    [string]$Source = '',       # batch: handwritten (default) | generated | all
    [int]$MaxSteps = 0,         # batch/pilot: HolmesGPT step limit; 0 = the scripts' default (25)
    [string]$Frame = '',        # pilot/batch/loop: empty = the default framing (a real production incident, judge from evidence only); 'none' = the bare prompt
    [int]$Rounds = 3,           # loop: how many diagnose-fix-verify rounds the agent gets
    [int]$Observe = 0,          # validate: keep each fault this many more seconds and record the frontend's latency meanwhile
    [int]$Hold = 0,             # alertbatch: seconds each fault stays on after it is confirmed; 0 = the script's default (900)
    [int]$Settle = 0,           # anchoring: seconds of healthy traffic between the fresh pods and the fault
    [string]$Arms = '',         # anchoring: comma-separated arms (base,m2,m6,m5,re); empty = all
    [string]$Prompt = '',       # batch/pilot: auto (default) | v2 | v3 | v4
    [switch]$Finalize,          # batch: allow holdout scenarios and the third bank's test scenarios (only once the method is fixed)
    [switch]$Metrics,           # batch/pilot/loop: also give the agent the boutique_pod_metrics tool (CPU throttling, memory, pod network counters)
    [string]$Shard = '',        # batch: k/n, this cluster's share of the plan when n clusters run the same batch (docs/PARALLEL.md)
    [string]$Cluster = '',          # kind cluster name; empty = from .env / default (scripts\_cluster.ps1)
    [string]$KindExe = '',          # path to kind.exe; empty = lab copy or kind on PATH
    [string]$AdminKubeconfig = '',  # admin kubeconfig on this machine; empty = lab copy or ~\.kube\config
    [switch]$Rebuild
)
# Not 'Stop': in Windows PowerShell 5.1 any stderr line from a native command (docker progress, a failed
# probe) becomes a terminating error under 'Stop'. Every native call below checks $LASTEXITCODE instead.
$ErrorActionPreference = 'Continue'
if ($SampleSummary -and $Action -notin @('pilot', 'batch')) {
    throw "SampleSummary requires pilot or batch"
}
if ($LogWindowMs -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy)) {
    throw "LogWindowMs requires pilot or batch without AcceptLegacy"
}
if ($CoachFeedback -and $CoachFeedbackV2) {
    throw "Choose only one of CoachFeedback and CoachFeedbackV2"
}
$useToolCoach = $CoachFeedback -or $CoachFeedbackV2
$coachOption = if ($CoachFeedbackV2) { "CoachFeedbackV2" } else { "CoachFeedback" }
if ($useToolCoach -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy -or $LogFeedback -or $EndpointFeedback -or $CartFeedback)) {
    throw "$coachOption requires pilot or batch without AcceptLegacy, LogFeedback, EndpointFeedback or CartFeedback"
}
if ($useToolCoach -and $Prompt -cnotin @('', 'auto', 'v4')) {
    throw "$coachOption requires the auto or v4 prompt"
}
if ($CartFeedback -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy -or $LogFeedback -or $EndpointFeedback)) {
    throw "CartFeedback requires pilot or batch without AcceptLegacy, LogFeedback or EndpointFeedback"
}
if ($CartFeedback -and $Prompt -cnotin @('', 'auto', 'v4')) {
    throw "CartFeedback requires the auto or v4 prompt"
}
if ($EndpointFeedback -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy -or $LogFeedback)) {
    throw "EndpointFeedback requires pilot or batch without AcceptLegacy or LogFeedback"
}
if ($EndpointFeedback -and $Prompt -cnotin @('', 'auto', 'v4')) {
    throw "EndpointFeedback requires the auto or v4 prompt"
}
if ($LogFeedback -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy)) {
    throw "LogFeedback requires pilot or batch without AcceptLegacy"
}
if ($LogAssertions -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy)) {
    throw "LogAssertions requires pilot or batch without AcceptLegacy"
}
if ($RouteCounts -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy)) {
    throw "RouteCounts requires pilot or batch without AcceptLegacy"
}
if ($SlowCheckoutCount -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy -or $RouteCounts)) {
    throw "SlowCheckoutCount requires pilot or batch without AcceptLegacy or RouteCounts"
}
if ($SlowCheckoutCount -and $Prompt -cnotin @('', 'auto', 'v4')) {
    throw "SlowCheckoutCount requires the auto or v4 prompt"
}
if (($RouteCounts -or $LogAssertions) -and $Prompt -cnotin @('', 'auto', 'v4')) {
    throw "RouteCounts and LogAssertions require the auto or v4 prompt"
}
if (($MaxStarts -or $RetryFailed) -and $Action -notin @('batch', 'admission')) {
    throw "MaxStarts and RetryFailed are supported only for batch and admission"
}
if (($RetryFailed -or $AcceptLegacy) -and -not $Tag) {
    throw "RetryFailed and AcceptLegacy require an explicit Tag"
}
if ($AcceptLegacy -and $Action -ne 'batch') {
    throw "AcceptLegacy is supported only for batch"
}
# Only an omitted selection may fall back to the default experiment.
$hasSingle = $PSBoundParameters.ContainsKey('Scenario')
$hasList = $PSBoundParameters.ContainsKey('Scenarios')
if ($Action -eq 'batch') {
    if ($hasSingle -and -not $hasList) {
        throw "Batch requires -Scenarios for an explicit selection, including a single ID"
    }
    if ($hasList) {
        # Accept both quoted comma lists with spaces and the space-joined array form.
        $Scenarios = $Scenarios.Trim() -replace '\s*,\s*', ',' -replace '\s+', ','
        $seenIds = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
        foreach ($id in $Scenarios.Split(',')) {
            if (-not $id -or -not $seenIds.Add($id)) {
                throw "Scenarios must contain distinct, nonempty IDs"
            }
        }
    }
} elseif ($Action -eq 'pilot') {
    if (($hasList -and -not $hasSingle) -or -not $Scenario -or $Scenario -match '[,\s]') {
        throw "Pilot requires -Scenario with one nonempty ID for an explicit selection"
    }
}
if ($Action -in @('pilot', 'batch', 'loop') -and $Frame -cnotin @('', 'prod', 'none')) {
    throw "Frame must be prod or none"
}
# 'a,b' typed unquoted reaches a [string] parameter as 'a b'; put the commas back.
if ($Action -ne 'batch') { $Scenarios = $Scenarios -replace '\s+', ',' }
$Noise = $Noise -replace '\s+', ','
$Skills = $Skills -replace '\s+', ','
$Arms = $Arms -replace '\s+', ','
$Repo = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_cluster.ps1')
$cc = Resolve-ClusterConfig $Repo $Cluster $KindExe $AdminKubeconfig
$Cluster = $cc.Cluster; $Kind = $cc.Kind; $labKube = $cc.Kubeconfig; $Lab = $cc.Lab; $HasLab = $cc.HasLab
$Image = 'k8s-sop-runner'

function Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Need($ok, $msg) { if (-not $ok) { throw $msg } }

Need ($Kind -and (Test-Path -LiteralPath $Kind)) "kind.exe not found (install kind, put it on PATH, or pass -KindExe)"
Need (Test-Path -LiteralPath $labKube) "admin kubeconfig not found: $labKube (pass -AdminKubeconfig or set ADMIN_KUBECONFIG in .env)"
if (-not $HasLab) {
    Write-Host "tiktok-k8s-lab not found next to this repo ($Lab): skipping the lab app; only Online Boutique scenarios will run." -ForegroundColor Yellow
}
Write-Host "cluster: $Cluster   kind: $Kind   kubeconfig: $labKube"
Need (Test-Path -LiteralPath (Join-Path $Repo '.env')) ".env missing in $Repo (copy windows.env.example and fill LLM_API_KEY)"

Step 'Docker Desktop'
& docker info --format '{{.ServerVersion}}' 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Docker engine not running; starting Docker Desktop (normal start, up to 3 minutes)...'
    & docker desktop start --timeout 180 2>&1 | Out-Host
    for ($i = 0; $i -lt 36; $i++) {
        & docker info --format '{{.ServerVersion}}' 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep -Seconds 5
    }
    Need ($LASTEXITCODE -eq 0) 'Docker engine is not reachable. Open Docker Desktop normally, wait until it says Engine running, then retry (do not force-kill it).'
}

# `docker info` can succeed while the engine cannot list containers (2026-11-21: the drive holding Docker's data was
# full; every listing returned HTTP 500 and the next check reported "cluster not found" and suggested rebuilding it).
& docker ps -q 2>&1 | Out-Null
Need ($LASTEXITCODE -eq 0) "Docker is running but cannot list containers (docker ps failed). The cluster is probably still there. Check free space on the drive that holds Docker's data, then restart Docker Desktop normally. Do not reset or purge Docker's data and do not rebuild the cluster."

Step "kind cluster '$Cluster'"
$clusters = & $Kind get clusters 2>&1 | Where-Object { $_ -is [string] }
Need ($clusters -contains $Cluster) "kind cluster '$Cluster' not found (kind get clusters: $($clusters -join ', ')). Pass -Cluster or set ADMIN_CONTEXT=kind-<name> in .env"

# kind nodes are created with restart=on-failure, so after Docker Desktop restarts the node is often stopped.
# Every node of the cluster (control-plane and workers), not only the control-plane.
$node = "$Cluster-control-plane"
$allNodes = @(& $Kind get nodes --name $Cluster 2>$null | Where-Object { $_ -is [string] -and $_.Trim() })
if ($allNodes.Count -eq 0) { $allNodes = @($node) }
foreach ($n in $allNodes) {
    $running = (& docker inspect -f '{{.State.Running}}' $n 2>&1 | Out-String).Trim()
    if ($running -ne 'true') {
        Step "starting stopped kind node $n (normal docker start)"
        & docker start $n 2>&1 | Out-Host
        Need ($LASTEXITCODE -eq 0) "could not start $n"
    }
}
for ($i = 0; $i -lt 30; $i++) {
    & kubectl --kubeconfig $labKube --context "kind-$Cluster" get --raw /readyz 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Seconds 4
}
Need ($LASTEXITCODE -eq 0) 'kind API server did not become ready within 2 minutes'

# Ownership check (same intent as the lab's Assert-LabContext, written so Windows PowerShell 5.1 can run it):
# the node container must carry this cluster's kind label and the API server must be on loopback.
$nodeInfo = (& docker inspect $node 2>$null | Out-String | ConvertFrom-Json)[0]
Need ($nodeInfo.Config.Labels.'io.x-k8s.kind.cluster' -eq $Cluster) "container $node is not the kind node of cluster '$Cluster'"
$server = (& kubectl --kubeconfig $labKube --context "kind-$Cluster" config view --minify -o "jsonpath={.clusters[0].cluster.server}" 2>$null | Out-String).Trim()
Need ($server -match '^https://(127\.0\.0\.1|localhost):\d+$') "refusing to write: API server '$server' is not a loopback address"

if ($HasLab) {
# Images the scenarios need must already be inside the kind node (imagePullPolicy: Never).
$nodeImages = (& docker exec $node crictl images 2>&1 | Out-String)
foreach ($v in 'v1', 'v2') {
    if ($nodeImages -notmatch "tiktok-k8s-lab\s+$v\b") {
        $archive = Join-Path $Lab ".local\images-$v.tar"
        if (-not (Test-Path -LiteralPath $archive)) {
            Step "building app image $v"
            & docker build --platform linux/amd64 --target runtime --build-arg "APP_VERSION=$v" -t "tiktok-k8s-lab:$v" $Lab
            Need ($LASTEXITCODE -eq 0) "docker build of tiktok-k8s-lab:$v failed"
            & docker pull --platform linux/amd64 redis:7.4.2-alpine
            Need ($LASTEXITCODE -eq 0) 'docker pull redis failed'
            & docker image save --platform linux/amd64 --output $archive "tiktok-k8s-lab:$v" redis:7.4.2-alpine
            Need ($LASTEXITCODE -eq 0) 'docker image save failed'
        }
        Step "loading app image $v into the kind node"
        & $Kind load image-archive $archive --name $Cluster 2>&1 | Out-Host
        Need ($LASTEXITCODE -eq 0) "kind load of $archive failed"
    }
}

# The app must be deployed and healthy. Applying the lab manifests is idempotent.
# The lab app's namespace is tiktok-k8s-lab on every cluster (k8s\namespace.yaml in the lab), whatever the cluster is called.
function K { & kubectl --kubeconfig $labKube --context "kind-$Cluster" -n tiktok-k8s-lab --request-timeout=30s @args }
K get deploy api 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Step 'deploying the lab app'
    $pw = Join-Path $Lab '.local\redis-password.txt'
    $conf = Join-Path $Lab '.local\redis-auth.conf'
    Need ((Test-Path -LiteralPath $pw) -and (Test-Path -LiteralPath $conf)) 'Redis password files missing in tiktok-k8s-lab\.local (run its Setup.ps1 once)'
    K apply -f (Join-Path $Lab 'k8s\namespace.yaml') | Out-Host
    K get secret redis-auth 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        # values come from files; nothing secret is printed
        K create secret generic redis-auth "--from-file=password=$pw" "--from-file=redis-auth.conf=$conf" | Out-Host
        Need ($LASTEXITCODE -eq 0) 'creating the redis-auth secret failed'
    }
    K apply -k (Join-Path $Lab 'k8s') | Out-Host
    Need ($LASTEXITCODE -eq 0) 'kubectl apply -k failed'
}
Step 'waiting for redis, api, worker'
foreach ($w in 'statefulset/redis', 'deployment/api', 'deployment/worker') {
    K rollout status $w --timeout=180s 2>&1 | Out-Host
    Need ($LASTEXITCODE -eq 0) "$w is not ready"
}
}   # end if ($HasLab): lab images and lab app

Step 'kubeconfig for containers on the kind network'
$local = Join-Path $Repo '.local'
# one folder per cluster (scripts/laptop_entry.sh reads the same path), so two clusters' runs never share credentials
$clusterDir = Join-Path $local "clusters\$Cluster"
New-Item -ItemType Directory -Force -Path $clusterDir | Out-Null
$internal = (& $Kind get kubeconfig --internal --name $Cluster 2>$null) -join "`n"
Need ($LASTEXITCODE -eq 0 -and $internal) 'kind get kubeconfig --internal failed'
# UTF-8 without BOM: kubectl in the container rejects a BOM.
[System.IO.File]::WriteAllText((Join-Path $clusterDir 'admin-internal.kubeconfig'), $internal + "`n", (New-Object System.Text.UTF8Encoding($false)))

& docker image inspect $Image 2>&1 | Out-Null
if ($Rebuild -or $LASTEXITCODE -ne 0) {
    Step "building runner image '$Image' (first time takes a few minutes)"
    & docker build -t $Image -f (Join-Path $Repo 'docker\runner.Dockerfile') $Repo
    Need ($LASTEXITCODE -eq 0) 'docker build failed'
}

# api variants for the "slow but healthy" scenarios (L01-L03): v3 = request log, v3.1 = v3 + a code defect.
# They are derived from a copy of the lab's source (lab_variants/make_variants.py); the lab folder is only read.
$nodeImages = (& docker exec $node crictl images 2>&1 | Out-String)
if ($HasLab -and ($Rebuild -or $nodeImages -notmatch 'tiktok-k8s-lab\s+v3\s' -or $nodeImages -notmatch 'tiktok-k8s-lab\s+v3\.1\s')) {
    Step 'building api variants v3 and v3.1'
    & docker image inspect tiktok-k8s-lab:v1 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        & docker load --input (Join-Path $Lab '.local\images-v1.tar') | Out-Host
        Need ($LASTEXITCODE -eq 0) 'docker load of the v1 image failed'
    }
    & docker run --rm -v "${Repo}:/work" -v "${Lab}:/lab:ro" --entrypoint python $Image /work/lab_variants/make_variants.py /lab /work/.local/variants
    Need ($LASTEXITCODE -eq 0) 'make_variants.py failed (has the lab source changed?)'
    $vdir = Join-Path $local 'variants'
    $dockerfile = "FROM tiktok-k8s-lab:v1`nARG APP_VERSION`nENV APP_VERSION=`$APP_VERSION`nCOPY app ./app`n"
    foreach ($v in 'v3', 'v3.1') {
        [System.IO.File]::WriteAllText((Join-Path $vdir "$v\Dockerfile"), $dockerfile, (New-Object System.Text.UTF8Encoding($false)))
        & docker build --platform linux/amd64 --build-arg "APP_VERSION=$v" -t "tiktok-k8s-lab:$v" (Join-Path $vdir $v)
        Need ($LASTEXITCODE -eq 0) "docker build of tiktok-k8s-lab:$v failed"
    }
    $varArchive = Join-Path $vdir 'images-variants.tar'
    & docker image save --output $varArchive tiktok-k8s-lab:v3 tiktok-k8s-lab:v3.1
    Need ($LASTEXITCODE -eq 0) 'docker image save of the variants failed'
    & $Kind load image-archive $varArchive --name $Cluster 2>&1 | Out-Host
    Need ($LASTEXITCODE -eq 0) 'kind load of the variants failed'
}

$runArgs = @()
switch ($Action) {
    'check'    { $runArgs = @('check') }
    'pilot'    {
        $runArgs = @('pilot', $Scenario)
        if ($Noise) { $runArgs += @('--noise', $Noise) }
        if ($Frame) { $runArgs += @('--frame', $Frame) }
        if ($Prompt) { $runArgs += @('--prompt', $Prompt) }
        if ($Skills) { $runArgs += @('--skills', $Skills) }
        if ($MaxSteps -gt 0) { $runArgs += @('--max-steps', "$MaxSteps") }
        if ($Metrics) { $runArgs += '--metrics' }
    }
    'noise'    { $runArgs = @('noise') }
    'alertbatch' { Need ([bool]$Tag) '-Action alertbatch needs -Tag (the same tag as Start-AlertTriage.ps1 -RecordOnly)'; $runArgs = @('alertbatch', '--tag', $Tag); if ($Scenarios) { $runArgs += ($Scenarios -split ',') } else { $runArgs += $Scenario }; if ($Hold -gt 0) { $runArgs += @('--hold', "$Hold") } }
    'validate' { $runArgs = @('validate'); if ($Scenarios) { $runArgs += ($Scenarios -split ',') } else { $runArgs += $Scenario }; if ($Observe -gt 0) { $runArgs += @('--observe', "$Observe") } }
    'loop'     { $runArgs = @('loop'); if ($Scenarios) { $runArgs += ($Scenarios -split ',') } else { $runArgs += $Scenario }; $runArgs += @('--rounds', "$Rounds"); if ($Frame) { $runArgs += @('--frame', $Frame) }; if ($Tag) { $runArgs += @('--tag', $Tag) }; if ($Skills) { $runArgs += @('--skills', $Skills) }; if ($MaxSteps -gt 0) { $runArgs += @('--max-steps', "$MaxSteps") }; if ($Metrics) { $runArgs += '--metrics' } }
    'fix'      { $runArgs = @('fix'); if ($Scenarios) { $runArgs += ($Scenarios -split ',') } else { $runArgs += $Scenario }; if ($Tag) { $runArgs += @('--tag', $Tag) } }
    'metrics'  { $runArgs = @('metrics') }   # no agent: print the metrics table the agent's tool would return
    'shell'    { $runArgs = @('shell') }
    'sweep'    { $runArgs = @('sweep') }
    # single-cause anchoring experiment (scripts/anchoring_pilot.py): learning and validation scenarios only
    'anchoring' { $runArgs = @('anchoring', '--scenarios', $Scenarios, '--repeats', "$Repeats"); if ($Arms) { $runArgs += @('--arms', $Arms) }; if ($Settle -gt 0) { $runArgs += @('--settle', "$Settle") }; if ($Tag) { $runArgs += @('--tag', $Tag) }; if ($Skills) { $runArgs += @('--skills', $Skills) }; if ($MaxSteps -gt 0) { $runArgs += @('--max-steps', "$MaxSteps") }; if ($Metrics) { $runArgs += '--metrics' } }
    # admission check: -Skills is the ONE library to test, each run gets a random half of its entries (scripts/admission.py)
    'admission' {
        $runArgs = @('admission', '--lib', $Skills, '--scenarios', $Scenarios, '--repeats', "$Repeats")
        if ($Tag) { $runArgs += @('--tag', $Tag) }
        if ($MaxSteps -gt 0) { $runArgs += @('--max-steps', "$MaxSteps") }
        if ($Metrics) { $runArgs += '--metrics' }
        if ($MaxStarts) { $runArgs += @('--max-starts', "$MaxStarts") }
        if ($RetryFailed) { $runArgs += '--retry-failed' }
    }
    'batch'    {
        $runArgs = @('batch', '--repeats', "$Repeats")
        if ($Scenarios) { $runArgs += @('--scenarios', $Scenarios) }
        if ($Tag) { $runArgs += @('--tag', $Tag) }
        if ($Noise) { $runArgs += @('--noise', $Noise) }
        if ($Skills) { $runArgs += @('--skills', $Skills) }
        if ($Source) { $runArgs += @('--source', $Source) }
        if ($MaxSteps -gt 0) { $runArgs += @('--max-steps', "$MaxSteps") }
        if ($Frame) { $runArgs += @('--frame', $Frame) }
        if ($Prompt) { $runArgs += @('--prompt', $Prompt) }
        if ($Finalize) { $runArgs += '--finalize' }
        if ($Metrics) { $runArgs += '--metrics' }
        if ($Shard) { $runArgs += @('--shard', $Shard) }
        if ($MaxStarts) { $runArgs += @('--max-starts', "$MaxStarts") }
        if ($RetryFailed) { $runArgs += '--retry-failed' }
        if ($AcceptLegacy) { $runArgs += '--accept-legacy' }
    }
}
if ($LogWindowMs) { $runArgs += '--log-window-ms' }
# The runner mounts this repo read-write at /work. Summaries stay under .local\holmes-samples\<record digest>\.
if ($SampleSummary) { $runArgs += @('--sample-dir', '/work/.local/holmes-samples') }
if ($LogFeedback) { $runArgs += '--log-feedback' }
if ($LogAssertions) { $runArgs += '--log-assertions' }
if ($RouteCounts) { $runArgs += '--route-counts' }
if ($SlowCheckoutCount) { $runArgs += '--slow-checkout-count' }
if ($EndpointFeedback) { $runArgs += '--endpoint-feedback' }
if ($CartFeedback) { $runArgs += '--cart-feedback' }
if ($CoachFeedback) { $runArgs += '--coach-feedback' }
if ($CoachFeedbackV2) { $runArgs += '--coach-feedback-v2' }
$tty = if ($Action -eq 'shell') { @('-it') } else { @() }

# One run at a time on each cluster. Ctrl+C in this window stops the docker client, not the container: the run goes on
# in the background, and a second run on the same cluster mixes two scenarios' faults (2026-11-17). Runner containers
# carry the cluster's name as a label; one without the label was started before the label existed and is counted for
# every cluster.
# The alert-triggered triage containers (scripts/Start-AlertTriage.ps1, label k8s-sop.role=alert-triage) count as a run
# too: an injected fault would start an investigation. Only alertbatch runs next to them, and only next to a receiver in
# record-only mode (alert_batch.py checks the receiver's mode itself).
if ($Action -ne 'shell') {
    $active = @(& docker ps --filter "ancestor=$Image" --format '{{.ID}}|{{.Names}}|{{.Label "k8s-sop.cluster"}}|{{.Label "k8s-sop.role"}}' |
        Where-Object { $_ } | ForEach-Object {
            $id, $name, $c, $r = $_ -split '\|'
            if (($c -eq $Cluster -or -not $c) -and -not ($Action -eq 'alertbatch' -and $r -eq 'alert-triage')) { $id }
        })
    if ($active.Count -gt 0) {
        throw "another run is still active on cluster '$Cluster' (container $($active -join ', ')). Stop it first with: docker stop $($active -join ' ')"
    }
    if ($Action -eq 'alertbatch') {
        Need ((& docker inspect -f '{{.State.Running}}' "alert-triage-$Cluster" 2>$null) -eq 'true') "alert-triage-$Cluster is not running: start it with .\scripts\Start-AlertTriage.ps1 -Cluster $Cluster -RecordOnly -Tag $Tag"
        Need ((& docker ps -q --filter "name=^alert-triage-holmes-$Cluster$") -eq $null) "alert-triage-holmes-$Cluster is running: the alert batch needs the receiver in record-only mode (Start-AlertTriage.ps1 -RecordOnly)"
    }
}
$mounts = @('-v', "${Repo}:/work")
if ($HasLab) { $mounts += @('-v', "${Lab}:/lab:ro") }
Step "running on cluster '$Cluster': $($runArgs -join ' ')"
& docker run --rm @tty --network kind @mounts -e "ADMIN_CONTEXT=kind-$Cluster" --label "k8s-sop.cluster=$Cluster" `
    $Image @runArgs
exit $LASTEXITCODE
