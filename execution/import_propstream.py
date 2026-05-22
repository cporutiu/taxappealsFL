"""
PropStream CSV importer — loads recent commercial sales into .tmp/parcels.db.

The user exports from PropStream (7-day trial) after filtering for commercial
properties in Miami-Dade and Broward counties, FL, with dates Oct 2025–present.

Usage:
    python execution/import_propstream.py <path-to-export.csv>
    python execution/import_propstream.py <path> --dry-run
    python execution/import_propstream.py <path> --county 23

Column detection is fuzzy (case-insensitive substring match) to handle PropStream
renaming columns between export formats.
"""

import argparse
import csv
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DB_PATH = Path(".tmp/parcels.db")
ASSESSMENT_YEAR = 2025

# Miami-Dade zip codes (non-exhaustive but covers major commercial areas)
MIAMI_DADE_ZIPS = {
    "33010", "33012", "33013", "33014", "33015", "33016", "33018",
    "33030", "33031", "33032", "33033", "33034", "33035", "33039",
    "33054", "33055", "33056",
    "33101", "33109", "33122", "33125", "33126", "33127", "33128",
    "33129", "33130", "33131", "33132", "33133", "33134", "33135",
    "33136", "33137", "33138", "33139", "33140", "33141", "33142",
    "33143", "33144", "33145", "33146", "33147", "33149", "33150",
    "33154", "33155", "33156", "33157", "33158", "33160", "33161",
    "33162", "33165", "33166", "33167", "33168", "33169", "33170",
    "33172", "33173", "33174", "33175", "33176", "33177", "33178",
    "33179", "33180", "33181", "33182", "33183", "33184", "33185",
    "33186", "33187", "33189", "33190", "33193", "33194", "33196",
}

# Broward zip codes (non-exhaustive)
BROWARD_ZIPS = {
    "33004", "33009", "33019", "33020", "33021", "33022", "33023",
    "33024", "33025", "33026", "33027", "33028", "33029",
    "33060", "33061", "33062", "33063", "33064", "33065", "33066",
    "33067", "33068", "33069", "33071", "33073", "33076",
    "33301", "33304", "33305", "33306", "33308", "33309", "33310",
    "33311", "33312", "33313", "33314", "33315", "33316", "33317",
    "33319", "33321", "33322", "33323", "33324", "33325", "33326",
    "33327", "33328", "33329", "33330", "33331", "33332", "33334",
    "33388", "33394",
    "33441", "33442", "33444", "33445", "33446",
}

# Warranty / arm's-length deed types
WARRANTY_DEED_TYPES = {
    "warranty deed", "special warranty deed", "wd", "spwd", "swd",
    "warranty", "grant deed",
}

# ---------------------------------------------------------------------------
# Fuzzy column detection helpers
# ---------------------------------------------------------------------------

# Each tuple: (field_name, list_of_substrings_to_match_in_order_of_preference)
COLUMN_PATTERNS = [
    ("address",     ["property address", "address"]),
    ("city",        ["city"]),
    ("state",       ["state"]),
    ("zip",         ["zip"]),
    ("parcel_id",   ["apn", "folio", "parcel id", "parcel_id", "parcel"]),
    ("sale_date",   ["last sale date", "sale date", "sold date", "close date"]),
    ("sale_price",  ["last sale price", "sale price", "sale amount", "sold price", "close price"]),
    ("doc_type",    ["document type", "doc type", "deed type", "recording type"]),
    ("county",      ["county"]),
    ("prop_type",   ["property type", "land use", "use code", "prop type"]),
]


def detect_columns(header_row: list[str]) -> dict[str, str | None]:
    """
    Map logical field names to actual CSV column names using fuzzy substring
    matching (case-insensitive). Returns None for fields not found.
    """
    normalized = {col.strip().lower(): col for col in header_row}
    mapping: dict[str, str | None] = {}

    for field, patterns in COLUMN_PATTERNS:
        found = None
        for pat in patterns:
            for norm_col, orig_col in normalized.items():
                if pat in norm_col:
                    found = orig_col
                    break
            if found:
                break
        mapping[field] = found

    return mapping


# ---------------------------------------------------------------------------
# Data extraction helpers
# ---------------------------------------------------------------------------

