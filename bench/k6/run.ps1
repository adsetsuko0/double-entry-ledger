# Runs one k6 scenario in Docker against the server on this machine, then prints the
# server-side numbers from Prometheus. From the repository root:
#   powershell -NoProfile -ExecutionPolicy Bypass -File bench/k6/run.ps1 -Scenario uniform -Rate 100
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("uniform", "hot", "spike", "limited")]
    [string]$Scenario,
    [int]$Rate = 100,
    [int]$DurationSeconds = 60,
    [int]$LowRate = 30,
    [int]$HighRate = 250,
    [string]$BaseUrl = "http://host.docker.internal:8001",
    [string]$Image = "grafana/k6:0.54.0"
)

$here = $PSScriptRoot
$repo = (Resolve-Path (Join-Path $here "..\..")).Path
if (-not (Test-Path (Join-Path $here "data.json"))) {
    throw "bench/k6/data.json is missing: run 'uv run python bench/k6_prepare.py' first"
}
New-Item -ItemType Directory -Force (Join-Path $here "out") | Out-Null

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
if ($Scenario -eq "spike") {
    $name = "spike-$stamp"
    $window = 90
} else {
    $name = "$Scenario-$Rate-$stamp"
    $window = $DurationSeconds
}

docker run --rm --add-host=host.docker.internal:host-gateway `
    -v "${here}:/work" -w /work `
    -e "SCENARIO=$Scenario" -e "RATE=$Rate" -e "DURATION=${DurationSeconds}s" `
    -e "LOW_RATE=$LowRate" -e "HIGH_RATE=$HighRate" `
    -e "RUN_ID=$stamp" -e "BASE_URL=$BaseUrl" `
    $Image run "--summary-export=/work/out/$name.json" ledger.js
$k6Exit = $LASTEXITCODE

Push-Location $repo
try {
    uv run python bench/prom_report.py --window ($window + 15)
} finally {
    Pop-Location
}
exit $k6Exit
