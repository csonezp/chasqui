# Chasqui Offline Algorithm Benchmark Suite

This directory provides reproducible offline evaluation scripts comparing Chasqui's physiological core (`src/chasqui/ai/physiology.py`) and local scoring algorithm (`src/chasqui/ai/local_algo.py`) against peer-reviewed running & trail datasets.

> **Git Hygiene**: Raw downloaded datasets (`benchmarks/data/`) and generated reports (`benchmarks/reports/`) are gitignored and stay local.

## Datasets Downloaded (`download_datasets.py`)

1. **Vickers & Vertosick (2016, BMC Sports Science, Medicine & Rehabilitation)** — `benchmarks/data/vickers_vertosick_2016.xlsx`
   - 2,303 recreational runners with paired 5K / 10K / Half / Marathon finish times, typical weekly mileage, official train/validation `group` (`group == 3` is the held-out validation split), and the paper's published `model1_time` baseline.
2. **CMU TRAP — ITRA & UTMB 2018** — `benchmarks/data/trap/`
   - 32,029 valid trail race finishes across 2,190 athletes spanning 20K to 170K (UTMB), used to validate empirical ITRA km-effort (`km + D+/100`) pace decay and cross-distance trail predictions.
3. **UCSD FitRec / EndoMondo Running Sequences** — `benchmarks/data/fitrec_running_sample.jsonl.gz`
   - 416 multi-channel GPS + altitude + speed + heart-rate workouts across 23 road/trail/dual runners sampled uniformly via HTTP Range requests, used to stress-test Chasqui's full pipeline (`calibrate -> features -> local_algo -> guard`) and longitudinal 90-day Critical Speed (`CS / D'`) fitting.

## Quick Start

```bash
# 1. Download public datasets locally (one-time, ~11 MB total)
.venv/bin/python benchmarks/download_datasets.py

# 2. Run single-version audit against current default engine
.venv/bin/python benchmarks/run_benchmark.py

# 3. Run full multi-version comparison (v1.9 legacy + v2.0..v2.4 decoupled variants)
.venv/bin/python benchmarks/compare_versions.py
```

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

Outputs are saved locally to `benchmarks/reports/version_comparison_report.md` and `benchmarks/reports/version_comparison_metrics.json`.
