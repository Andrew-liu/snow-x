//! Neon-LayerCraft Native Rust Engine CLI (`neon-layercraft-rs`).

mod bezier;
mod coords;
mod factorize;
mod head;
mod img;
mod limbs;
mod matting;
mod psd_writer;

use bezier::composite_layers_tight;
use clap::Parser;
use coords::load_unified_workspace;
use head::{decompose_back_hair_layers, decompose_head};
use limbs::decompose_body_and_limbs;
use psd_writer::{
    audit_reconstruction, export_full_psd, export_live2d_ready_psd, normalize_and_sort_layers,
    write_manifest,
};
use std::fs;
use std::path::Path;
use std::time::Instant;

#[derive(Parser, Debug)]
#[command(
    name = "neon-layercraft-rs",
    about = "Native high-performance Rust engine for Neon-LayerCraft: anime sprite -> articulated multi-layer PSD"
)]
struct Cli {
    /// Path to clean input character sprite PNG/JPG
    #[arg(long)]
    src: String,

    /// Path to See-through coarse refined PSD
    #[arg(long = "coarse-psd")]
    coarse_psd: String,

    /// Output directory for PSD(s) and manifest.json
    #[arg(long = "out-dir")]
    out_dir: String,

    /// Unified canvas upscale factor relative to --src (default: 2)
    #[arg(long, default_value_t = 2)]
    scale: usize,

    /// Sub-layer mode: 'full' (base/shade/highlight/ink) or 'compact' (single RGBA per part)
    #[arg(long, default_value = "full")]
    sublayers: String,

    /// Also export a flat PSD2Live/Live2D-ready compact PSD (*_live2d_ready.psd)
    #[arg(long = "export-live2d-psd", default_value_t = false)]
    export_live2d_psd: bool,

    /// Optional character stem override for output filenames
    #[arg(long)]
    name: Option<String>,
}

