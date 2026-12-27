"""Download official ITRA/UTMB Performance Index ground-truth datasets into benchmarks/data/itra/.

All downloaded files live under benchmarks/data/itra/ (gitignored) and are reused offline if present.
Sources (all verified 200 OK, zero auth required):
  1. HuggingFace pablosastregarau/utmb_runners_2025/utmb2025.csv (~268 KB):
     2,586 runners with official 2025 0-1000 UTMB/ITRA Performance Index (join key: runnerUri).
  2. HuggingFace pablosastregarau/utmb_results_archives/all_results_utmb.csv (~2.96 MB):
     ~35,300 UTMB race finishes (2003-2024) joinable to utmb2025.csv via exact runnerUri / runner_id.
  3. CMU TRAP ITRA/Results1.csv (~21.9 MB, TSV):
     Global multi-distance (20K-100K+) trail race results joining benchmarks/data/trap/Race_info.csv.

Also ensures Race_info.csv & history_matched_2018.csv (via download_datasets.py) and
TRAP 2015-2017 / TidyTuesday / FitRec OOD (via download_ood_datasets.py) are cached when requested.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

BENCH_DIR = Path(__file__).resolve().parent
DATA_DIR = BENCH_DIR / "data"
ITRA_DIR = DATA_DIR / "itra"

sys.path.insert(0, str(BENCH_DIR))

from download_datasets import TRAP_RAW_BASE, _download_file

ITRA_FILES = {
    "utmb2025.csv": "https://huggingface.co/datasets/pablosastregarau/utmb_runners_2025/resolve/main/utmb2025.csv",
    "all_results_utmb.csv": (
        "https://huggingface.co/datasets/pablosastregarau/utmb_results_archives/resolve/main/all_results_utmb.csv"
    ),
    "Results1.csv": f"{TRAP_RAW_BASE}/ITRA/Results1.csv",
}


def _is_valid_csv(path: Path, min_bytes: int = 1024) -> bool:
    return path.exists() and path.is_file() and path.stat().st_size >= min_bytes


def ensure_itra_datasets(*, force: bool = False, include_deps: bool = True) -> dict[str, Path]:
    """Ensure all ITRA benchmark datasets exist locally, downloading only missing files."""
    paths = {name: ITRA_DIR / name for name in ITRA_FILES}
    missing = [name for name, p in paths.items() if force or not _is_valid_csv(p)]
    if missing:
        print(
            f"[data] Missing ITRA datasets ({', '.join(missing)}), downloading into benchmarks/data/itra/...",
            flush=True,
        )
        ITRA_DIR.mkdir(parents=True, exist_ok=True)
        with httpx.Client() as client:
            for name in missing:
                _download_file(client, ITRA_FILES[name], paths[name], force=force)
    else:
        print(f"[data] Using cached local ITRA datasets in {ITRA_DIR.relative_to(BENCH_DIR.parent)}/", flush=True)

    if include_deps:
        # Ensure Race_info.csv & history_matched_2018.csv (and FitRec) exist
        from download_datasets import ensure_datasets
        from download_ood_datasets import ensure_ood_datasets

        ensure_datasets(only="all")
        ensure_ood_datasets(only="all")

    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description="Download ITRA/UTMB Performance Index benchmark datasets.")
    parser.add_argument("--force", action="store_true", help="Re-download even if cached files exist.")
    parser.add_argument(
        "--skip-deps",
        action="store_true",
        help="Only download the 3 ITRA files without checking base/OOD dataset dependencies.",
    )
    args = parser.parse_args()
    ensure_itra_datasets(force=args.force, include_deps=not args.skip_deps)


if __name__ == "__main__":
    main()
