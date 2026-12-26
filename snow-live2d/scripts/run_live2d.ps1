<#
.SYNOPSIS
    Universal snow-live2d runner: Single Anime Image -> See-through NF4 -> Auto-Refined PSD -> PSD2Live -> WebGL Compare -> Multi-Dimensional QA.
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$ImagePath,
    [string]$RawOriginalPath = "",
    [string]$OutDir = "",
    [string]$RuntimeRoot = $(if ($env:SNOW_LIVE2D_HOME) { $env:SNOW_LIVE2D_HOME } else { Join-Path $env:USERPROFILE ".gemini\antigravity\scratch\live2d-pipeline" }),
    [string]$Title = "",
    [int]$Resolution = 1024,
    [int]$ResolutionDepth = 720,
    [int]$Steps = 30,
    [int]$Seed = 42,
    [double]$HeadStrength = 0.55,
    [double]$BodyStrength = 0.70,
    [int]$MeshSpacing = 32,
    [ValidateSet("auto", "l", "r", "none")]
    [string]$NearArm = "auto",
    [ValidateSet("auto", "on", "off")]
    [string]$SplitSkirt = "auto",
    [ValidateSet("auto", "on", "off")]
    [string]$RecoverHeadwear = "auto",
    [ValidateSet("auto", "on", "off")]
    [string]$RecoverFootwear = "auto",
    [ValidateSet("auto", "on", "off")]
    [string]$EnhanceMouth = "auto",
    [ValidateSet("auto", "on", "off")]
    [string]$FixNeck = "auto",
    [ValidateSet("gentle", "standard")]
    [string]$GazeMode = "gentle",
    [switch]$SkipDecomposition,
    [switch]$SkipRigging,
    [switch]$SkipQa,
    [switch]$SkipDynamicQa,
    [switch]$ExportVTubeStudio,
    [switch]$OpenGui
)

$ErrorActionPreference = "Stop"

# Prefer hf-mirror.com directly; keep system proxy for 302 cache-miss redirects to *.hf.co
$env:HF_ENDPOINT = "https://hf-mirror.com"
$env:HF_HUB_DISABLE_XET = "1"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
$env:PYTHONUNBUFFERED = "1"
$env:NO_PROXY = "hf-mirror.com,*.hf-mirror.com,localhost,127.0.0.1"
$reg = Get-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings" -ErrorAction SilentlyContinue
if ($reg.ProxyEnable -eq 1 -and $reg.ProxyServer) {
    $p = $reg.ProxyServer
    if ($p -notmatch "^http") { $p = "http://$p" }
    $env:HTTP_PROXY = $p
    $env:HTTPS_PROXY = $p
}

$skillScripts = Split-Path -Parent $MyInvocation.MyCommand.Path
$st = Join-Path $RuntimeRoot "see-through"
$venvPy = Join-Path $st ".venv\Scripts\python.exe"
$p2l = Join-Path $RuntimeRoot "psd2live\bin\p2l.exe"
$p2lGui = Join-Path $RuntimeRoot "psd2live\PSD2Live.exe"

if (-not (Test-Path $venvPy)) { throw "See-through venv missing at $venvPy. Consult user and run setup_env.ps1 first." }
if (-not (Test-Path $p2l)) { throw "PSD2Live missing at $p2l. Consult user and run setup_env.ps1 first." }

$absImage = (Resolve-Path $ImagePath).Path
$name = [System.IO.Path]::GetFileNameWithoutExtension($absImage)
if (-not $Title) { $Title = $name }
if (-not $OutDir) { $OutDir = Join-Path $RuntimeRoot "output\$name" }

$stOut = Join-Path $OutDir "see_through"
$rigOut = Join-Path $OutDir "live2d"
$webOut = Join-Path $OutDir "web_preview"
$qaOut = Join-Path $OutDir "qa"
New-Item -ItemType Directory -Force -Path $stOut, $rigOut, $webOut, $qaOut | Out-Null

