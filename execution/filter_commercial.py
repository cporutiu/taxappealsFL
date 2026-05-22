"""
Creates the commercial_parcels view in parcels.db.

Commercial filter:
  - DOR_UC in commercial (003, 010-039), industrial (040-049)
  - just_value between $1M and $20M
  - assessment_year = 2025 (current appeal cycle)

Run after ingest_fl_dor.py.
"""

import sqlite3
from pathlib import Path

DB_PATH = Path(".tmp/parcels.db")

# Official FL DOR use codes for income-producing commercial/industrial properties
# 003: Multi-family 10+ units
# 010-039: Full commercial range (stores, offices, restaurants, hotels, parking, etc.)
# 040-049: Industrial (warehouses=048, light/heavy manufacturing, storage, etc.)
COMMERCIAL_CODES = (
    ["003"]
    + [str(i).zfill(3) for i in range(10, 40)]
    + [str(i).zfill(3) for i in range(40, 50)]
)

MIN_VALUE = 1_000_000
MAX_VALUE = 20_000_000
APPEAL_YEAR = 2025


def main():
    con = sqlite3.connect(DB_PATH)

    codes_sql = ", ".join(f"'{c}'" for c in COMMERCIAL_CODES)

    con.executescript(f"""
        DROP VIEW IF EXISTS commercial_parcels;

        CREATE VIEW commercial_parcels AS
        SELECT *
        FROM parcels
        WHERE assessment_year = {APPEAL_YEAR}
          AND dor_use_code IN ({codes_sql})
          AND just_value >= {MIN_VALUE}
          AND just_value <= {MAX_VALUE};
    """)

    con.commit()

    print("commercial_parcels view created.")
    print("\nRow counts by county and use code category:")

    rows = con.execute("""
        SELECT
            county_code,
            CASE
                WHEN dor_use_code = '003' THEN 'Multi-family 10+'
                WHEN CAST(dor_use_code AS INTEGER) BETWEEN 10 AND 39 THEN 'Commercial'
                WHEN CAST(dor_use_code AS INTEGER) BETWEEN 40 AND 49 THEN 'Industrial'
            END AS category,
            COUNT(*) AS parcels,
            ROUND(MIN(just_value)/1e6, 2) AS min_jv_M,
            ROUND(MAX(just_value)/1e6, 2) AS max_jv_M,
            ROUND(AVG(just_value)/1e6, 2) AS avg_jv_M
        FROM commercial_parcels
        GROUP BY 1, 2
        ORDER BY 1, 2
    """).fetchall()

    print(f"\n{'County':>8} {'Category':<20} {'Parcels':>8} {'Min JV ($M)':>12} {'Max JV ($M)':>12} {'Avg JV ($M)':>12}")
    print("-" * 76)
    for row in rows:
        print(f"{row[0]:>8} {str(row[1]):<20} {row[2]:>8,} {row[3]:>12} {row[4]:>12} {row[5]:>12}")

    total = con.execute("SELECT COUNT(*) FROM commercial_parcels").fetchone()[0]
    print(f"\nTotal commercial_parcels: {total:,}")
    print("Note: original plan estimated 5,000–15,000 for Miami-Dade commercial-only (010-039).")
    print("Actual filter includes industrial (040-049) and multi-family (003), so higher counts are expected.")

    con.close()


if __name__ == "__main__":
    main()