def clean_parcel_id(raw: str) -> str:
    """Strip dashes, spaces, and non-alphanumeric chars from a parcel/folio."""
    return re.sub(r"[\s\-\.]", "", raw.strip())


def parse_sale_date(raw: str) -> tuple[int | None, int | None]:
    """Return (sale_year, sale_month) from MM/DD/YYYY or YYYY-MM-DD strings."""
    raw = raw.strip()
    if not raw:
        return None, None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.year, dt.month
        except ValueError:
            continue
    return None, None


def parse_price(raw: str) -> float | None:
    """Strip currency symbols and commas, return float or None."""
    cleaned = re.sub(r"[^\d.]", "", raw.strip())
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def infer_county(parcel_id: str, county_str: str, city: str, zip_code: str,
                 forced_county: int | None) -> int | None:
    """
    Return county_code (23=Miami-Dade, 16=Broward) using available signals.
    Priority: CLI override > column value > parcel ID length > zip.
    """
    if forced_county is not None:
        return forced_county

    # Explicit county column
    if county_str:
        c = county_str.strip().lower()
        if "miami" in c or "dade" in c:
            return 23
        if "broward" in c:
            return 16

    # Parcel ID length heuristic
    pid = parcel_id.replace(" ", "").replace("-", "")
    if len(pid) == 13:
        return 23
    if len(pid) == 12:
        return 16

    # Zip fallback
    z = zip_code.strip()[:5]
    if z in MIAMI_DADE_ZIPS:
        return 23
    if z in BROWARD_ZIPS:
        return 16

    return None


def is_warranty_deed(doc_type: str) -> bool:
    dt = doc_type.strip().lower()
    return any(wdt in dt for wdt in WARRANTY_DEED_TYPES)


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_dor_use_code(conn: sqlite3.Connection, parcel_id: str) -> str | None:
    """Look up DOR use code from existing parcels table."""
    row = conn.execute(
        "SELECT dor_use_code FROM parcels WHERE parcel_id = ? AND assessment_year = ?",
        (parcel_id, ASSESSMENT_YEAR),
    ).fetchone()
    return row[0] if row else None


def is_commercial_parcel(conn: sqlite3.Connection, parcel_id: str) -> bool:
    """Check if parcel_id is in the commercial_parcels view."""
    row = conn.execute(
        "SELECT 1 FROM commercial_parcels WHERE parcel_id = ? LIMIT 1",
        (parcel_id,),
    ).fetchone()
    return row is not None


def sale_already_exists(conn: sqlite3.Connection, parcel_id: str,
                        sale_year: int, sale_month: int, sale_price: float) -> bool:
    row = conn.execute(
        """SELECT 1 FROM sales
           WHERE parcel_id = ? AND sale_year = ? AND sale_month = ? AND sale_price = ?
           LIMIT 1""",
        (parcel_id, sale_year, sale_month, sale_price),
    ).fetchone()
    return row is not None


def insert_sale(conn: sqlite3.Connection, record: dict) -> None:
    conn.execute(
        """INSERT INTO sales (
               county_code, parcel_id, assessment_year, dor_use_code,
               qual_code, vi_code, sale_year, sale_month, sale_price,
               multi_parcel_sale, or_book, or_page,
               is_arms_length, is_fully_qualified
           ) VALUES (
               :county_code, :parcel_id, :assessment_year, :dor_use_code,
               :qual_code, :vi_code, :sale_year, :sale_month, :sale_price,
               :multi_parcel_sale, :or_book, :or_page,
               :is_arms_length, :is_fully_qualified
           )""",
        record,
    )


# ---------------------------------------------------------------------------
# Main importer
# ---------------------------------------------------------------------------

