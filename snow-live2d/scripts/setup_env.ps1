<#
.SYNOPSIS
    Environment checker and opt-in installer for snow-live2d (See-through NF4 + PSD2Live portable).
.DESCRIPTION
    Run with -CheckOnly first to inspect what is already installed and report component purposes
    to the user BEFORE installing anything.
#>
param(
    [string]$RuntimeRoot = $(if ($env:SNOW_LIVE2D_HOME) { $env:SNOW_LIVE2D_HOME } else { Join-Path $env:USERPROFILE ".gemini\antigravity\scratch\live2d-pipeline" }),
    [string]$Psd2LiveVersion = "v4.1.1",
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"

$st = Join-Path $RuntimeRoot "see-through"
$venvPy = Join-Path $st ".venv\Scripts\python.exe"
$p2lDir = Join-Path $RuntimeRoot "psd2live"
$p2lExe = Join-Path $p2lDir "bin\p2l.exe"

function Get-EnvStatus {
    $hasGpu = $false
    $gpuName = "N/A"
    $vramMb = 0
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $line = nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1
        if ($line) {
            $parts = $line -split ","
            $hasGpu = $true
            $gpuName = $parts[0].Trim()
            $vramMb = [int]($parts[1].Trim())
        }
    }

    $hasSt = (Test-Path $venvPy)
    $hasP2l = (Test-Path $p2lExe)
    $hasFfmpeg = [bool](Get-Command ffmpeg -ErrorAction SilentlyContinue)
    $hasPlaywright = $false
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $pwOut = python -c "import importlib.util; print('1' if importlib.util.find_spec('playwright') else '0')" 2>$null
        $hasPlaywright = ($pwOut -eq "1")
    }

    $hfCache = Join-Path $env:USERPROFILE ".cache\huggingface\hub"
    $hasLayerDiff = Test-Path (Join-Path $hfCache "models--24yearsold--seethroughv0.0.2_layerdiff3d_nf4")
    $hasMarigold = Test-Path (Join-Path $hfCache "models--24yearsold--seethroughv0.0.1_marigold_nf4")

    $vlxDir = if ($env:VLX_DECIDE_DIR) { $env:VLX_DECIDE_DIR } else { "D:\AI\VLX-Decide-1.0-2B" }
    $hasVlxDecide = (Test-Path (Join-Path $vlxDir ".venv\Scripts\python.exe")) -and (Test-Path (Join-Path $vlxDir "model"))

    return [pscustomobject]@{
        RuntimeRoot   = $RuntimeRoot
        HasNvidiaGpu  = $hasGpu
        GpuName       = $gpuName
        VramMB        = $vramMb
        SeeThrough    = $hasSt
        Nf4Weights    = ($hasLayerDiff -and $hasMarigold)
        Psd2Live      = $hasP2l
        Playwright    = $hasPlaywright
        FFmpeg        = $hasFfmpeg
        VlxDecide     = $hasVlxDecide
        VlxDecideDir  = $vlxDir
    }
}

$status = Get-EnvStatus
if ($CheckOnly) {
    $status | ConvertTo-Json -Depth 3
    exit 0
}

# Prefer hf-mirror.com directly; keep system proxy for GitHub / cache-miss *.hf.co redirects
$env:HF_ENDPOINT = "https://hf-mirror.com"
$env:HF_HUB_DISABLE_XET = "1"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
$env:NO_PROXY = "hf-mirror.com,*.hf-mirror.com,localhost,127.0.0.1"
$reg = Get-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings" -ErrorAction SilentlyContinue
if ($reg.ProxyEnable -eq 1 -and $reg.ProxyServer) {
    $p = $reg.ProxyServer
    if ($p -notmatch "^http") { $p = "http://$p" }
    $env:HTTP_PROXY = $p
    $env:HTTPS_PROXY = $p
}

New-Item -ItemType Directory -Force -Path $RuntimeRoot | Out-Null

# 1. Clone See-through
if (-not (Test-Path (Join-Path $st ".git"))) {
    Write-Host "[1/4] Cloning shitagaki-lab/see-through..." -ForegroundColor Cyan
    git clone --depth 1 https://github.com/shitagaki-lab/see-through.git $st
    if ($LASTEXITCODE -ne 0) { throw "git clone see-through failed" }
} else {
    Write-Host "[1/4] see-through already present at $st" -ForegroundColor Green
}

if (-not (Test-Path (Join-Path $st "assets"))) {
    cmd /c mklink /J (Join-Path $st "assets") (Join-Path $st "common\assets") | Out-Null
}

