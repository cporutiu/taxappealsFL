"""
Ingests FL DOR NAL and SDF CSV files into SQLite parcels.db.

Usage:
    python execution/ingest_fl_dor.py

Expects files in .tmp/ (unzipped from Downloads/).
Handles both 2024 (117-col) and 2025 (165-col) NAL schemas via usecols by name.
"""

import sqlite3
import pandas as pd
from pathlib import Path

DB_PATH = Path(".tmp/parcels.db")

# Only the columns we need — handles 2024 vs 2025 NAL schema difference
NAL_COLS = [
    "CO_NO", "PARCEL_ID", "ASMNT_YR", "DOR_UC", "JV", "AV_SD",
    "TOT_LVG_AREA", "ACT_YR_BLT", "LND_SQFOOT", "NO_BULDNG",
    "OWN_NAME", "PHY_ADDR1", "PHY_CITY", "PHY_ZIPCD",
    "NBRHD_CD", "MKT_AR", "JV_CHNG", "JV_CHNG_CD",
]

SDF_COLS = [
    "CO_NO", "PARCEL_ID", "ASMNT_YR", "DOR_UC", "QUAL_CD", "VI_CD",
    "SALE_YR", "SALE_MO", "SALE_PRC", "MULTI_PAR_SAL",
    "OR_BOOK", "OR_PAGE",
]

# Arm's-length qualification codes (official FL DOR Real Property Transfer Codes)
# 01-02: Fully qualified arm's-length
# 03-06: Arm's-length with caveats (property/legal change, multi-parcel, cross-county)
ARMS_LENGTH_CODES = {"01", "02", "03", "04", "05", "06"}
FULLY_QUALIFIED_CODES = {"01", "02"}

NAL_FILES = [
    (".tmp/NAL2024F/2024F/NAL_2024_23Dade_F.csv",    23, 2024),
    (".tmp/NAL2024F/2024F/NAL_2024_16Broward_F.csv",  16, 2024),
    (".tmp/NAL2025F/2025F/NAL_2025_23Dade_F.csv",    23, 2025),
    (".tmp/NAL2025F/2025F/NAL_2025_16Broward_F.csv",  16, 2025),
]

SDF_FILES = [
    (".tmp/SDF2024F/2024F/SDF_2024_23Dade_F.csv",    23, 2024),
    (".tmp/SDF2024F/2024F/SDF_2024_16Broward_F.csv",  16, 2024),
    (".tmp/SDF2025F/2025F/SDF_2025_23Dade_F.csv",    23, 2025),
    (".tmp/SDF2025F/2025F/SDF_2025_16Broward_F.csv",  16, 2025),
]


def get_available_cols(path, wanted):
    header = pd.read_csv(path, nrows=0)
    # Strip quotes from column names (2024 files use quoted headers)
    header.columns = [c.strip('"') for c in header.columns]
    return [c for c in wanted if c in header.columns]


NAL_RENAME = {
    "CO_NO": "county_code",
    "PARCEL_ID": "parcel_id",
    "ASMNT_YR": "assessment_year",
    "DOR_UC": "dor_use_code",
    "JV": "just_value",
    "AV_SD": "assessed_value_school",
    "TOT_LVG_AREA": "sq_ft",
    "ACT_YR_BLT": "year_built",
    "LND_SQFOOT": "land_sqft",
    "NO_BULDNG": "num_buildings",
    "OWN_NAME": "owner_name",
    "PHY_ADDR1": "situs_addr1",
    "PHY_CITY": "situs_city",
    "PHY_ZIPCD": "situs_zip",
    "NBRHD_CD": "neighborhood_code",
    "MKT_AR": "market_area",
    "JV_CHNG": "just_value_change",
    "JV_CHNG_CD": "just_value_change_code",
}

NAL_NUMERIC = ["just_value", "assessed_value_school", "sq_ft", "land_sqft",
               "just_value_change", "num_buildings"]

# SQLite limit: 999 variables. With 18 NAL cols: 999 // 18 = 55. Use 50 to be safe.
SQL_BATCH = 50
CSV_CHUNK = 50_000


def clean_chunk(df, rename, numeric_cols, county, year):
    df.columns = [c.strip('"') for c in df.columns]
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})
    for col in df.columns:
        if df[col].dtype == object:
            df[col] = df[col].str.strip().str.strip('"')
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df["county_code"] = county
    df["assessment_year"] = year
    return df


def load_nal(path, county, year, con):
    print(f"  Loading NAL: {path}")
    available = get_available_cols(path, NAL_COLS)
    missing = set(NAL_COLS) - set(available)
    if missing:
        print(f"    WARNING: columns not found in file: {missing}")

    total = 0
    for chunk in pd.read_csv(path, usecols=available, dtype=str,
                              low_memory=False, chunksize=CSV_CHUNK):
        chunk = clean_chunk(chunk, NAL_RENAME, NAL_NUMERIC, county, year)
        chunk.to_sql("parcels", con, if_exists="append", index=False,
                     method="multi", chunksize=SQL_BATCH)
        total += len(chunk)

    print(f"    Loaded {total:,} rows")


