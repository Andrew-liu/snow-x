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
    [switch]$SkipDecide,
    [int]$MaxAutoFixRounds = 2,
    [string]$VlxDecideDir = $(if ($env:VLX_DECIDE_DIR) { $env:VLX_DECIDE_DIR } else { "D:\AI\VLX-Decide-1.0-2B" }),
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

$refinedPsd = Join-Path $stOut "${name}_refined.psd"
$srcImgAligned = Join-Path $stOut "$name\src_img.png"
if (-not (Test-Path $srcImgAligned)) {
    $altSrc = Get-ChildItem -Path $stOut -Recurse -Filter "src_img.png" | Select-Object -First 1
    if ($altSrc) { $srcImgAligned = $altSrc.FullName }
}
$compareOriginal = if ($RawOriginalPath -and (Test-Path $RawOriginalPath)) { (Resolve-Path $RawOriginalPath).Path } else { $absImage }

$hasVlxDecide = (Test-Path (Join-Path $VlxDecideDir ".venv\Scripts\python.exe")) -and (Test-Path (Join-Path $VlxDecideDir "model"))
$useDecideLoop = (-not $SkipQa) -and (-not $SkipDecide) -and (-not $SkipRigging) -and $hasVlxDecide
$maxRounds = if ($useDecideLoop) { [Math]::Max(0, $MaxAutoFixRounds) } else { 0 }

$curNearArm = $NearArm
$curSplitSkirt = $SplitSkirt
$curRecoverHeadwear = $RecoverHeadwear
$curRecoverFootwear = $RecoverFootwear
$curEnhanceMouth = $EnhanceMouth
$curFixNeck = $FixNeck
$curGazeMode = $GazeMode
$curHeadStrength = $HeadStrength

