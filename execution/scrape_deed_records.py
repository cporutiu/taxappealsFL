"""
Supplement the sales table with recent deed records not yet in the SDF files.

The SDF covers commercial sales through roughly Sep 2025. This script fills the
gap from Oct 2025 onward using two county deed sources:

  1. Miami-Dade Clerk Commercial API (www2.miamidadeclerk.gov/Developers/)
     Queries by folio for triage candidate parcels. Requires an API key and
     pre-paid balance ($0.20 per folio lookup).
     Set MDCLERK_API_KEY=<key> in .env before running.
     Register at: https://www2.miamidadeclerk.gov/developers

  2. Broward Official Records — public SFTP bulk download
     Host: bcftp.broward.org  Port: 22  User/Pass: crpublic/crpublic
     Path: /Official_Records_Download
     Files: MM-DD-YYYYdoc-ver.txt (DOC) + MM-DD-YYYYlgl-ver.txt (LEGAL)
     Provides last 10 business days of recordings (no backfill beyond that).
     Pipe-delimited. Deed doc types: WD, SPWD, QCD, WDCO, D.

Records are inserted with qual_code='01' (arm's-length assumed for warranty
deeds) and is_arms_length=1. A dedup check prevents re-inserting existing sales.

Usage:
    python execution/scrape_deed_records.py
    python execution/scrape_deed_records.py --county 23
    python execution/scrape_deed_records.py --county 16
    python execution/scrape_deed_records.py --from-date 2025-10-01
    python execution/scrape_deed_records.py --dry-run
    python execution/scrape_deed_records.py --parcel-ids 0131250281160,0131250990050
"""

import sqlite3
import argparse
import time
import re
import io
from pathlib import Path
from datetime import date, datetime

import requests
import paramiko  # pip install paramiko

DB_PATH = Path(".tmp/parcels.db")
ENV_PATH = Path(".env")

# Warranty deed document type codes
MDADE_DEED_TYPES = {"WD", "WDCO", "SPWD", "DEED", "OFD", "QCD"}
BROWARD_DEED_TYPES = {"WD", "SPWD", "QCD", "WDCO", "D"}

MDCLERK_API_BASE = "https://www2.miamidadeclerk.gov/Developers/api"

# Broward SFTP credentials (public, no registration required)
BROWARD_SFTP_HOST = "bcftp.broward.org"
BROWARD_SFTP_PORT = 22
BROWARD_SFTP_USER = "crpublic"
BROWARD_SFTP_PASS = "crpublic"
BROWARD_SFTP_PATH = "/Official_Records_Download"

