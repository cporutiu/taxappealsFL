"""
Geocodes commercial parcels using the US Census Batch Geocoder (free, no API key).

Scope: commercial_parcels view only (~36K parcels for Miami-Dade + Broward).
Adds lat/lon columns to the parcels table and populates them.

Usage:
    python execution/geocode_parcels.py

Census Geocoder docs: https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.pdf
Input format: ID, Street, City, State, ZIP
Response: lon,lat in MATCHED_COORDS column
Rate limit: none documented; 1,000 records per batch.
"""

import sqlite3
import csv
import io
import time
import requests
from pathlib import Path

DB_PATH = Path(".tmp/parcels.db")
BATCH_SIZE = 1000
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
BENCHMARK = "Public_AR_Current"
STATE = "FL"
SLEEP_BETWEEN_BATCHES = 1.0  # seconds — be a polite API consumer


def add_lat_lon_columns(con: sqlite3.Connection):
    existing = [r[1] for r in con.execute("PRAGMA table_info(parcels)")]
    if "lat" not in existing:
        con.execute("ALTER TABLE parcels ADD COLUMN lat REAL")
    if "lon" not in existing:
        con.execute("ALTER TABLE parcels ADD COLUMN lon REAL")
    con.commit()
    print("lat/lon columns ready.")


def get_commercial_parcels(con: sqlite3.Connection) -> list[tuple]:
    """Pull parcel_id + address for all commercial parcels not yet geocoded."""
    rows = con.execute("""
        SELECT p.parcel_id, p.situs_addr1, p.situs_city, p.situs_zip
        FROM commercial_parcels cp
        JOIN parcels p
            ON cp.parcel_id = p.parcel_id
            AND cp.assessment_year = p.assessment_year
        WHERE p.lat IS NULL
          AND p.situs_addr1 IS NOT NULL
          AND p.situs_addr1 != ''
    """).fetchall()
    return rows


def geocode_batch(batch: list[tuple]) -> dict[str, tuple[float, float]]:
    """
    Send a batch of (parcel_id, addr, city, zip) to Census Geocoder.
    Returns dict of parcel_id -> (lat, lon) for matched results.
    """
    csv_lines = []
    for parcel_id, addr, city, zipcd in batch:
        safe_addr = str(addr or "").replace(",", " ")
        safe_city = str(city or "").replace(",", " ")
        safe_zip = str(zipcd or "")[:10]
        csv_lines.append(f'"{parcel_id}","{safe_addr}","{safe_city}","{STATE}","{safe_zip}"')

    csv_content = "\n".join(csv_lines)

    try:
        response = requests.post(
            CENSUS_URL,
            data={"benchmark": BENCHMARK},
            files={"addressFile": ("addresses.csv", csv_content, "text/csv")},
            timeout=120,
        )
        response.raise_for_status()
    except requests.RequestException as e:
        print(f"    ERROR: Census API request failed: {e}")
        return {}

    results = {}
    reader = csv.reader(io.StringIO(response.text))
    for row in reader:
        if len(row) < 6:
            continue
        parcel_id = row[0].strip().strip('"')
        match_status = row[2].strip()  # "Match" or "No_Match" or "Tie"
        coords_str = row[5].strip() if len(row) > 5 else ""

        if match_status == "Match" and coords_str:
            try:
                # Census returns "longitude,latitude"
                lon_str, lat_str = coords_str.split(",")
                results[parcel_id] = (float(lat_str.strip()), float(lon_str.strip()))
            except (ValueError, AttributeError):
                pass

    return results


def main():
    con = sqlite3.connect(DB_PATH)
    add_lat_lon_columns(con)

    parcels = get_commercial_parcels(con)
    if not parcels:
        print("All commercial parcels already geocoded.")
        con.close()
        return

    total = len(parcels)
    n_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
    print(f"Geocoding {total:,} commercial parcels in {n_batches} batches...")

    matched = 0
    failed = 0

    for i in range(0, total, BATCH_SIZE):
        batch = parcels[i: i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        print(f"  Batch {batch_num}/{n_batches} ({len(batch)} addresses)...", end=" ", flush=True)

        coords = geocode_batch(batch)

        updates = [(lat, lon, pid) for pid, (lat, lon) in coords.items()]
        if updates:
            con.executemany(
                "UPDATE parcels SET lat = ?, lon = ? WHERE parcel_id = ? AND assessment_year = 2025",
                updates,
            )
            con.commit()

        batch_matched = len(coords)
        batch_failed = len(batch) - batch_matched
        matched += batch_matched
        failed += batch_failed
        print(f"matched {batch_matched}/{len(batch)}")

        if i + BATCH_SIZE < total:
            time.sleep(SLEEP_BETWEEN_BATCHES)

    print(f"\nDone. Matched: {matched:,} / {total:,} ({matched/total*100:.1f}%)")
    print(f"Failed/unmatched: {failed:,}")

    # Sanity check
    geocoded = con.execute(
        "SELECT COUNT(*) FROM parcels WHERE lat IS NOT NULL AND assessment_year = 2025"
    ).fetchone()[0]
    print(f"Parcels with coordinates in DB: {geocoded:,}")
    con.close()


if __name__ == "__main__":
    main()
