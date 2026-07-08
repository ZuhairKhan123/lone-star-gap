"""
Builds a ZIP-level "daytime population" (workplace-based employment)
lookup from Census LEHD LODES data.

WHY THIS EXISTS: every other demographic number in this app is
RESIDENTIAL (where people live). For a business like a coffee shop or
lunch spot near an office district, the relevant population during
business hours can be completely different from who lives there. LEHD
LODES data counts jobs by workplace location, which is the closest free,
official proxy for daytime population.

===============================================================
HONEST WARNING: this is the single least-tested part of this build.
Every other data source in this app goes through api.census.gov's REST
API, which was extensively tested against real error responses during
development. This script instead downloads and joins two large static
flat files (a state-wide block-level jobs file and a block-to-ZCTA
crosswalk), a genuinely different code path that could not be run
against real data from the development environment (no network access
to lehd.ces.census.gov). The column names, exact URL pattern, and join
logic are built from LEHD's official technical documentation
(https://lehd.ces.census.gov/data/lodes/LODES8/LODESTechDoc8.3.pdf) as
of this writing, but you should sanity-check the output before trusting
it -- see "Sanity checks" at the bottom of this docstring.
===============================================================

Data sources (LODES8, Census Bureau, official):
  - WAC (Workplace Area Characteristics): jobs by workplace census block
    https://lehd.ces.census.gov/data/lodes/LODES8/tx/wac/tx_wac_S000_JT00_{year}.csv.gz
  - Geography crosswalk: block -> ZCTA (and other geographies)
    https://lehd.ces.census.gov/data/lodes/LODES8/tx/tx_xwalk.csv.gz

Usage:
    pip install pandas --break-system-packages
    python scripts/build_workplace_population.py
    # writes backend/workplace_population.json

    Or, if your network can't reach lehd.ces.census.gov directly, download
    both .csv.gz files manually from https://lehd.ces.census.gov/data/lodes/
    and pass their local paths:
    python scripts/build_workplace_population.py --wac-file tx_wac_S000_JT00_2022.csv.gz --xwalk-file tx_xwalk.csv.gz

Sanity checks after running:
  - Spot check a few well-known TX employment centers (e.g. downtown
    Houston 77002, downtown Dallas 75201) -- these should show workplace
    populations in the tens of thousands. A mostly-residential suburban
    ZIP should show much lower workplace population than its residential
    population from the main app.
  - If every ZIP shows suspiciously similar or zero values, the column
    name matching below likely needs adjusting for the actual file you
    downloaded -- print a few raw rows and check against the LODES tech
    doc's WAC/crosswalk layout tables.
"""

import argparse
import gzip
import json
import sys
import urllib.request
from pathlib import Path

try:
    import pandas as pd
except ImportError:
    print("This script requires pandas: pip install pandas --break-system-packages")
    sys.exit(1)

WAC_URL_TEMPLATE = "https://lehd.ces.census.gov/data/lodes/LODES8/tx/wac/tx_wac_S000_JT00_{year}.csv.gz"
XWALK_URL_TEMPLATE = "https://lehd.ces.census.gov/data/lodes/LODES8/tx/tx_xwalk.csv.gz"

OUTPUT_PATH = Path(__file__).parent.parent / "workplace_population.json"

# Column names per LODES8 technical documentation. Kept as constants
# (not hardcoded inline) so they're easy to fix in one place if the
# actual downloaded files use different casing/naming than expected.
WAC_BLOCK_COL = "w_geocode"
WAC_JOBS_COL = "C000"  # total number of jobs, all segments
XWALK_BLOCK_COL = "tabblk2020"
XWALK_ZCTA_COL_CANDIDATES = ["zcta", "ZCTA", "zcta5", "ZCTA5", "zcta20"]


def _download(url: str, dest: Path):
    print(f"Downloading {url} ...")
    urllib.request.urlretrieve(url, dest)
    print(f"  -> saved to {dest} ({dest.stat().st_size / 1e6:.1f} MB)")


