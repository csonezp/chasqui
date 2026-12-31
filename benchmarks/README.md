# Chasqui Algorithm Benchmark Suite

This directory provides reproducible evaluation scripts comparing Chasqui's physiological core (`src/chasqui/ai/physiology.py`) and local scoring algorithm (`src/chasqui/ai/local_algo.py`) against peer-reviewed running & trail datasets.

> **Repo Hygiene**: Raw public datasets (`benchmarks/data/`, ~11 MB) stay gitignored and are **automatically downloaded on first run** (reused offline once cached locally). Final generated reports in `benchmarks/reports/` are committed alongside the repository.

## Public Datasets (Auto-Downloaded on Demand)

1. **Vickers & Vertosick (2016, *BMC Sports Science, Medicine & Rehabilitation*, CC BY 4.0)** — `benchmarks/data/vickers_vertosick_2016.xlsx` (362 KB)
   - 2,303 recreational runners with paired 5K / 10K / Half / Marathon finish times, typical weekly mileage, official held-out validation split (`group == 3`, N=721), and the paper's published `model1_time` baseline.
2. **CMU TRAP — ITRA & UTMB 2018 (Fogliato et al., `ricfog/TRAP-data`)** — `benchmarks/data/trap/` (7.2 MB)
   - 32,029 valid trail race finishes across 2,190 athletes spanning 20K to 170K (UTMB), used to validate empirical ITRA km-effort (`km + D+/100`) pace decay and cross-distance trail predictions.
3. **UCSD FitRec / EndoMondo Running Sequences (Ni et al., *WWW* 2019)** — `benchmarks/data/fitrec_running_sample.jsonl.gz` (3.3 MB)
   - 416 multi-channel GPS + altitude + speed + heart-rate workouts across 23 road/trail/dual runners sampled uniformly via HTTP Range requests, used to stress-test Chasqui's full pipeline (`calibrate -> features -> local_algo -> guard`) and longitudinal 90-day Critical Speed (`CS / D'`) fitting.

## Quick Start

Both benchmark scripts automatically check `benchmarks/data/`: if cached files already exist locally they run 100% offline; otherwise missing files are downloaded automatically (pass `--no-download` to enforce strict offline mode).

```bash
# Run full multi-version comparison (v1.9 legacy + v2.0..v2.4+); auto-downloads datasets if missing
.venv/bin/python benchmarks/compare_versions.py

# Run single-version audit against current default engine (v2.4+); auto-downloads datasets if missing
.venv/bin/python benchmarks/run_benchmark.py

# External out-of-distribution cross-validation (v1.9 / v2.0..v2.3 / v2.4+); auto-downloads OOD datasets if missing
.venv/bin/python benchmarks/cross_validate_ood.py

# Refit single-race scores and evaluate on held-out courses (fixed public workbook)
.venv/bin/python benchmarks/refit_itra.py --download

# Trail ITRA Performance Index (0-1000) Dev/Holdout benchmark; auto-downloads ITRA datasets if missing
.venv/bin/python benchmarks/benchmark_itra.py

# (Optional) Pre-download or force-refresh datasets standalone
.venv/bin/python benchmarks/download_datasets.py --force
.venv/bin/python benchmarks/download_ood_datasets.py --force
.venv/bin/python benchmarks/download_itra_datasets.py --force
```

## External OOD Cross-Validation Datasets (`cross_validate_ood.py`)

None of these were used for `v2.0` calibration or `v2.4+` weight design; athletes/activities have 0% overlap with the base datasets. Files are auto-downloaded into `benchmarks/data/ood/` (gitignored).

1. **Garmin Marathon Training Blocks (Gintoro et al., 2025, Zenodo 19394056)** — 100 training-period summaries -> actual marathon time.
2. **CMU TRAP ITRA 2015–2017** — 5,325 trail athletes strictly unseen in the 2018 base set (60k finishes).
3. **TidyTuesday Global Ultra Trail Running 2012–2021** — 1,207 races / 112k finishes / 2,106 same-runner 100-mile difficulty pairs.
4. **Disjoint UCSD FitRec Cohort** — 23 wearable runners excluded from the base sample (416 full workouts).

## Evaluated Engine Versions (`compare_versions.py`)

| Version | Layer-1 Road Model | Layer-1 Trail Model | Notes |
|---|---|---|---|
| `v1.9` | Frozen pre-calibration Daniels + linear readiness decay | Frozen pre-calibration Riegel-from-42K ITRA | Pre-refactor reference |
| `v2.0` | Calibrated Daniels + sublinear durability + calibrated bands | TRAP-aligned ITRA (`1.00 / 1.065 / 1.125 / 1.370`) | Clean calibrated baseline |
| `v2.1` | Emig & Peltonen (*Nature Comms* 2020) logarithmic decay | Emig-ITRA logarithmic decay + overnight ultra factor | Physics-driven duration fatigue |
| `v2.2` | Runalyze VDOT-scaled Marathon Shape (`2/3 vol + 1/3 long`) | Runalyze-style Climb Shape (`2/3 climb + 1/3 longest ITRA`) | Speed-adaptive volume target |
| `v2.3` | Vickers-Smyth volume×speed Riegel-Daniels hybrid | TRAP two-regime piecewise ultra (`<=75` vs `75->150 km-eq`) | Empirical two-regime curve |
| `v2.4` | 90d MMP Critical Speed (`CS/D'`) fusion + 3-model ensemble | 3-model trail ensemble (TRAP + Emig-ITRA + Climb Shape) | Strong wearable longitudinal accuracy |
| `v2.4+` | 90d `CS/D'` fusion + distance-specialized road ensemble (`v2.0/v2.2` 5K–HM + 4-model FM) | 55% TRAP two-regime + 45% Emig-ITRA | **Current production default** |

Committed reports live in `benchmarks/reports/version_comparison_report.md`, `benchmarks/reports/version_comparison_metrics.json`, `benchmarks/reports/benchmark_report.md`, `benchmarks/reports/benchmark_metrics.json`, `benchmarks/reports/ood_cross_validation_report.md`, `benchmarks/reports/ood_cross_validation_metrics.json`, `benchmarks/reports/itra_benchmark_report.md`, and `benchmarks/reports/itra_benchmark_metrics.json`. Narrative analysis and mathematical details live in [docs/ALGORITHM_BENCHMARK_REPORT.md](../docs/ALGORITHM_BENCHMARK_REPORT.md).

The optional single-race course model has a separate [fit and external validation report](reports/itra_refit_report.md).

The [running ability replay review](reports/ability_replay_review.md) compares cold-start forecasts with later official results and includes a read-only, fixed-heart-rate check for a local training history.