MDCLERK_RATE_LIMIT = 1.0       # seconds between API calls (paid — be careful)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_api_key() -> str | None:
    """Read MDCLERK_API_KEY from .env file."""
    if not ENV_PATH.exists():
        return None
    for line in ENV_PATH.read_text().splitlines():
        line = line.strip()
        if line.startswith("MDCLERK_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def get_sdf_cutoff(con: sqlite3.Connection) -> str:
    """Return the latest commercial sale date in the sales table (YYYY-MM-DD)."""
    row = con.execute("""
        SELECT MAX(s.sale_year * 100 + s.sale_month)
        FROM sales s
        JOIN parcels p ON s.parcel_id = p.parcel_id AND p.assessment_year = 2025
        JOIN commercial_parcels cp ON s.parcel_id = cp.parcel_id AND cp.assessment_year = 2025
        WHERE s.is_arms_length = 1
    """).fetchone()
    if row and row[0]:
        ym = row[0]
        yr, mo = ym // 100, ym % 100
        return f"{yr}-{mo:02d}-01"
    return "2025-01-01"


def get_triage_candidates(con: sqlite3.Connection,
                           county_code: int | None,
                           parcel_ids: list[str] | None) -> list[tuple]:
    """Return (county_code, parcel_id, dor_use_code) for parcels to check."""
    where = []
    params = []

    if county_code is not None:
        where.append("t.county_code = ?")
        params.append(county_code)

    if parcel_ids:
        placeholders = ",".join("?" for _ in parcel_ids)
        where.append(f"t.parcel_id IN ({placeholders})")
        params.extend(parcel_ids)
    else:
        # Only check triage candidates (priority, strong, moderate) — skip weak/no_file
        where.append("t.triage_class IN ('priority', 'strong', 'moderate')")

    where_clause = "WHERE " + " AND ".join(where) if where else ""

    rows = con.execute(f"""
        SELECT t.county_code, t.parcel_id, t.dor_use_code
        FROM triage t
        {where_clause}
        ORDER BY t.county_code, t.triage_class
    """, params).fetchall()
    return rows


def already_exists(con: sqlite3.Connection, parcel_id: str,
                   sale_year: int, sale_month: int, sale_price: float) -> bool:
    """Check if this sale is already in the database (dedup)."""
    row = con.execute("""
        SELECT 1 FROM sales
        WHERE parcel_id = ? AND sale_year = ? AND sale_month = ? AND sale_price = ?
        LIMIT 1
    """, (parcel_id, sale_year, sale_month, sale_price)).fetchone()
    return row is not None


def insert_deed_sale(con: sqlite3.Connection, county_code: int, parcel_id: str,
                     dor_use_code: str, sale_year: int, sale_month: int,
                     sale_price: float, or_book: str, or_page: str,
                     dry_run: bool) -> bool:
    """Insert a deed-sourced sale. Returns True if inserted."""
    # Skip nominal consideration transfers (e.g., $10 FL placeholder)
    if sale_price < 1_000:
        return False
    if already_exists(con, parcel_id, sale_year, sale_month, sale_price):
        return False

    if dry_run:
        print(f"    [dry-run] would insert: {parcel_id} {sale_year}-{sale_month:02d} ${sale_price:,.0f}")
        return True

    con.execute("""
        INSERT INTO sales
        (county_code, parcel_id, assessment_year, dor_use_code, qual_code,
         vi_code, sale_year, sale_month, sale_price, multi_parcel_sale,
         or_book, or_page, is_arms_length, is_fully_qualified)
        VALUES (?, ?, 2025, ?, '01', NULL, ?, ?, ?, NULL, ?, ?, 1, 1)
    """, (county_code, parcel_id, dor_use_code,
          sale_year, sale_month, sale_price, or_book, or_page))
    return True


# ---------------------------------------------------------------------------
# Miami-Dade — Clerk Commercial API
# ---------------------------------------------------------------------------

def scrape_miami_dade(con: sqlite3.Connection, candidates: list[tuple],
                      from_date: str, dry_run: bool) -> int:
    """
    Query Miami-Dade Clerk API by folio for each triage candidate.
    Returns count of new records inserted.

    API docs: https://www2.miamidadeclerk.gov/Developers/Help
    Cost: $0.20 per folio lookup (deducted from pre-paid balance).
    """
    api_key = load_api_key()
    if not api_key:
        print("  [Miami-Dade] MDCLERK_API_KEY not set in .env — skipping.")
        print("    Register at: https://www2.miamidadeclerk.gov/developers")
        print("    Then add MDCLERK_API_KEY=<your-key> to .env")
        return 0

    dade_candidates = [(county, pid, uc) for county, pid, uc in candidates if county == 23]
    if not dade_candidates:
        print("  [Miami-Dade] No candidates for county 23.")
        return 0

    cutoff_dt = datetime.strptime(from_date, "%Y-%m-%d")
    inserted = 0
    skipped = 0
    errors = 0

    print(f"  [Miami-Dade] Querying {len(dade_candidates):,} folios via Clerk API...")
    print(f"    Estimated cost: ~${len(dade_candidates) * 0.20:,.2f}")

    for i, (county, parcel_id, dor_use_code) in enumerate(dade_candidates):
        if i > 0 and i % 100 == 0:
            print(f"    Progress: {i}/{len(dade_candidates)} ({inserted} inserted, {errors} errors)")
            con.commit()

        try:
            url = f"{MDCLERK_API_BASE}/OfficialRecords"
            params = {
                "parameter1": parcel_id,
                "parameter2": "FN",   # FN = folio number search
                "authKey": api_key,
            }
            resp = requests.get(url, params=params, timeout=20)

            if resp.status_code == 401:
                print(f"    ERROR: API key rejected — check MDCLERK_API_KEY in .env")
                break
            if resp.status_code == 402:
                print(f"    ERROR: Insufficient balance — add credits at developer portal")
                break
            if resp.status_code != 200:
                errors += 1
                continue

            data = resp.json()
            records = data.get("OfficialRecordList", [])

            for rec in records:
                doc_type = str(rec.get("DOC_TYPE", "")).strip().upper()
                if doc_type not in MDADE_DEED_TYPES:
                    continue

                rec_date_str = rec.get("REC_DATE", "")
                try:
                    rec_dt = datetime.strptime(rec_date_str[:10], "%Y-%m-%d")
                except (ValueError, TypeError):
                    continue

                if rec_dt < cutoff_dt:
                    continue

                consideration = rec.get("CONSIDERATION", 0)
                try:
                    sale_price = float(str(consideration).replace(",", "").replace("$", ""))
                except (ValueError, TypeError):
                    continue

                or_book = str(rec.get("OR_BOOK", ""))
                or_page = str(rec.get("OR_PAGE", ""))

                if insert_deed_sale(con, county, parcel_id, dor_use_code,
                                    rec_dt.year, rec_dt.month, sale_price,
                                    or_book, or_page, dry_run):
                    inserted += 1
                else:
                    skipped += 1

        except requests.RequestException as e:
            errors += 1
            print(f"    WARN: {parcel_id} — {e}")

        time.sleep(MDCLERK_RATE_LIMIT)

    if not dry_run:
        con.commit()

    print(f"  [Miami-Dade] Done: {inserted} inserted, {skipped} skipped, {errors} errors")
    return inserted


# ---------------------------------------------------------------------------
# Broward — SFTP bulk download (public, free, last 10 business days)
# ---------------------------------------------------------------------------
# File specs from broward.org/RecordsTaxesTreasury/Records/Documents/ExportFilesLayout.pdf
#
# DOC file  MM-DD-YYYYdoc-ver.txt  — one row per recorded instrument
# Fields (pipe-delimited):
#   0  Instrument Number
#   1  Record Date YYYYMMDD
#   2  Record Date MM/DD/YYYY
#   3  Record Time HHMMSS
#   4  Document Type Code
#   5  Consideration Amount
#   6  Book Number (always 0)
#   7  Page Number (always 0)
#   8  Book Type
#   9  Legal Description
#   10 Parcel ID (12 chars, first parcel only)
#   11 Documentary Tax
#   12 Intangible Tax
#   13 Number of Names
#   14 Confidential (0=Public)
#   15 Status (V=Verified & Released)
#   ...
#
# LEGAL file  MM-DD-YYYYlgl-ver.txt  — additional parcel IDs for multi-parcel deeds
# Fields: instrument_number | legal_description | parcel_id


def _sftp_list_doc_files(sftp: paramiko.SFTPClient, from_dt: datetime) -> list[str]:
    """List DOC files on SFTP newer than from_dt. Returns filenames sorted oldest-first."""
    try:
        entries = sftp.listdir_attr(BROWARD_SFTP_PATH)
    except IOError as e:
        print(f"    ERROR: Cannot list SFTP directory: {e}")
        return []

    doc_files = []
    for entry in entries:
        name = entry.filename
        # Pattern: MM-DD-YYYYdoc-ver.txt
        m = re.match(r"(\d{2})-(\d{2})-(\d{4})doc-\w+\.txt$", name, re.IGNORECASE)
        if not m:
            continue
        mo, dd, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            file_dt = datetime(yr, mo, dd)
        except ValueError:
            continue
        if file_dt >= from_dt:
            doc_files.append((file_dt, name))

    doc_files.sort()
    return [name for _, name in doc_files]


def _parse_doc_file(content: str, broward_parcels: dict,
                    from_dt: datetime) -> list[dict]:
    """
    Parse a Broward DOC file. Returns list of deed records for commercial parcels.
    """
    results = []
    for line in content.splitlines():
        if not line.strip():
            continue
        fields = line.split("|")
        if len(fields) < 11:
            continue

        doc_type = fields[4].strip().upper()
        if doc_type not in BROWARD_DEED_TYPES:
            continue

        # Only public, non-void records (confidential=0, status=V)
        confidential = fields[14].strip() if len(fields) > 14 else ""
        if confidential not in ("", "0"):
            continue

        # Parse recording date
        rec_date_raw = fields[1].strip()  # YYYYMMDD
        try:
            rec_dt = datetime.strptime(rec_date_raw, "%Y%m%d")
        except ValueError:
            continue
        if rec_dt < from_dt:
            continue

        # Parse consideration
        try:
            sale_price = float(fields[5].strip() or "0")
        except ValueError:
            sale_price = 0.0

        instrument = fields[0].strip()
        parcel_raw = fields[10].strip()

        # Normalize parcel ID — strip leading zeros difference if any
        parcel_id = parcel_raw.replace("-", "").replace(" ", "")

        results.append({
            "instrument": instrument,
            "rec_dt": rec_dt,
            "doc_type": doc_type,
            "sale_price": sale_price,
            "parcel_id": parcel_id,
            "or_book": "0",
            "or_page": "0",
        })

    return results


def _parse_legal_file(content: str) -> dict[str, list[str]]:
    """
    Parse a Broward LEGAL file. Returns instrument_number -> [parcel_id, ...].
    Used to get additional parcel IDs when a deed covers multiple parcels.
    """
    result: dict[str, list[str]] = {}
    for line in content.splitlines():
        if not line.strip():
            continue
        fields = line.split("|")
        if len(fields) < 3:
            continue
        instrument = fields[0].strip()
        parcel_id = fields[2].strip().replace("-", "").replace(" ", "")
        if parcel_id and parcel_id != "000000000000":
            result.setdefault(instrument, []).append(parcel_id)
    return result


def scrape_broward(con: sqlite3.Connection, from_date: str,
                   dry_run: bool) -> int:
    """
    Download Broward Official Records SFTP bulk files and extract deed sales
    for commercial parcels. Covers the last 10 business days of recordings.

    NOTE: The SFTP only retains 10 business days. For the historical gap
    (Oct 2025 - present), contact Broward Records at 954-831-4000 for
    a bulk historical data purchase.
    """
    broward_parcels = {
        row[0]: row[1]
        for row in con.execute("""
            SELECT parcel_id, dor_use_code
            FROM commercial_parcels
            WHERE county_code = 16 AND assessment_year = 2025
        """).fetchall()
    }
    if not broward_parcels:
        print("  [Broward] No commercial parcels for county 16 in database.")
        return 0

    from_dt = datetime.strptime(from_date, "%Y-%m-%d")

    print(f"  [Broward] Connecting to SFTP {BROWARD_SFTP_HOST}:{BROWARD_SFTP_PORT}...")
    print(f"  [Broward] NOTE: SFTP retains last 10 business days only.")
    print(f"    For historical gap (Oct 2025 onward) call Broward Records: 954-831-4000")

    try:
        transport = paramiko.Transport((BROWARD_SFTP_HOST, BROWARD_SFTP_PORT))
        transport.connect(username=BROWARD_SFTP_USER, password=BROWARD_SFTP_PASS)
        sftp = paramiko.SFTPClient.from_transport(transport)
    except paramiko.SSHException as e:
        print(f"  [Broward] SFTP connection failed: {e}")
        return 0
    except Exception as e:
        print(f"  [Broward] SFTP error: {e}")
        return 0

    try:
        doc_files = _sftp_list_doc_files(sftp, from_dt)
        if not doc_files:
            print(f"  [Broward] No DOC files found since {from_date} on SFTP.")
            return 0

        print(f"  [Broward] Found {len(doc_files)} DOC file(s) to process.")
        inserted = 0

        for doc_filename in doc_files:
            # Derive corresponding LEGAL filename
            lgl_filename = doc_filename.replace("doc", "lgl")
            date_prefix = doc_filename[:10]

            print(f"    Processing {doc_filename}...")

            # Read DOC file
            doc_path = f"{BROWARD_SFTP_PATH}/{doc_filename}"
            try:
                with sftp.open(doc_path, "r") as f:
                    doc_content = f.read().decode("latin-1", errors="replace")
            except IOError as e:
                print(f"    WARN: Cannot read {doc_filename}: {e}")
                continue

            # Read LEGAL file (for additional parcel IDs on multi-parcel deeds)
            lgl_path = f"{BROWARD_SFTP_PATH}/{lgl_filename}"
            lgl_content = ""
            try:
                with sftp.open(lgl_path, "r") as f:
                    lgl_content = f.read().decode("latin-1", errors="replace")
            except IOError:
                pass  # LEGAL file may not exist if no multi-parcel deeds that day

            legal_parcels = _parse_legal_file(lgl_content) if lgl_content else {}

            records = _parse_doc_file(doc_content, broward_parcels, from_dt)

            for rec in records:
                instrument = rec["instrument"]

                # Collect all parcel IDs: primary from DOC + additional from LEGAL
                parcel_ids = []
                if rec["parcel_id"] and rec["parcel_id"] != "000000000000":
                    parcel_ids.append(rec["parcel_id"])
                parcel_ids.extend(legal_parcels.get(instrument, []))
                parcel_ids = list(dict.fromkeys(parcel_ids))  # dedupe, preserve order

                for pid in parcel_ids:
                    if pid not in broward_parcels:
                        continue
                    dor_use_code = broward_parcels[pid]

                    if insert_deed_sale(
                        con, 16, pid, dor_use_code,
                        rec["rec_dt"].year, rec["rec_dt"].month,
                        rec["sale_price"], rec["or_book"], rec["or_page"],
                        dry_run
                    ):
                        inserted += 1

            print(f"      {len(records)} deed records parsed, {inserted} commercial hits so far")

    finally:
        sftp.close()
        transport.close()

    if not dry_run:
        con.commit()

    print(f"  [Broward] Done: {inserted} new records inserted.")
    return inserted


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def print_summary(con: sqlite3.Connection, from_date: str):
    """Show deed-scraped records added to the sales table."""
    rows = con.execute("""
        SELECT s.county_code, COUNT(*) as n,
               MIN(s.sale_year * 100 + s.sale_month) as earliest,
               MAX(s.sale_year * 100 + s.sale_month) as latest
        FROM sales s
        WHERE s.is_arms_length = 1
          AND s.sale_year >= ?
        GROUP BY s.county_code
    """, (int(from_date[:4]),)).fetchall()

    print("\n  Sales added since cutoff date:")
    for county, n, earliest, latest in rows:
        name = "Miami-Dade" if county == 23 else "Broward"
        e_yr, e_mo = earliest // 100, earliest % 100
        l_yr, l_mo = latest // 100, latest % 100
        print(f"    {name}: {n:,} sales  ({e_yr}-{e_mo:02d} to {l_yr}-{l_mo:02d})")


def main():
    parser = argparse.ArgumentParser(
        description="Scrape deed records to supplement SDF data.")
    parser.add_argument("--county", type=int, choices=[23, 16],
                        help="Only process one county (23=Miami-Dade, 16=Broward)")
    parser.add_argument("--from-date", default=None,
                        help="Start date YYYY-MM-DD (default: auto-detect from DB)")
    parser.add_argument("--parcel-ids", default=None,
                        help="Comma-separated parcel IDs to query (overrides triage filter)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be inserted without writing to DB")
    args = parser.parse_args()

    con = sqlite3.connect(DB_PATH)

    # Determine cutoff date
    if args.from_date:
        from_date = args.from_date
    else:
        from_date = get_sdf_cutoff(con)
        print(f"Auto-detected SDF cutoff: {from_date}")

    parcel_ids = [p.strip() for p in args.parcel_ids.split(",")] if args.parcel_ids else None
    candidates = get_triage_candidates(con, args.county, parcel_ids)

    print(f"Deed records scraper | from: {from_date} | candidates: {len(candidates):,}")
    if args.dry_run:
        print("DRY RUN — no changes will be written.")

    total = 0

    # Miami-Dade
    if args.county in (None, 23):
        print("\nMiami-Dade (Clerk API):")
        total += scrape_miami_dade(con, candidates, from_date, args.dry_run)

    # Broward
    if args.county in (None, 16):
        print("\nBroward (AcclaimWeb):")
        total += scrape_broward(con, from_date, args.dry_run)

    print_summary(con, from_date)
    print(f"\nTotal new records: {total}")

    con.close()


if __name__ == "__main__":
    main()