# [1/5] See-through NF4 layer decomposition
if (-not $SkipDecomposition) {
    Write-Host "[1/5] Running See-through NF4 layer decomposition (res=$Resolution, depth=$ResolutionDepth, steps=$Steps)..." -ForegroundColor Cyan
    Push-Location $st
    try {
        & $venvPy "inference/scripts/inference_psd_quantized.py" `
            --srcp $absImage `
            --save_dir $stOut `
            --resolution $Resolution `
            --resolution_depth $ResolutionDepth `
            --num_inference_steps $Steps `
            --seed $Seed `
            --no_group_offload `
            --save_to_psd `
            --tblr_split
        if ($LASTEXITCODE -ne 0) { throw "See-through failed with exit code $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
}

# Strictly select color character PSD (never *_depth.psd or *_refined.psd!)
$expectedPsd = Join-Path $stOut "$name.psd"
if (Test-Path $expectedPsd) {
    $rawPsd = Get-Item $expectedPsd
} else {
    $rawPsd = Get-ChildItem -Path $stOut -Recurse -Filter "*.psd" |
        Where-Object { $_.Name -notlike "*_depth.psd" -and $_.Name -notlike "*_refined.psd" } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
}
if (-not $rawPsd) { throw "No color character PSD found under $stOut (excluding *_depth.psd)." }
Write-Host "Selected color PSD: $($rawPsd.FullName)" -ForegroundColor Green

# [2/5] Universal PSD post-processing (auto arm priority, auto front/back skirt split, auto headwear recovery)
Write-Host "[2/5] Running universal PSD layer refinement (near-arm=$NearArm, split-skirt=$SplitSkirt, headwear=$RecoverHeadwear)..." -ForegroundColor Cyan
$refinedPsd = Join-Path $stOut "${name}_refined.psd"
$srcImgAligned = Join-Path $stOut "$name\src_img.png"
if (-not (Test-Path $srcImgAligned)) {
    $altSrc = Get-ChildItem -Path $stOut -Recurse -Filter "src_img.png" | Select-Object -First 1
    if ($altSrc) { $srcImgAligned = $altSrc.FullName }
}

$fixArgs = @(
    (Join-Path $skillScripts "fix_psd_layers.py"),
    "--src", $rawPsd.FullName,
    "--dst", $refinedPsd,
    "--runtime-root", $RuntimeRoot,
    "--near-arm", $NearArm,
    "--split-skirt", $SplitSkirt,
    "--recover-headwear", $RecoverHeadwear,
    "--recover-footwear", $RecoverFootwear,
    "--enhance-mouth", $EnhanceMouth,
    "--fix-neck", $FixNeck
)
if (Test-Path $srcImgAligned) { $fixArgs += @("--src-img", $srcImgAligned) }

& $venvPy @fixArgs
if ($LASTEXITCODE -ne 0) { throw "fix_psd_layers.py failed" }

if ($SkipRigging) {
    if (-not $SkipQa) {
        Write-Host "[QA] Running static PSD multi-dimensional audit..." -ForegroundColor Cyan
        $qaArgs = @(
            (Join-Path $skillScripts "qa_audit.py"),
            "--psd", $refinedPsd,
            "--out-dir", $qaOut
        )
        if (Test-Path $srcImgAligned) { $qaArgs += @("--src-img", $srcImgAligned) }
        & $venvPy @qaArgs
    }
    Write-Host "SkipRigging set. Refined PSD ready at: $refinedPsd" -ForegroundColor Yellow
    exit 0
}

# [3/5] PSD2Live auto-rigging & WebGL player export
Write-Host "[3/5] Running PSD2Live auto-rigging (head=$HeadStrength, body=$BodyStrength, mesh=$MeshSpacing)..." -ForegroundColor Cyan
& $p2l --input $refinedPsd --output $rigOut --head-strength $HeadStrength --body-strength $BodyStrength --mesh-spacing $MeshSpacing
if ($LASTEXITCODE -ne 0) { throw "PSD2Live rigging failed" }

& $p2l export $refinedPsd --target web --output $webOut
if ($LASTEXITCODE -ne 0) { throw "PSD2Live web export failed" }

if ($ExportVTubeStudio) {
    $vtsOut = Join-Path $OutDir "vtube_studio"
    New-Item -ItemType Directory -Force -Path $vtsOut | Out-Null
    & $p2l export $refinedPsd --target vtube-studio --output $vtsOut
}

# [4/5] Patch WebGL preview, compare.html, and angry.exp3.json
Write-Host "[4/5] Patching WebGL preview, compare.html, and angry.exp3.json..." -ForegroundColor Cyan
$compareOriginal = if ($RawOriginalPath -and (Test-Path $RawOriginalPath)) { (Resolve-Path $RawOriginalPath).Path } else { $absImage }
& $venvPy (Join-Path $skillScripts "patch_web_preview.py") `
    --web-dir $webOut `
    --live2d-dir $rigOut `
    --original-img $compareOriginal `
    --title $Title `
    --gaze-mode $GazeMode
if ($LASTEXITCODE -ne 0) { throw "patch_web_preview.py failed" }

# [5/5] Multi-dimensional quality audit
if (-not $SkipQa) {
    Write-Host "[5/5] Running multi-dimensional QA audit..." -ForegroundColor Cyan
    $qaArgs = @(
        (Join-Path $skillScripts "qa_audit.py"),
        "--psd", $refinedPsd,
        "--live2d-dir", $rigOut,
        "--web-dir", $webOut,
        "--out-dir", $qaOut
    )
    if (Test-Path $srcImgAligned) { $qaArgs += @("--src-img", $srcImgAligned) }
    if (-not $SkipDynamicQa) { $qaArgs += "--dynamic" }
    & $venvPy @qaArgs
    if ($LASTEXITCODE -ne 0) { Write-Warning "qa_audit.py exited with code $LASTEXITCODE" }
}

Write-Host "`nDone!" -ForegroundColor Green
Write-Host "  Refined PSD : $refinedPsd"
Write-Host "  Live2D Pack : $rigOut"
Write-Host "  Web Compare : $webOut\compare.html"
if (-not $SkipQa) {
    Write-Host "  QA Report   : $qaOut\qa_report.md"
}

if ($OpenGui) {
    Start-Process -FilePath $p2lGui -ArgumentList "`"$refinedPsd`""
}