for ($round = 0; $round -le $maxRounds; $round++) {
    if ($round -gt 0) {
        Write-Host "`n================ [AUTO-FIX ROUND $round/$maxRounds] Applying VLX-Decide remediation ================" -ForegroundColor Magenta
    }

    # [2/6] Universal PSD post-processing
    Write-Host "[2/6] Running universal PSD layer refinement (near-arm=$curNearArm, split-skirt=$curSplitSkirt, headwear=$curRecoverHeadwear, footwear=$curRecoverFootwear, neck=$curFixNeck, mouth=$curEnhanceMouth)..." -ForegroundColor Cyan
    $fixArgs = @(
        (Join-Path $skillScripts "fix_psd_layers.py"),
        "--src", $rawPsd.FullName,
        "--dst", $refinedPsd,
        "--runtime-root", $RuntimeRoot,
        "--near-arm", $curNearArm,
        "--split-skirt", $curSplitSkirt,
        "--recover-headwear", $curRecoverHeadwear,
        "--recover-footwear", $curRecoverFootwear,
        "--enhance-mouth", $curEnhanceMouth,
        "--fix-neck", $curFixNeck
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

    # [3/6] PSD2Live auto-rigging & WebGL player export
    Write-Host "[3/6] Running PSD2Live auto-rigging (head=$curHeadStrength, body=$BodyStrength, mesh=$MeshSpacing)..." -ForegroundColor Cyan
    & $p2l --input $refinedPsd --output $rigOut --head-strength $curHeadStrength --body-strength $BodyStrength --mesh-spacing $MeshSpacing
    if ($LASTEXITCODE -ne 0) { throw "PSD2Live rigging failed" }

    & $p2l export $refinedPsd --target web --output $webOut
    if ($LASTEXITCODE -ne 0) { throw "PSD2Live web export failed" }

    if ($ExportVTubeStudio) {
        $vtsOut = Join-Path $OutDir "vtube_studio"
        New-Item -ItemType Directory -Force -Path $vtsOut | Out-Null
        & $p2l export $refinedPsd --target vtube-studio --output $vtsOut
    }

    # [4/6] Patch WebGL preview, compare.html, and angry.exp3.json
    Write-Host "[4/6] Patching WebGL preview, compare.html, and angry.exp3.json..." -ForegroundColor Cyan
    & $venvPy (Join-Path $skillScripts "patch_web_preview.py") `
        --web-dir $webOut `
        --live2d-dir $rigOut `
        --original-img $compareOriginal `
        --title $Title `
        --gaze-mode $curGazeMode
    if ($LASTEXITCODE -ne 0) { throw "patch_web_preview.py failed" }

    # [5/6] Multi-dimensional QA + 9-zone 300% zoom comparison crops
    if (-not $SkipQa) {
        Write-Host "[5/6] Running multi-dimensional QA audit & 9-zone zoom crops..." -ForegroundColor Cyan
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

    # [6/6] VLX-Decide-1.0-2B 9-zone detail decision gate & auto-remediation
    if ($useDecideLoop) {
        Write-Host "[6/6] Running VLX-Decide-1.0-2B 9-zone detail judge (round $round)..." -ForegroundColor Cyan
        $flagsFile = Join-Path $qaOut "_current_flags.json"
        $flagsObj = @{
            NearArm         = $curNearArm
            SplitSkirt      = $curSplitSkirt
            RecoverHeadwear = $curRecoverHeadwear
            RecoverFootwear = $curRecoverFootwear
            EnhanceMouth    = $curEnhanceMouth
            FixNeck         = $curFixNeck
            GazeMode        = $curGazeMode
            HeadStrength    = $curHeadStrength
        }
        [System.IO.File]::WriteAllText($flagsFile, ($flagsObj | ConvertTo-Json -Depth 3), [System.Text.UTF8Encoding]::new($false))

        $decideJson = Join-Path $qaOut "qa_decide_report.json"
        & $venvPy (Join-Path $skillScripts "qa_decide.py") `
            --vlx-dir $VlxDecideDir `
            gate-live2d `
            --qa-dir $qaOut `
            --out $decideJson `
            --current-flags $flagsFile
        $decExit = $LASTEXITCODE
        if ($decExit -eq 0) {
            Write-Host "VLX-Decide Verdict: SHIP (all inspected zones passed!)" -ForegroundColor Green
            break
        }
        if ((Test-Path $decideJson) -and ($round -lt $maxRounds)) {
            $dec = Get-Content $decideJson -Raw -Encoding UTF8 | ConvertFrom-Json
            $rec = $dec.recommended_flags
            $changed = $false
            if ($rec) {
                if ($rec.PSObject.Properties["NearArm"] -and $rec.NearArm -ne $curNearArm) { $curNearArm = [string]$rec.NearArm; $changed = $true }
                if ($rec.PSObject.Properties["SplitSkirt"] -and $rec.SplitSkirt -ne $curSplitSkirt) { $curSplitSkirt = [string]$rec.SplitSkirt; $changed = $true }
                if ($rec.PSObject.Properties["RecoverHeadwear"] -and $rec.RecoverHeadwear -ne $curRecoverHeadwear) { $curRecoverHeadwear = [string]$rec.RecoverHeadwear; $changed = $true }
                if ($rec.PSObject.Properties["RecoverFootwear"] -and $rec.RecoverFootwear -ne $curRecoverFootwear) { $curRecoverFootwear = [string]$rec.RecoverFootwear; $changed = $true }
                if ($rec.PSObject.Properties["EnhanceMouth"] -and $rec.EnhanceMouth -ne $curEnhanceMouth) { $curEnhanceMouth = [string]$rec.EnhanceMouth; $changed = $true }
                if ($rec.PSObject.Properties["FixNeck"] -and $rec.FixNeck -ne $curFixNeck) { $curFixNeck = [string]$rec.FixNeck; $changed = $true }
                if ($rec.PSObject.Properties["GazeMode"] -and $rec.GazeMode -ne $curGazeMode) { $curGazeMode = [string]$rec.GazeMode; $changed = $true }
                if ($rec.PSObject.Properties["HeadStrength"] -and [double]$rec.HeadStrength -ne $curHeadStrength) { $curHeadStrength = [double]$rec.HeadStrength; $changed = $true }
            }
            if ($changed) {
                Write-Host "VLX-Decide triggered auto-fix -> retrying with updated parameters..." -ForegroundColor Yellow
                continue
            }
        }
        break
    }
}

Write-Host "`nDone!" -ForegroundColor Green
Write-Host "  Refined PSD : $refinedPsd"
Write-Host "  Live2D Pack : $rigOut"
Write-Host "  Web Compare : $webOut\compare.html"
if (-not $SkipQa) {
    Write-Host "  QA Report   : $qaOut\qa_report.md"
    Write-Host "  Zoom Sheet  : $qaOut\qa_zoom_compare.png"
}
if ($useDecideLoop) {
    Write-Host "  Decide QA   : $qaOut\qa_decide_report.md"
}

if ($OpenGui) {
    Start-Process -FilePath $p2lGui -ArgumentList "`"$refinedPsd`""
}