SDF_RENAME = {
    "CO_NO": "county_code",
    "PARCEL_ID": "parcel_id",
    "ASMNT_YR": "assessment_year",
    "DOR_UC": "dor_use_code",
    "QUAL_CD": "qual_code",
    "VI_CD": "vi_code",
    "SALE_YR": "sale_year",
    "SALE_MO": "sale_month",
    "SALE_PRC": "sale_price",
    "MULTI_PAR_SAL": "multi_parcel_sale",
    "OR_BOOK": "or_book",
    "OR_PAGE": "or_page",
}

SDF_NUMERIC = ["sale_price", "sale_year", "sale_month"]

# SQLite limit: 999 variables. With 14 SDF cols: 999 // 14 = 71. Use 50 to be safe.


def load_sdf(path, county, year, con):
    print(f"  Loading SDF: {path}")
    available = get_available_cols(path, SDF_COLS)

    total = 0
    qualified_total = 0
    for chunk in pd.read_csv(path, usecols=available, dtype=str,
                              low_memory=False, chunksize=CSV_CHUNK):
        chunk = clean_chunk(chunk, SDF_RENAME, SDF_NUMERIC, county, year)
        chunk["is_arms_length"] = chunk["qual_code"].isin(ARMS_LENGTH_CODES).astype(int)
        chunk["is_fully_qualified"] = chunk["qual_code"].isin(FULLY_QUALIFIED_CODES).astype(int)
        chunk.to_sql("sales", con, if_exists="append", index=False,
                     method="multi", chunksize=SQL_BATCH)
        total += len(chunk)
        qualified_total += chunk["is_fully_qualified"].sum()

    print(f"    Loaded {total:,} rows ({qualified_total:,} fully qualified arm's-length)")


def create_schema(con):
    con.executescript("""
        DROP TABLE IF EXISTS parcels;
        DROP TABLE IF EXISTS sales;

        CREATE TABLE parcels (
            county_code         INTEGER,
            parcel_id           TEXT,
            assessment_year     INTEGER,
            dor_use_code        TEXT,
            just_value          REAL,
            assessed_value_school REAL,
            sq_ft               REAL,
            year_built          TEXT,
            land_sqft           REAL,
            num_buildings       REAL,
            owner_name          TEXT,
            situs_addr1         TEXT,
            situs_city          TEXT,
            situs_zip           TEXT,
            neighborhood_code   TEXT,
            market_area         TEXT,
            just_value_change   REAL,
            just_value_change_code TEXT,
            PRIMARY KEY (parcel_id, assessment_year)
        );

        CREATE TABLE sales (
            county_code         INTEGER,
            parcel_id           TEXT,
            assessment_year     INTEGER,
            dor_use_code        TEXT,
            qual_code           TEXT,
            vi_code             TEXT,
            sale_year           INTEGER,
            sale_month          INTEGER,
            sale_price          REAL,
            multi_parcel_sale   TEXT,
            or_book             TEXT,
            or_page             TEXT,
            is_arms_length      INTEGER,
            is_fully_qualified  INTEGER
        );
    """)


def main():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)

    print("Creating schema...")
    create_schema(con)

    print("\nLoading NAL files...")
    for path, county, year in NAL_FILES:
        if Path(path).exists():
            load_nal(path, county, year, con)
        else:
            print(f"  MISSING: {path}")

    print("\nLoading SDF files...")
    for path, county, year in SDF_FILES:
        if Path(path).exists():
            load_sdf(path, county, year, con)
        else:
            print(f"  MISSING: {path}")

    print("\nCreating indexes...")
    con.executescript("""
        CREATE INDEX IF NOT EXISTS idx_parcels_county_year ON parcels(county_code, assessment_year);
        CREATE INDEX IF NOT EXISTS idx_parcels_dor_uc ON parcels(dor_use_code);
        CREATE INDEX IF NOT EXISTS idx_parcels_jv ON parcels(just_value);
        CREATE INDEX IF NOT EXISTS idx_sales_parcel ON sales(parcel_id);
        CREATE INDEX IF NOT EXISTS idx_sales_county_year ON sales(county_code, assessment_year);
        CREATE INDEX IF NOT EXISTS idx_sales_qualified ON sales(is_fully_qualified, sale_year, dor_use_code);
    """)

    con.commit()

    print("\nSanity check:")
    for label, sql in [
        ("parcels rows", "SELECT COUNT(*) FROM parcels"),
        ("parcels by county/year", "SELECT county_code, assessment_year, COUNT(*) FROM parcels GROUP BY 1,2 ORDER BY 1,2"),
        ("sales rows", "SELECT COUNT(*) FROM sales"),
        ("sales qualified by county/year", "SELECT county_code, assessment_year, SUM(is_fully_qualified), COUNT(*) FROM sales GROUP BY 1,2 ORDER BY 1,2"),
    ]:
        print(f"\n  {label}:")
        for row in con.execute(sql):
            print(f"    {row}")

    con.close()
    print("\nDone. Database: .tmp/parcels.db")


if __name__ == "__main__":
    main()
