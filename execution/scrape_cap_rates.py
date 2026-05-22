"""
Cap rate scraper and seeder for FL commercial property types.

Run quarterly to keep cap_rates table current.

Sources:
  1. Seed data — hardcoded South FL market rates (2024-2025 baseline)
  2. caprateindex.com — scraped by property type and market
  3. realtyrates.com  — scraped quarterly averages

Usage:
    python execution/scrape_cap_rates.py          # seed + scrape
    python execution/scrape_cap_rates.py --seed-only
"""

import sqlite3
import argparse
import requests
from pathlib import Path
from datetime import date

DB_PATH = Path(".tmp/parcels.db")
AS_OF = date.today().isoformat()

# South Florida cap rate seed data (2024-2025 market baseline)
# Source: CoStar, CBRE, Cushman & Wakefield South FL reports Q4 2024
# Applied to both Miami-Dade (23) and Broward (16)
SEED_RATES = [
    # (dor_use_code, description, cap_rate)
    ("003", "Multi-family 10+ units",               0.055),
    ("011", "Stores, one story",                    0.070),
    ("012", "Mixed use store/office",               0.068),
    ("013", "Department stores",                    0.075),
    ("014", "Supermarkets",                         0.058),
    ("015", "Regional shopping centers",            0.075),
    ("016", "Community shopping centers",           0.070),
    ("017", "Office buildings, non-prof, 1-story",  0.075),
    ("018", "Office buildings, non-prof, multi",    0.070),
    ("019", "Professional service buildings",       0.072),
    ("020", "Airports/marinas/terminals",           0.085),
    ("021", "Restaurants/cafeterias",               0.060),
    ("022", "Drive-in restaurants",                 0.055),
    ("023", "Financial institutions",               0.068),
    ("024", "Insurance company offices",            0.072),
    ("025", "Repair service shops",                 0.075),
    ("026", "Service stations",                     0.065),
    ("027", "Auto sales/repair",                    0.068),
    ("028", "Parking lots/mobile home parks",       0.060),
    ("029", "Wholesale outlets",                    0.070),
    ("033", "Nightclubs/bars",                      0.080),
    ("034", "Bowling/skating/arenas",               0.082),
    ("038", "Golf courses",                         0.090),
    ("039", "Hotels/motels",                        0.085),
    ("041", "Light manufacturing",                  0.065),
    ("042", "Heavy industrial",                     0.068),
    ("047", "Mineral/phosphate processing",         0.075),
    ("048", "Warehousing/distribution",             0.058),
    ("049", "Open storage/junk yards",              0.080),
]

COUNTY_CODES = [23, 16]  # Miami-Dade, Broward


def seed_cap_rates(con: sqlite3.Connection):
    rows = []
    for county in COUNTY_CODES:
        for uc, desc, rate in SEED_RATES:
            rows.append((county, uc, rate, AS_OF, "seed_2024Q4_SouthFL"))

    con.executemany("""
        INSERT OR REPLACE INTO cap_rates
        (county_code, dor_use_code, cap_rate, as_of_date, source)
        VALUES (?, ?, ?, ?, ?)
    """, rows)
    con.commit()
    print(f"Seeded {len(rows)} cap rate entries ({len(SEED_RATES)} use codes × 2 counties).")


def scrape_caprateindex(con: sqlite3.Connection):
    """
    Scrape caprateindex.com for FL market cap rates.
    Maps their property type labels to our DOR use codes.
    """
    type_map = {
        "multifamily":  [("003", 0)],
        "retail":       [("011", 0), ("015", 0), ("016", 0)],
        "office":       [("017", 0), ("018", 0), ("019", 0)],
        "industrial":   [("041", 0), ("048", 0)],
        "hospitality":  [("039", 0)],
        "self-storage": [("048", 0)],
    }

    headers = {"User-Agent": "Mozilla/5.0 (compatible; research-bot/1.0)"}
    updated = 0

    for prop_type, uc_list in type_map.items():
        try:
            url = f"https://www.caprateindex.com/cap-rate/{prop_type}/florida"
            r = requests.get(url, headers=headers, timeout=15)
            if r.status_code != 200:
                print(f"  caprateindex: {prop_type} — HTTP {r.status_code}, skipping")
                continue

            # Parse the cap rate from the page content
            text = r.text
            rate = _parse_caprateindex(text, prop_type)
            if rate is None:
                print(f"  caprateindex: {prop_type} — could not parse rate, skipping")
                continue

            for uc, _ in uc_list:
                for county in COUNTY_CODES:
                    con.execute("""
                        INSERT OR REPLACE INTO cap_rates
                        (county_code, dor_use_code, cap_rate, as_of_date, source)
                        VALUES (?, ?, ?, ?, ?)
                    """, (county, uc, rate, AS_OF, "caprateindex.com"))
                    updated += 1

            print(f"  caprateindex: {prop_type} FL — {rate*100:.2f}%")

        except requests.RequestException as e:
            print(f"  caprateindex: {prop_type} — request error: {e}")
            continue

    con.commit()
    if updated:
        print(f"  Updated {updated} cap rate entries from caprateindex.com.")
    return updated


def _parse_caprateindex(html: str, prop_type: str) -> float | None:
    """Extract cap rate percentage from caprateindex.com page HTML."""
    import re
    # Look for patterns like "6.5%" or "6.50%" near "cap rate" text
    patterns = [
        r'(\d+\.\d+)\s*%',
        r'"capRate"\s*:\s*"?(\d+\.?\d*)',
        r'cap.rate[^>]*>(\d+\.\d+)',
    ]
    for pattern in patterns:
        matches = re.findall(pattern, html, re.IGNORECASE)
        for m in matches:
            try:
                val = float(m)
                if 2.0 <= val <= 15.0:  # sanity check: realistic cap rate range
                    return val / 100
            except ValueError:
                continue
    return None


def print_summary(con: sqlite3.Connection):
    print("\n  Cap rates in database:")
    rows = con.execute("""
        SELECT dor_use_code, county_code, cap_rate, as_of_date, source
        FROM cap_rates
        WHERE county_code = 23
        ORDER BY dor_use_code
    """).fetchall()
    print(f"  {'Use':>5} {'Cap Rate':>10} {'As Of':>12} {'Source'}")
    print(f"  {'-'*55}")
    for uc, county, rate, as_of, source in rows:
        print(f"  {uc:>5} {rate*100:>9.2f}% {as_of:>12} {source}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed-only", action="store_true")
    args = parser.parse_args()

    con = sqlite3.connect(DB_PATH)

    # Ensure table exists
    con.executescript("""
        CREATE TABLE IF NOT EXISTS cap_rates (
            county_code     INTEGER,
            dor_use_code    TEXT,
            cap_rate        REAL,
            as_of_date      TEXT,
            source          TEXT,
            PRIMARY KEY (county_code, dor_use_code, as_of_date)
        );
    """)

    print("Seeding cap rates...")
    seed_cap_rates(con)

    if not args.seed_only:
        print("\nScraping caprateindex.com...")
        scrape_caprateindex(con)

    print_summary(con)
    con.close()


if __name__ == "__main__":
    main()