fn main() {
    let args = Cli::parse();
    if args.sublayers != "full" && args.sublayers != "compact" {
        eprintln!("Error: --sublayers must be 'full' or 'compact', got '{}'", args.sublayers);
        std::process::exit(2);
    }
    let full_sublayers = args.sublayers == "full";

    let t0 = Instant::now();
    if let Err(e) = fs::create_dir_all(&args.out_dir) {
        eprintln!("Failed to create out-dir '{}': {}", args.out_dir, e);
        std::process::exit(1);
    }

    let stem = args
        .name
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| {
            Path::new(&args.src)
                .file_stem()
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_else(|| "character".to_string())
        });

    println!(
        "\n[Neon-LayerCraft-Rust] Character: {} | scale={}x | sublayers={}",
        stem, args.scale, args.sublayers
    );
    println!("  src        : {}", args.src);
    println!("  coarse_psd : {}", args.coarse_psd);
    println!("  out_dir    : {}", args.out_dir);

    // 1. Unified workspace
    let t_ws = Instant::now();
    let ws = match load_unified_workspace(&args.src, &args.coarse_psd, args.scale) {
        Ok(w) => w,
        Err(e) => {
            eprintln!("Workspace load error: {}", e);
            std::process::exit(1);
        }
    };
    println!(
        "  [1/5] Unified workspace ready: {}x{} ({} coarse layers, shift=({:.2},{:.2})) in {:.2}s",
        ws.uw,
        ws.uh,
        ws.coarse_layers.len(),
        ws.alignment_shift.0,
        ws.alignment_shift.1,
        t_ws.elapsed().as_secs_f64()
    );

    // 2 & 3. Strict anatomical Z-order: BackHair (z=10) -> Body/Limbs (z=20..66) -> FrontHead (z=78..130)
    //        so EVERY cross-module semi-transparent boundary unmixes cleanly over exact emitted layers!
    let t_dec = Instant::now();
    let back_hair_layers = decompose_back_hair_layers(&ws, full_sublayers);
    let body_layers = decompose_body_and_limbs(&ws, full_sublayers, Some(&back_hair_layers));
    let head_layers = decompose_head(&ws, full_sublayers, Some(&body_layers), Some(&back_hair_layers));
    println!(
        "  [2/5] Z-ordered Head ({}L) + Body/Limbs ({}L) decomposition in {:.2}s",
        head_layers.len(),
        body_layers.len(),
        t_dec.elapsed().as_secs_f64()
    );

    // 4. Normalize, sort, composite & audit
    let t_comp = Instant::now();
    let mut combined = Vec::with_capacity(head_layers.len() + body_layers.len());
    combined.extend(head_layers);
    combined.extend(body_layers);
    let all_layers = normalize_and_sort_layers(combined, ws.uw, ws.uh);
    if all_layers.is_empty() {
        eprintln!("Error: Decomposers produced zero non-empty layers.");
        std::process::exit(1);
    }

    let ram_mb: f64 = all_layers.iter().map(|l| l.rgba.data.len()).sum::<usize>() as f64 / (1024.0 * 1024.0);
    let recon_rgba = composite_layers_tight(&all_layers, ws.uw, ws.uh);
    let metrics = audit_reconstruction(&ws, &all_layers, &recon_rgba);
    println!(
        "  [3/5] Composited & audited {} sorted layers (RAM={:.1} MB) in {:.2}s",
        all_layers.len(),
        ram_mb,
        t_comp.elapsed().as_secs_f64()
    );

    println!("\n=== HONEST RECONSTRUCTION AUDIT (RUST) ===");
    println!("  Full-Body FG PSNR : {:.2} dB   (target >= 43.0 dB)", metrics.psnr_fg);
    println!("  Full-Body FG SSIM : {:.5}   (target >= 0.995)", metrics.ssim_fg);
    println!("  Full-Body FG MAE  : {:.3} / 255 (target <= 0.18)", metrics.mae_fg);
    println!("  FG <= 5 / <= 10   : {:.2}% / {:.2}%", metrics.pct_le_5, metrics.pct_le_10);
    println!("  FG Alpha Coverage : {:.3}%", metrics.coverage_pct);
    println!(
        "  Max Single Layer  : {:.2}% FG ({})",
        metrics.max_single_layer_fg_ratio * 100.0,
        metrics.max_single_layer_name
    );
    for rname in ["Head", "Torso_Skirt", "Arms_Hands", "Legs_Feet", "Full_Body"] {
        if let Some(rs) = metrics.per_region.get(rname) {
            if rs.pixels > 0 {
                println!(
                    "    - {:12}: PSNR={:6.2} dB | MAE={:5.3} | <=5={:5.2}% | px={}",
                    rname, rs.psnr, rs.mae, rs.pct_le_5, rs.pixels
                );
            }
        }
    }

    // 5. Export PSD(s) + manifest.json
    let t_exp = Instant::now();
    let suffix = if full_sublayers { "full" } else { "compact" };
    let full_psd_path = Path::new(&args.out_dir)
        .join(format!("{}_{}.psd", stem, suffix))
        .to_string_lossy()
        .to_string();
    let (full_cnt, _folders) = match export_full_psd(&all_layers, &recon_rgba, ws.uw, ws.uh, &full_psd_path) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("Full PSD export error: {}", e);
            std::process::exit(1);
        }
    };
    println!("\n  [4/5] Exported {} layers -> {}", full_cnt, full_psd_path);

    let mut live2d_compact_opt = None;
    let mut live2d_path_opt = None;
    if args.export_live2d_psd {
        let l2d_path = Path::new(&args.out_dir)
            .join(format!("{}_live2d_ready.psd", stem))
            .to_string_lossy()
            .to_string();
        match export_live2d_ready_psd(&all_layers, ws.uw, ws.uh, &l2d_path) {
            Ok(compact) => {
                println!("        Exported {} Live2D layers -> {}", compact.len(), l2d_path);
                live2d_compact_opt = Some(compact);
                live2d_path_opt = Some(l2d_path);
            }
            Err(e) => {
                eprintln!("Live2D PSD export error: {}", e);
                std::process::exit(1);
            }
        }
    }

    let manifest_path = Path::new(&args.out_dir)
        .join("manifest.json")
        .to_string_lossy()
        .to_string();
    if let Err(e) = write_manifest(
        &manifest_path,
        &stem,
        &args.src,
        &args.coarse_psd,
        args.scale,
        &args.sublayers,
        ws.uw,
        ws.uh,
        &all_layers,
        &metrics,
        &full_psd_path,
        live2d_path_opt.as_deref(),
        live2d_compact_opt.as_deref(),
    ) {
        eprintln!("Manifest write error: {}", e);
        std::process::exit(1);
    }
    println!(
        "  [5/5] Wrote manifest -> {} ({:.2}s)",
        manifest_path,
        t_exp.elapsed().as_secs_f64()
    );
    println!(
        "\n[Neon-LayerCraft-Rust] Finished {} in {:.2}s total.\n",
        stem,
        t0.elapsed().as_secs_f64()
    );
}
