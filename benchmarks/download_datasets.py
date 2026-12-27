"""Download and sample public running & trail benchmark datasets into benchmarks/data/.

All downloaded files live under benchmarks/data/ (gitignored).
Datasets:
  1. Vickers & Vertosick (2016, BMC): ~2,300 recreational runners' paired race times & weekly mileage.
  2. CMU TRAP (Fogliato et al., JQAS 2020): ITRA race metadata + UTMB athletes' multi-distance ITRA histories.
  3. UCSD FitRec / EndoMondo (Ni et al., WWW 2019): streamed stratified sample of real GPS + Alt + HR sequences.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import gzip
import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"

VICKERS_URLS = [
    "https://raw.githubusercontent.com/RohanAlexander/telling_stories/main/inputs/data/13102_2016_52_MOESM2_ESM.xlsx",
    "https://static-content.springer.com/esm/art%3A10.1186%2Fs13102-016-0052-y/MediaObjects/13102_2016_52_MOESM2_ESM.xlsx",
]
TRAP_RAW_BASE = "https://raw.githubusercontent.com/ricfog/TRAP-data/master"
TRAP_FILES = {
    "trap/Race_info.csv": f"{TRAP_RAW_BASE}/ITRA/Race_info.csv",
    "trap/history_matched_2018.csv": f"{TRAP_RAW_BASE}/raw_utmb/ITRA_history/history_matched_2018.csv",
    "trap/utmb_2018.csv": f"{TRAP_RAW_BASE}/raw_utmb/UTMB_runners_performance/utmb_2018.csv",
}
FITREC_PROPER_URL = "https://mcauleylab.ucsd.edu/public_datasets/gdrive/fitrec/endomondoHR_proper.json"

RUNNING_SPORTS = {"run", "running", "trail running", "treadmill running", "orienteering"}


def _download_file(
    client: httpx.Client,
    urls: str | list[str],
    dest: Path,
    *,
    force: bool = False,
    expected_magic: bytes | None = None,
) -> None:
    if dest.exists() and dest.stat().st_size > 0 and not force:
        if expected_magic is None or dest.read_bytes()[: len(expected_magic)] == expected_magic:
            print(f"[skip] {dest.relative_to(ROOT)} ({dest.stat().st_size / 1024:.1f} KB)")
            return
        print(f"[redownload] {dest.relative_to(ROOT)} failed magic check", flush=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    url_list = [urls] if isinstance(urls, str) else list(urls)
    last_exc: Exception | None = None
    for url in url_list:
        for attempt in range(3):
            try:
                with client.stream("GET", url, follow_redirects=True, timeout=60.0) as resp:
                    resp.raise_for_status()
                    total = 0
                    header_buf = bytearray()
                    with tmp.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if expected_magic and len(header_buf) < len(expected_magic):
                                header_buf.extend(chunk[: len(expected_magic) - len(header_buf)])
                            fh.write(chunk)
                            total += len(chunk)
                    if expected_magic and bytes(header_buf[: len(expected_magic)]) != expected_magic:
                        raise ValueError(f"Unexpected file header {bytes(header_buf)!r} (expected {expected_magic!r})")
                tmp.replace(dest)
                print(f"[ok]   {dest.relative_to(ROOT)} ({total / 1024:.1f} KB)", flush=True)
                return
            except (httpx.HTTPError, OSError, ValueError) as exc:
                last_exc = exc
                if attempt < 2:
                    wait_s = 2 * (attempt + 1)
                    print(f"[retry {attempt + 1}/2] {dest.name}: {exc} (sleeping {wait_s}s)", flush=True)
                    time.sleep(wait_s)
    raise RuntimeError(f"Failed to download {dest.name}: {last_exc}") from last_exc


def _is_running_line(line: str) -> bool:
    lower = line.lower()
    return (
        "'sport': 'run'" in lower
        or '"sport": "run"' in lower
        or "'sport': 'running'" in lower
        or "'sport': 'trail" in lower
        or "'sport': 'treadmill" in lower
        or "'sport': 'orienteering'" in lower
    )


def _parse_line(line: str) -> dict | None:
    text = line.strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        try:
            # Fast path for McAuley Lab Python dict literals (single quotes, no embedded apostrophes in numeric arrays)
            obj = json.loads(text.replace("'", '"'))
        except json.JSONDecodeError:
            try:
                obj = ast.literal_eval(text)
            except (SyntaxError, ValueError, TypeError):
                return None
    return obj if isinstance(obj, dict) else None


def _quick_elev_gain(altitudes: list) -> float:
    if not altitudes or len(altitudes) < 5:
        return 0.0
    gain = 0.0
    ref = None
    for val in altitudes:
        if val is None:
            continue
        try:
            a = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(a) or a < -500 or a > 8000:
            continue
        if ref is None:
            ref = a
            continue
        delta = a - ref
        if delta >= 3.0:
            gain += delta
            ref = a
        elif delta <= -3.0:
            ref = a
    return gain


def _quick_distance_km(lats: list, lons: list) -> float:
    if not lats or not lons or len(lats) != len(lons) or len(lats) < 5:
        return 0.0
    total = 0.0
    prev = None
    for lat, lon in zip(lats, lons, strict=False):
        try:
            la, lo = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(la) and math.isfinite(lo)):
            continue
        if prev is not None:
            p_la, p_lo = prev
            dlat = math.radians(la - p_la)
            dlon = math.radians(lo - p_lo)
            mid = math.radians((la + p_la) * 0.5)
            d = 6371000.0 * math.hypot(dlat, dlon * math.cos(mid))
            if 0.0 < d < 250.0:
                total += d
        prev = (la, lo)
    return total / 1000.0


def _extract_running_workout(line: str) -> dict | None:
    if not _is_running_line(line):
        return None
    rec = _parse_line(line)
    if not rec:
        return None
    sport = str(rec.get("sport") or "").strip().lower()
    if sport not in RUNNING_SPORTS:
        return None
    uid = str(rec.get("userId") or "")
    ts = rec.get("timestamp")
    hr = rec.get("heart_rate")
    lats = rec.get("latitude")
    lons = rec.get("longitude")
    if not (uid and isinstance(ts, list) and isinstance(hr, list) and len(ts) >= 30 and len(ts) == len(hr)):
        return None
    dur_s = float(ts[-1]) - float(ts[0])
    if dur_s < 600 or dur_s > 86400:
        return None
    dist_km = _quick_distance_km(lats or [], lons or [])
    if dist_km < 1.5 or dist_km > 180.0:
        return None
    avg_speed = (dist_km * 1000.0) / dur_s
    if avg_speed < 0.7 or avg_speed > 6.8:
        return None

    alts = rec.get("altitude") or []
    elev_gain = _quick_elev_gain(alts)
    climb_density = elev_gain / max(dist_km, 0.5)
    is_trail = (
        sport in {"trail running", "orienteering"}
        or (climb_density >= 28.0 and elev_gain >= 150.0)
    )
    return {
        "id": rec.get("id"),
        "userId": uid,
        "gender": rec.get("gender"),
        "sport": sport,
        "inferred_subtype": "trail_run" if is_trail else "road_run",
        "approx_dist_km": round(dist_km, 2),
        "approx_elev_m": round(elev_gain, 1),
        "timestamp": ts,
        "heart_rate": hr,
        "altitude": alts if len(alts) == len(ts) else [],
        "latitude": lats if isinstance(lats, list) and len(lats) == len(ts) else [],
        "longitude": lons if isinstance(lons, list) and len(lons) == len(ts) else [],
        "speed": rec.get("speed") if isinstance(rec.get("speed"), list) and len(rec.get("speed")) == len(ts) else [],
    }


def _fetch_fitrec_slice(idx: int, start: int, end: int) -> tuple[int, int, list[dict]]:
    with httpx.Client(timeout=90.0) as c:
        resp = c.get(FITREC_PROPER_URL, headers={"Range": f"bytes={start}-{end}"}, follow_redirects=True)
        resp.raise_for_status()
        text = resp.content.decode("utf-8", errors="ignore")
    lines = text.splitlines()
    # Drop potentially truncated boundary lines when starting mid-file
    if start > 0 and len(lines) > 1:
        lines = lines[1:]
    if len(lines) > 1:
        lines = lines[:-1]
    out = []
    for line in lines:
        item = _extract_running_workout(line)
        if item is not None:
            out.append(item)
    return idx, len(lines), out


def _sample_fitrec_ranged(
    client: httpx.Client,
    dest: Path,
    *,
    slices: int = 24,
    slice_mb: float = 2.5,
    max_per_user: int = 25,
    workers: int = 8,
    force: bool = False,
) -> None:
    """Sample diverse longitudinal running/trail cohorts uniformly across 4.9 GB endomondoHR_proper.json via HTTP Range."""
    if dest.exists() and dest.stat().st_size > 0 and not force:
        print(f"[skip] {dest.relative_to(ROOT)} ({dest.stat().st_size / 1048576:.2f} MB)")
        return

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    head = client.head(FITREC_PROPER_URL, follow_redirects=True, timeout=30.0)
    head.raise_for_status()
    total_bytes = int(head.headers["content-length"])
    slice_bytes = int(slice_mb * 1024 * 1024)
    stride = max(slice_bytes, (total_bytes - slice_bytes) // max(1, slices))
    ranges = [(i, i * stride, min(total_bytes - 1, i * stride + slice_bytes - 1)) for i in range(slices)]

    print(
        f"[range] FitRec endomondoHR_proper.json ({total_bytes / 1073741824:.2f} GB) -> "
        f"{slices} uniform slices x {slice_mb:.1f} MB ({workers} workers)...",
        flush=True,
    )
    t_start = time.time()
    scanned = 0
    seen_ids: set[str] = set()
    user_records: dict[str, list[dict]] = defaultdict(list)
    sport_counts: Counter[str] = Counter()
    hilly_kept = 0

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
                wid = str(item.get("id") or f"{item['userId']}:{item['timestamp'][0]}")
                if wid in seen_ids:
                    continue
                uid = item["userId"]
                if len(user_records[uid]) >= max_per_user:
                    continue
                seen_ids.add(wid)
                user_records[uid].append(item)
                sport_counts[item["sport"]] += 1
                if item["inferred_subtype"] == "trail_run":
                    hilly_kept += 1
            if done_n % 6 == 0 or done_n == slices:
                print(
                    f"  [progress] {done_n}/{slices} slices ({time.time() - t_start:.1f}s) | "
                    f"scanned={scanned} kept={len(seen_ids)} trail_hilly={hilly_kept} users={len(user_records)}",
                    flush=True,
                )

    written = 0
    multi_run_users = 0
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
        for uid, items in user_records.items():
            items.sort(key=lambda r: r["timestamp"][0])
            if len(items) >= 3:
                multi_run_users += 1
            for item in items:
                out.write(json.dumps(item, separators=(",", ":")) + "\n")
                written += 1
    tmp.replace(dest)
    print(
        f"[ok]   {dest.relative_to(ROOT)} ({dest.stat().st_size / 1048576:.2f} MB) | "
        f"scanned={scanned} kept={written} users={len(user_records)} "
        f"(>=3 runs: {multi_run_users}) trail_or_hilly={hilly_kept} sports={dict(sport_counts)} "
        f"elapsed={time.time() - t_start:.1f}s",
        flush=True,
    )


def _is_valid_cached(dest: Path, expected_magic: bytes | None = None) -> bool:
    if not (dest.exists() and dest.stat().st_size > 0):
        return False
    if expected_magic is not None:
        return dest.read_bytes()[: len(expected_magic)] == expected_magic
    return True


def ensure_datasets(
    *,
    only: str = "all",
    force: bool = False,
    fitrec_slices: int = 24,
    fitrec_slice_mb: float = 2.5,
    fitrec_workers: int = 8,
    skip_fitrec: bool = False,
) -> None:
    """Ensure required public benchmark datasets exist in benchmarks/data/.

    Skips network access entirely when all requested files are already present locally;
    downloads only missing (or corrupted) files automatically.
    """
    need_vickers = only in ("all", "vickers")
    need_trap = only in ("all", "trap")
    need_fitrec = only in ("all", "fitrec") and not skip_fitrec

    vickers_dest = DATA_DIR / "vickers_vertosick_2016.xlsx"
    fitrec_dest = DATA_DIR / "fitrec_running_sample.jsonl.gz"

    missing: list[str] = []
    if need_vickers and (force or not _is_valid_cached(vickers_dest, expected_magic=b"PK\x03\x04")):
        missing.append("vickers")
    if need_trap and (force or any(not _is_valid_cached(DATA_DIR / rel) for rel in TRAP_FILES)):
        missing.append("trap")
    if need_fitrec and (force or not _is_valid_cached(fitrec_dest)):
        missing.append("fitrec")

    if not missing:
        print(f"[data] Using cached local datasets in {DATA_DIR.relative_to(ROOT.parent)}/", flush=True)
        return

    print(f"[data] Missing datasets ({', '.join(missing)}), downloading into benchmarks/data/...", flush=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with httpx.Client() as client:
        if need_vickers:
            _download_file(client, VICKERS_URLS, vickers_dest, force=force, expected_magic=b"PK\x03\x04")
        if need_trap:
            for rel_path, url in TRAP_FILES.items():
                _download_file(client, url, DATA_DIR / rel_path, force=force)
        if need_fitrec:
            _sample_fitrec_ranged(
                client,
                fitrec_dest,
                slices=fitrec_slices,
                slice_mb=fitrec_slice_mb,
                workers=fitrec_workers,
                force=force,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Download public benchmark datasets for Chasqui.")
    parser.add_argument("--force", action="store_true", help="Re-download existing files.")
    parser.add_argument("--fitrec-slices", type=int, default=24, help="Uniform byte-range slices across FitRec.")
    parser.add_argument("--fitrec-slice-mb", type=float, default=2.5, help="Size in MB of each FitRec slice.")
    parser.add_argument("--fitrec-workers", type=int, default=8, help="Concurrent HTTP range workers.")
    parser.add_argument("--skip-fitrec", action="store_true", help="Skip FitRec download.")
    args = parser.parse_args()

    ensure_datasets(
        force=args.force,
        fitrec_slices=args.fitrec_slices,
        fitrec_slice_mb=args.fitrec_slice_mb,
        fitrec_workers=args.fitrec_workers,
        skip_fitrec=args.skip_fitrec,
    )


if __name__ == "__main__":
    main()