def _find_zcta_column(df) -> str:
    for candidate in XWALK_ZCTA_COL_CANDIDATES:
        if candidate in df.columns:
            return candidate
    raise RuntimeError(
        f"Could not find a ZCTA column in the crosswalk file. Columns found: {list(df.columns)}. "
        f"Update XWALK_ZCTA_COL_CANDIDATES in this script to match."
    )


def build(wac_path: Path, xwalk_path: Path, output_path: Path):
    print("Loading WAC (workplace jobs by census block)...")
    wac = pd.read_csv(wac_path, compression="gzip", dtype={WAC_BLOCK_COL: str})
    if WAC_BLOCK_COL not in wac.columns or WAC_JOBS_COL not in wac.columns:
        raise RuntimeError(
            f"Expected columns '{WAC_BLOCK_COL}' and '{WAC_JOBS_COL}' not found in WAC file. "
            f"Columns found: {list(wac.columns)}. The LODES file format may have changed -- "
            f"check https://lehd.ces.census.gov/data/lodes/LODES8/LODESTechDoc8.3.pdf"
        )
    print(f"  {len(wac):,} blocks with job data")

    print("Loading geography crosswalk (block -> ZCTA)...")
    xwalk = pd.read_csv(xwalk_path, compression="gzip", dtype={XWALK_BLOCK_COL: str}, low_memory=False)
    zcta_col = _find_zcta_column(xwalk)
    print(f"  Using ZCTA column: '{zcta_col}'")

    print("Joining and aggregating to ZIP level...")
    merged = wac.merge(
        xwalk[[XWALK_BLOCK_COL, zcta_col]],
        left_on=WAC_BLOCK_COL, right_on=XWALK_BLOCK_COL, how="left",
    )
    missing = merged[zcta_col].isna().sum()
    if missing:
        print(f"  WARNING: {missing:,} of {len(merged):,} blocks had no ZCTA match and were dropped.")
    merged = merged.dropna(subset=[zcta_col])
    merged[zcta_col] = merged[zcta_col].astype(int).astype(str).str.zfill(5)

    by_zip = merged.groupby(zcta_col)[WAC_JOBS_COL].sum()
    result = {zip_code: int(jobs) for zip_code, jobs in by_zip.items()}

    with open(output_path, "w") as f:
        json.dump(result, f)

    print(f"\nWrote {len(result):,} ZIP codes to {output_path}")
    top5 = sorted(result.items(), key=lambda x: -x[1])[:5]
    print("Top 5 ZIPs by workplace jobs (sanity check these against known TX employment centers):")
    for z, jobs in top5:
        print(f"  {z}: {jobs:,} jobs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=2022, help="LODES data year (default 2022, matching this app's other Census data vintage)")
    parser.add_argument("--wac-file", type=str, default=None, help="Local path to an already-downloaded WAC .csv.gz (skips download)")
    parser.add_argument("--xwalk-file", type=str, default=None, help="Local path to an already-downloaded crosswalk .csv.gz (skips download)")
    args = parser.parse_args()

    tmp_dir = Path(__file__).parent / "_lodes_tmp"
    tmp_dir.mkdir(exist_ok=True)

    wac_path = Path(args.wac_file) if args.wac_file else tmp_dir / f"tx_wac_S000_JT00_{args.year}.csv.gz"
    xwalk_path = Path(args.xwalk_file) if args.xwalk_file else tmp_dir / "tx_xwalk.csv.gz"

    if not args.wac_file:
        _download(WAC_URL_TEMPLATE.format(year=args.year), wac_path)
    if not args.xwalk_file:
        _download(XWALK_URL_TEMPLATE, xwalk_path)

    build(wac_path, xwalk_path, OUTPUT_PATH)


if __name__ == "__main__":
    main()