# 2. Apply 8GB VRAM NF4 ordering patch to inference_psd_quantized.py
Write-Host "[2/4] Verifying 8GB VRAM cache_tag_embeds patch..." -ForegroundColor Cyan
$qScript = Join-Path $st "inference\scripts\inference_psd_quantized.py"
$content = Get-Content -Path $qScript -Raw -Encoding UTF8
$oldBlock = @"
        if args.cpu_offload:
            # VAE + TransparentVAE to bf16; quantized components handled by bnb
            pipeline.vae.to(dtype=torch.bfloat16)
            pipeline.trans_vae.to(dtype=torch.bfloat16)
            pipeline.enable_model_cpu_offload()
        else:
            pipeline.vae.to(dtype=torch.bfloat16, device='cuda')
            pipeline.trans_vae.to(dtype=torch.bfloat16, device='cuda')
            # Don't manually .to(cuda) quantized components -- bnb handles device placement
            if getattr(args, 'group_offload', False):
                pipeline.enable_group_offload('cuda', num_blocks_per_group=1)
        # Cache tag embeddings and unload text encoders to save VRAM
        pipeline.cache_tag_embeds()
"@
$newBlock = @"
        # Cache tag embeddings and unload quantized text encoders BEFORE moving VAEs or attaching offload hooks
        pipeline.cache_tag_embeds()
        torch.cuda.empty_cache()

        if args.cpu_offload:
            # VAE + TransparentVAE to bf16; quantized components handled by bnb
            pipeline.vae.to(dtype=torch.bfloat16)
            pipeline.trans_vae.to(dtype=torch.bfloat16)
            pipeline.enable_model_cpu_offload()
        else:
            pipeline.vae.to(dtype=torch.bfloat16, device='cuda')
            pipeline.trans_vae.to(dtype=torch.bfloat16, device='cuda')
            # Don't manually .to(cuda) quantized components -- bnb handles device placement
            if getattr(args, 'group_offload', False):
                pipeline.enable_group_offload('cuda', num_blocks_per_group=1)
"@
if ($content.Contains($oldBlock)) {
    $content = $content.Replace($oldBlock, $newBlock)
    [System.IO.File]::WriteAllText($qScript, $content, [System.Text.UTF8Encoding]::new($false))
    Write-Host "  Patched LayerDiff3D cache_tag_embeds ordering." -ForegroundColor Green
} else {
    Write-Host "  LayerDiff3D ordering already patched or upstream updated." -ForegroundColor DarkGray
}

# 3. Create venv and install PyTorch CUDA 12.8 + requirements + bitsandbytes
if (-not (Test-Path $venvPy)) {
    Write-Host "[3/4] Creating Python 3.12 venv and installing CUDA dependencies via uv..." -ForegroundColor Cyan
    Push-Location $st
    try {
        uv venv .venv --python 3.12
        uv pip install --python $venvPy torch==2.8.0+cu128 torchvision==0.23.0+cu128 torchaudio==2.8.0+cu128 --index-url https://download.pytorch.org/whl/cu128
        uv pip install --python $venvPy -r requirements.txt -r requirements-inference-bnb.txt
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[3/4] Python venv already exists at $venvPy" -ForegroundColor Green
}

& $venvPy -c "import torch, bitsandbytes, diffusers, psd_tools; print('Verified:', torch.__version__, 'CUDA:', torch.cuda.is_available(), 'GPU:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU', 'bnb:', bitsandbytes.__version__)"

# 4. Download PSD2Live Windows portable
if (-not (Test-Path $p2lExe)) {
    Write-Host "[4/4] Downloading PSD2Live $Psd2LiveVersion Windows x64 portable..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $p2lDir | Out-Null
    $zipName = "PSD2Live-$($Psd2LiveVersion.TrimStart('v'))-windows-x64-portable.zip"
    gh release download $Psd2LiveVersion --repo tsunehimatoi/psd2live --pattern $zipName --dir $p2lDir --clobber
    if ($LASTEXITCODE -ne 0) { throw "gh release download PSD2Live failed" }
    Expand-Archive -Path (Join-Path $p2lDir $zipName) -DestinationPath $p2lDir -Force
} else {
    Write-Host "[4/4] PSD2Live portable already present at $p2lExe" -ForegroundColor Green
}

Write-Host "`nSetup complete! Runtime root: $RuntimeRoot" -ForegroundColor Green
