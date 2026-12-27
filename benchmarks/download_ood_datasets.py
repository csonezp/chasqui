"""Download external Out-of-Distribution (OOD) public datasets into benchmarks/data/ood/.

All 4 OOD datasets are strictly disjoint from the original 3 benchmark datasets:
  1. Garmin Marathon Training Blocks (Gintoro et al., 2025, Zenodo 19394056): 100 real Garmin
     training summaries (speed, Avg/Max HR, distance, longest run) -> actual Marathon Time.
  2. CMU TRAP ITRA History 2015-2017 (filtered strictly to athletes NOT in 2018): 5,326 unseen
     trail athletes and ~66k finishes across 2015-2017.
  3. TidyTuesday Global Ultra Trail Running 2012-2021 (1,207 races / ~138k ultra finishes across 60+ countries).
  4. Disjoint UCSD FitRec Wearable Cohort: 36 fresh mid-stride offsets across 4.59 GB
     endomondoHR_proper.json, strictly excluding all userIds in benchmarks/data/fitrec_running_sample.jsonl.gz.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

BENCH_DIR = Path(__file__).resolve().parent
DATA_DIR = BENCH_DIR / "data"
OOD_DIR = DATA_DIR / "ood"

sys.path.insert(0, str(BENCH_DIR))

from download_datasets import (
    FITREC_PROPER_URL,
    TRAP_RAW_BASE,
    _download_file,
    _fetch_fitrec_slice,
    _is_valid_cached,
)

ZENODO_GARMIN_URL = "https://zenodo.org/api/records/19394056/files/smy_garmin.csv/content"
TRAP_OOD_FILES = {
    "trap_2015_2017/history_matched_2015.csv": f"{TRAP_RAW_BASE}/raw_utmb/ITRA_history/history_matched_2015.csv",
    "trap_2015_2017/history_matched_2016.csv": f"{TRAP_RAW_BASE}/raw_utmb/ITRA_history/history_matched_2016.csv",
    "trap_2015_2017/history_matched_2017.csv": f"{TRAP_RAW_BASE}/raw_utmb/ITRA_history/history_matched_2017.csv",
}
TIDYTUESDAY_FILES = {
    "tidytuesday_ultra/race.csv": "https://raw.githubusercontent.com/rfordatascience/tidytuesday/master/data/2021/2021-10-26/race.csv",
    "tidytuesday_ultra/ultra_rankings.csv": "https://raw.githubusercontent.com/rfordatascience/tidytuesday/master/data/2021/2021-10-26/ultra_rankings.csv",
}


def _load_existing_fitrec_users() -> set[str]:
    base_sample = DATA_DIR / "fitrec_running_sample.jsonl.gz"
    if not base_sample.exists():
        return set()
    users: set[str] = set()
    with gzip.open(base_sample, "rt", encoding="utf-8") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
                if rec.get("userId"):
                    users.add(str(rec["userId"]))
            except json.JSONDecodeError:
                continue
    return users


def _sample_fitrec_ood_disjoint(
    client: httpx.Client,
    dest: Path,
    *,
    slices: int = 36,
    slice_mb: float = 2.5,
    max_per_user: int = 25,
    workers: int = 8,
    force: bool = False,
) -> None:
    """Sample a strictly disjoint FitRec wearable cohort from mid-stride offsets unseen by original sample."""
    if _is_valid_cached(dest) and not force:
        print(f"[skip] {dest.relative_to(BENCH_DIR)} ({dest.stat().st_size / 1048576:.2f} MB)")
        return

    excluded_users = _load_existing_fitrec_users()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    head = client.head(FITREC_PROPER_URL, follow_redirects=True, timeout=30.0)
    head.raise_for_status()
    total_bytes = int(head.headers["content-length"])
    slice_bytes = int(slice_mb * 1024 * 1024)
    # Shift by half-stride + finer grid so byte ranges do not overlap original 24-slice offsets
    stride = max(slice_bytes, (total_bytes - slice_bytes) // max(1, slices))
    half_shift = stride // 2
    ranges = [
        (i, min(total_bytes - slice_bytes, i * stride + half_shift), min(total_bytes - 1, i * stride + half_shift + slice_bytes - 1))
        for i in range(slices)
    ]

    print(
        f"[range-ood] FitRec disjoint sample (excluding {len(excluded_users)} seen users) -> "
        f"{slices} shifted slices x {slice_mb:.1f} MB ({workers} workers)...",
        flush=True,
    )
    t_start = time.time()
    scanned = 0
    seen_ids: set[str] = set()
    user_records: dict[str, list[dict]] = defaultdict(list)
    sport_counts: Counter[str] = Counter()
    trail_kept = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_fetch_fitrec_slice, i, s, e) for i, s, e in ranges]
        done_n = 0
        for fut in concurrent.futures.as_completed(futs):
            done_n += 1
            try:
                _, n_lines, items = fut.result()
            except (httpx.HTTPError, OSError, ValueError) as exc:
                print(f"  [warn] slice failed: {exc}", flush=True)
                continue
            scanned += n_lines
            for item in items:
                uid = str(item["userId"])
                if uid in excluded_users:
                    continue
                wid = str(item.get("id") or f"{uid}:{item['timestamp'][0]}")
                if wid in seen_ids or len(user_records[uid]) >= max_per_user:
                    continue
                seen_ids.add(wid)
                user_records[uid].append(item)
                sport_counts[item["sport"]] += 1
                if item["inferred_subtype"] == "trail_run":
                    trail_kept += 1
            if done_n % 9 == 0 or done_n == slices:
                print(
                    f"  [progress] {done_n}/{slices} slices ({time.time() - t_start:.1f}s) | "
                    f"scanned={scanned} kept={len(seen_ids)} trail={trail_kept} unseen_users={len(user_records)}",
                    flush=True,
                )

    written = 0
    multi_run = 0
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
        for items in user_records.values():
            items.sort(key=lambda r: r["timestamp"][0])
            if len(items) >= 3:
                multi_run += 1
            for item in items:
                out.write(json.dumps(item, separators=(",", ":")) + "\n")
                written += 1
    tmp.replace(dest)
    print(
        f"[ok]   {dest.relative_to(BENCH_DIR)} ({dest.stat().st_size / 1048576:.2f} MB) | "
        f"unseen_users={len(user_records)} (>=3 runs: {multi_run}) kept={written} "
        f"trail={trail_kept} sports={dict(sport_counts)} elapsed={time.time() - t_start:.1f}s",
        flush=True,
    )


def ensure_ood_datasets(
    *,
    only: str = "all",
    force: bool = False,
    fitrec_slices: int = 36,
    fitrec_workers: int = 8,
) -> None:
    """Ensure all requested OOD datasets exist under benchmarks/data/ood/."""
    need_garmin = only in ("all", "garmin")
    need_trap = only in ("all", "trap_ood")
    need_ultra = only in ("all", "tidytuesday")
    need_fitrec = only in ("all", "fitrec_ood")

    garmin_dest = OOD_DIR / "garmin_marathon_zenodo.csv"
    fitrec_dest = OOD_DIR / "fitrec_ood_disjoint.jsonl.gz"

    missing: list[str] = []
    if need_garmin and (force or not _is_valid_cached(garmin_dest)):
        missing.append("garmin_zenodo")
    if need_trap and (force or any(not _is_valid_cached(OOD_DIR / rel) for rel in TRAP_OOD_FILES)):
        missing.append("trap_2015_2017")
    if need_ultra and (force or any(not _is_valid_cached(OOD_DIR / rel) for rel in TIDYTUESDAY_FILES)):
        missing.append("tidytuesday_ultra")
    if need_fitrec and (force or not _is_valid_cached(fitrec_dest)):
        missing.append("fitrec_ood_disjoint")

    if not missing:
        print(f"[data] Using cached local OOD datasets in {OOD_DIR.relative_to(BENCH_DIR.parent)}/", flush=True)
        return

    print(f"[data] Missing OOD datasets ({', '.join(missing)}), downloading into benchmarks/data/ood/...", flush=True)
    OOD_DIR.mkdir(parents=True, exist_ok=True)
    with httpx.Client() as client:
        if need_garmin:
            _download_file(client, ZENODO_GARMIN_URL, garmin_dest, force=force)
        if need_trap:
            for rel, url in TRAP_OOD_FILES.items():
                _download_file(client, url, OOD_DIR / rel, force=force)
        if need_ultra:
            for rel, url in TIDYTUESDAY_FILES.items():
                _download_file(client, url, OOD_DIR / rel, force=force)
        if need_fitrec:
            _sample_fitrec_ood_disjoint(
                client, fitrec_dest, slices=fitrec_slices, workers=fitrec_workers, force=force
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Download external OOD cross-validation datasets.")
    parser.add_argument(
        "--only",
        choices=["all", "garmin", "trap_ood", "tidytuesday", "fitrec_ood"],
        default="all",
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--fitrec-slices", type=int, default=36)
    parser.add_argument("--fitrec-workers", type=int, default=8)
    args = parser.parse_args()
    ensure_ood_datasets(
        only=args.only,
        force=args.force,
        fitrec_slices=args.fitrec_slices,
        fitrec_workers=args.fitrec_workers,
    )


if __name__ == "__main__":
    main()