def run_import(csv_path: Path, dry_run: bool, forced_county: int | None) -> None:
    if not csv_path.exists():
        print(f"ERROR: File not found: {csv_path}", file=sys.stderr)
        sys.exit(1)

    if not DB_PATH.exists():
        print(f"ERROR: Database not found at {DB_PATH}. Run ingest_fl_dor.py first.",
              file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # Counters
    n_read = 0
    n_no_parcel = 0      # parcel ID missing or unparseable
    n_not_commercial = 0 # not in commercial_parcels view
    n_nominal = 0        # sale_price < 1000
    n_dup = 0            # already in sales table
    n_no_date = 0        # missing/unparseable sale date
    n_inserted = 0

    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            print("ERROR: CSV has no header row.", file=sys.stderr)
            sys.exit(1)

        col = detect_columns(list(reader.fieldnames))
        print("Column mapping detected:")
        for field, mapped in col.items():
            print(f"  {field:15s} -> {mapped or '(not found)'}")
        print()

        if col["parcel_id"] is None:
            print("ERROR: Cannot find parcel ID column. Check CSV headers.", file=sys.stderr)
            sys.exit(1)

        for row in reader:
            n_read += 1

            # --- Extract raw values ---
            raw_parcel  = row.get(col["parcel_id"], "") if col["parcel_id"] else ""
            raw_date    = row.get(col["sale_date"], "") if col["sale_date"] else ""
            raw_price   = row.get(col["sale_price"], "") if col["sale_price"] else ""
            raw_county  = row.get(col["county"], "") if col["county"] else ""
            raw_city    = row.get(col["city"], "") if col["city"] else ""
            raw_zip     = row.get(col["zip"], "") if col["zip"] else ""
            raw_doctype = row.get(col["doc_type"], "") if col["doc_type"] else ""

            # --- Clean parcel ID ---
            parcel_id = clean_parcel_id(raw_parcel)
            if not parcel_id:
                n_no_parcel += 1
                continue

            # --- Parse sale date ---
            sale_year, sale_month = parse_sale_date(raw_date)
            if sale_year is None or sale_month is None:
                n_no_date += 1
                continue

            # --- Parse sale price ---
            sale_price = parse_price(raw_price)
            if sale_price is None or sale_price < 1000:
                n_nominal += 1
                continue

            # --- Check commercial_parcels view ---
            if not is_commercial_parcel(conn, parcel_id):
                n_not_commercial += 1
                continue

            # --- Dedup check ---
            if sale_already_exists(conn, parcel_id, sale_year, sale_month, sale_price):
                n_dup += 1
                continue

            # --- Resolve county ---
            county_code = infer_county(parcel_id, raw_county, raw_city, raw_zip,
                                       forced_county)

            # --- Resolve DOR use code from parcels table ---
            dor_use_code = get_dor_use_code(conn, parcel_id)

            # --- Build record ---
            record = {
                "county_code":        county_code,
                "parcel_id":          parcel_id,
                "assessment_year":    ASSESSMENT_YEAR,
                "dor_use_code":       dor_use_code,
                "qual_code":          "01",   # arm's-length assumed for warranty deeds
                "vi_code":            None,
                "sale_year":          sale_year,
                "sale_month":         sale_month,
                "sale_price":         sale_price,
                "multi_parcel_sale":  None,
                "or_book":            None,
                "or_page":            None,
                "is_arms_length":     1,
                "is_fully_qualified": 1,
            }

            if not dry_run:
                insert_sale(conn, record)
            n_inserted += 1

    if not dry_run:
        conn.commit()

    conn.close()

    # --- Summary ---
    tag = "[DRY RUN] " if dry_run else ""
    print(f"{tag}Import complete")
    print(f"  Rows read          : {n_read}")
    print(f"  Skipped — no parcel ID    : {n_no_parcel}")
    print(f"  Skipped — no/bad date     : {n_no_date}")
    print(f"  Skipped — nominal (<$1k)  : {n_nominal}")
    print(f"  Skipped — not commercial  : {n_not_commercial}")
    print(f"  Skipped — duplicate       : {n_dup}")
    print(f"  {'Would insert' if dry_run else 'Inserted'}             : {n_inserted}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import PropStream CSV export into .tmp/parcels.db sales table."
    )
    parser.add_argument("csv_file", help="Path to PropStream CSV export")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Parse and validate without writing to the database",
    )
    parser.add_argument(
        "--county", type=int, choices=[16, 23],
        help="Force county code (23=Miami-Dade, 16=Broward). Overrides auto-detection.",
    )
    args = parser.parse_args()

    run_import(
        csv_path=Path(args.csv_file),
        dry_run=args.dry_run,
        forced_county=args.county,
    )


if __name__ == "__main__":
    main()
