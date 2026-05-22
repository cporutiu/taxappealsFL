"""
Comparable finder for FL property tax appeals.

Usage:
    python execution/find_comparables.py <parcel_id>
    python execution/find_comparables.py "0101010401070"

Returns the best comparable sales for the subject property using a 5-pass
multi-pass loop. Stops when >= 3 approved comps are found.

Proximity: uses haversine distance when lat/lon available (92%+ of commercial
parcels geocoded via Census Batch Geocoder). Falls back to zip-code proxy for
the ~8% of parcels without coordinates.

Pass radius thresholds:
  Pass 1: <= 0.5 miles  (or same zip fallback)
  Pass 2: <= 2.0 miles  (or same zip fallback)
  Pass 3: full county   (no radius limit)
  Pass 4: all counties  (no radius limit, includes adjacent county)

Valuation date: Jan 1, 2025 (FL assessment date for 2025 appeal cycle).
"""

import sqlite3
import sys
import math
import statistics
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

DB_PATH = Path(".tmp/parcels.db")
VALUATION_YEAR = 2025     # assessment year being appealed
MAX_SALE_YEAR = 2024      # exclude sales after valuation date (Jan 1, 2025)
MIN_COMP_COUNT = 3
OUTLIER_SD = 2.0          # flag comps > 2 SD from median price/sqft

# Fully qualified arm's-length codes
FULLY_QUALIFIED = {"01", "02"}
CONDITIONAL_QUALIFIED = {"03", "04", "05", "06"}
ARMS_LENGTH = FULLY_QUALIFIED | CONDITIONAL_QUALIFIED

# DOR use code clusters for "same category" scoring
COMMERCIAL_CLUSTER = {"003"} | {str(i).zfill(3) for i in range(10, 40)}
INDUSTRIAL_CLUSTER = {str(i).zfill(3) for i in range(40, 50)}


def _cluster(dor_uc: str) -> str:
    if dor_uc in COMMERCIAL_CLUSTER:
        return "commercial"
    if dor_uc in INDUSTRIAL_CLUSTER:
        return "industrial"
    return "other"


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in miles between two WGS84 points."""
    R = 3958.8  # Earth radius in miles
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


@dataclass
class Subject:
    parcel_id: str
    county_code: int
    dor_use_code: str
    just_value: float
    assessed_value_school: float
    sq_ft: float
    situs_zip: str
    situs_addr1: str
    situs_city: str
    year_built: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


@dataclass
class Comp:
    parcel_id: str
    county_code: int
    dor_use_code: str
    sq_ft: float
    sale_year: int
    sale_month: int
    sale_price: float
    price_per_sqft: float
    qual_code: str
    situs_addr1: str
    situs_city: str
    situs_zip: str
    lat: Optional[float] = None
    lon: Optional[float] = None
    distance_miles: Optional[float] = None
    pass_used: int = 0
    per_comp_score: float = 0.0
    tier: int = 2
    is_outlier: bool = False
    adjustments_applied: list = field(default_factory=list)
    distance_proxy: str = ""


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_subject(parcel_id: str, con: sqlite3.Connection) -> Optional[Subject]:
    row = con.execute("""
        SELECT county_code, dor_use_code, just_value, assessed_value_school,
               sq_ft, situs_zip, situs_addr1, situs_city, year_built, lat, lon
        FROM parcels
        WHERE parcel_id = ? AND assessment_year = ?
    """, (parcel_id, VALUATION_YEAR)).fetchone()

    if not row:
        return None

    if not row[4] or row[4] == 0:
        print(f"WARNING: subject sq_ft is missing or zero — cannot compute price/sqft")
        return None

    return Subject(
        parcel_id=parcel_id,
        county_code=row[0],
        dor_use_code=row[1],
        just_value=row[2],
        assessed_value_school=row[3],
        sq_ft=row[4],
        situs_zip=str(row[5] or "").strip(),
        situs_addr1=str(row[6] or "").strip(),
        situs_city=str(row[7] or "").strip(),
        year_built=row[8],
        lat=row[9],
        lon=row[10],
    )


# Degrees per mile approximations at Miami's latitude (~25.8°)
_DEG_LAT_PER_MILE = 1 / 69.0
_DEG_LON_PER_MILE = 1 / (69.0 * math.cos(math.radians(25.8)))

PASS_RADIUS_MILES = {1: 0.5, 2: 2.0}  # Pass 3/4 have no radius limit


def _build_geo_filter(pass_num: int, subject: Subject) -> tuple[str, list]:
    """
    Returns (WHERE clause fragment, params) for geographic filter.
    Uses bounding box pre-filter when lat/lon available, zip fallback otherwise.
    Pass 3/4 filter by county or skip entirely.
    """
    radius = PASS_RADIUS_MILES.get(pass_num)

    if radius is not None:
        # Pass 1 or 2: tight radius
        if subject.lat and subject.lon:
            dlat = radius * _DEG_LAT_PER_MILE
            dlon = radius * _DEG_LON_PER_MILE
            clause = (
                "AND p.county_code = ? "
                "AND p.lat BETWEEN ? AND ? "
                "AND p.lon BETWEEN ? AND ? "
                "AND p.lat IS NOT NULL"
            )
            params = [
                subject.county_code,
                subject.lat - dlat, subject.lat + dlat,
                subject.lon - dlon, subject.lon + dlon,
            ]
        else:
            # Fallback to zip
            clause = "AND p.situs_zip = ? AND p.county_code = ?"
            params = [subject.situs_zip, subject.county_code]
    elif pass_num == 3:
        clause = "AND p.county_code = ?"
        params = [subject.county_code]
    else:
        # Pass 4: all counties (adjacent included)
        clause = ""
        params = []

    return clause, params


def query_comps(subject: Subject, con: sqlite3.Connection,
                months: int, size_pct: float, geo: str, pass_num: int) -> list[Comp]:
    min_sale_year = MAX_SALE_YEAR - (months // 12) + 1
    size_lo = subject.sq_ft * (1 - size_pct)
    size_hi = subject.sq_ft * (1 + size_pct)

    geo_clause, geo_params = _build_geo_filter(pass_num, subject)

    # Dedup on (parcel_id, sale_year, sale_month, sale_price) — same sale appears
    # in both 2024 and 2025 SDF files since FL DOR includes prior-year sales in
    # each final roll. GROUP BY picks one representative row per transaction.
    sql = f"""
        SELECT
            s.parcel_id,
            p.county_code,
            p.dor_use_code,
            p.sq_ft,
            s.sale_year,
            s.sale_month,
            s.sale_price,
            MIN(s.qual_code) AS qual_code,
            p.situs_addr1,
            p.situs_city,
            p.situs_zip,
            p.lat,
            p.lon
        FROM sales s
        JOIN parcels p
            ON s.parcel_id = p.parcel_id
            AND p.assessment_year = {VALUATION_YEAR}
        WHERE s.qual_code IN ({','.join('?' for _ in ARMS_LENGTH)})
          AND s.sale_year >= ?
          AND s.sale_year <= {MAX_SALE_YEAR}
          AND p.dor_use_code = ?
          AND p.sq_ft >= ?
          AND p.sq_ft <= ?
          AND p.sq_ft > 0
          AND s.sale_price > 0
          AND s.parcel_id != ?
          {geo_clause}
        GROUP BY s.parcel_id, s.sale_year, s.sale_month, s.sale_price
    """

    params = list(ARMS_LENGTH) + [min_sale_year, subject.dor_use_code,
                                   size_lo, size_hi, subject.parcel_id] + geo_params

    rows = con.execute(sql, params).fetchall()
    radius = PASS_RADIUS_MILES.get(pass_num)

    comps = []
    for r in rows:
        sq_ft = r[3]
        if not sq_ft or sq_ft == 0:
            continue

        comp_lat, comp_lon = r[11], r[12]

        # Exact haversine filter for Pass 1/2 when both subject and comp have coords
        distance_miles = None
        if radius is not None and subject.lat and subject.lon and comp_lat and comp_lon:
            distance_miles = haversine_miles(subject.lat, subject.lon, comp_lat, comp_lon)
            if distance_miles > radius:
                continue  # outside radius — skip

        price_per_sqft = r[6] / sq_ft
        comps.append(Comp(
            parcel_id=r[0],
            county_code=r[1],
            dor_use_code=r[2],
            sq_ft=sq_ft,
            sale_year=r[4],
            sale_month=r[5],
            sale_price=r[6],
            price_per_sqft=price_per_sqft,
            qual_code=r[7],
            situs_addr1=str(r[8] or ""),
            situs_city=str(r[9] or ""),
            situs_zip=str(r[10] or ""),
            lat=comp_lat,
            lon=comp_lon,
            distance_miles=distance_miles,
        ))
    return comps


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def _recency_score(comp: Comp) -> float:
    months_ago = (VALUATION_YEAR - comp.sale_year) * 12 + (1 - (comp.sale_month or 1))
    if months_ago <= 12:
        return 1.0
    if months_ago <= 24:
        return 0.7
    return 0.4


def _size_score(comp: Comp, subject: Subject) -> float:
    ratio = abs(comp.sq_ft - subject.sq_ft) / subject.sq_ft
    if ratio <= 0.20:
        return 1.0
    if ratio <= 0.40:
        return 0.7
    return 0.4


def _proximity_score(comp: Comp, subject: Subject) -> float:
    """Use haversine distance when available, fall back to zip proxy."""
    if comp.distance_miles is not None:
        if comp.distance_miles <= 0.5:
            return 1.0
        if comp.distance_miles <= 2.0:
            return 0.7
        if comp.distance_miles <= 5.0:
            return 0.5
        return 0.3
    # Fallback: zip-based proxy
    if comp.situs_zip == subject.situs_zip:
        return 1.0
    if comp.county_code == subject.county_code:
        return 0.5
    return 0.2


def _arms_length_score(comp: Comp) -> float:
    if comp.qual_code in FULLY_QUALIFIED:
        return 1.0
    return 0.7


def score_comp(comp: Comp, subject: Subject, pass_num: int) -> Comp:
    type_score = 1.0  # always exact match in current query (dor_use_code = ?)
    recency = _recency_score(comp)
    size = _size_score(comp, subject)
    proximity = _proximity_score(comp, subject)
    arms_length = _arms_length_score(comp)

    comp.per_comp_score = round(
        (type_score + recency + size + proximity + arms_length) / 5, 3
    )
    comp.tier = 1 if comp.per_comp_score >= 0.75 else 2
    comp.pass_used = pass_num

    # Set distance label
    if comp.distance_miles is not None:
        comp.distance_proxy = f"{comp.distance_miles:.2f} mi"
    elif comp.situs_zip == subject.situs_zip:
        comp.distance_proxy = "same_zip"
    elif comp.county_code == subject.county_code:
        comp.distance_proxy = "same_county"
    else:
        comp.distance_proxy = "adjacent_county"

    return comp


# ---------------------------------------------------------------------------
# Outlier detection
# ---------------------------------------------------------------------------

def detect_outliers(comps: list[Comp]) -> list[Comp]:
    if len(comps) < 3:
        return comps
    prices = [c.price_per_sqft for c in comps]
    mean = statistics.mean(prices)
    sd = statistics.stdev(prices)
    for c in comps:
        if abs(c.price_per_sqft - mean) > OUTLIER_SD * sd:
            c.is_outlier = True
            c.adjustments_applied.append(
                f"OUTLIER: ${c.price_per_sqft:.0f}/sqft is >{OUTLIER_SD:.0f} SD from mean ${mean:.0f} — flagged for review"
            )
    return comps


# ---------------------------------------------------------------------------
# Size gradient adjustment
# ---------------------------------------------------------------------------

def apply_size_gradient(comps: list[Comp], subject: Subject) -> list[Comp]:
    """
    If subject sq_ft falls outside the range of comp sq_ft values, apply a
    size gradient correction based on the linear trend in the comp pool.
    Price/sqft decreases as size increases (economies of scale).
    """
    non_outliers = [c for c in comps if not c.is_outlier]
    if len(non_outliers) < 3:
        return comps

    sq_fts = [c.sq_ft for c in non_outliers]
    comp_min = min(sq_fts)
    comp_max = max(sq_fts)

    if comp_min <= subject.sq_ft <= comp_max:
        return comps  # subject within range, no adjustment needed

    # Simple linear regression: price_per_sqft ~ sq_ft
    n = len(non_outliers)
    x = [c.sq_ft for c in non_outliers]
    y = [c.price_per_sqft for c in non_outliers]
    x_mean = sum(x) / n
    y_mean = sum(y) / n
    numerator = sum((xi - x_mean) * (yi - y_mean) for xi, yi in zip(x, y))
    denominator = sum((xi - x_mean) ** 2 for xi in x)

    if denominator == 0:
        return comps

    slope = numerator / denominator
    if slope == 0:
        return comps

    delta = subject.sq_ft - x_mean
    for c in comps:
        if not c.is_outlier:
            adjustment = slope * (subject.sq_ft - c.sq_ft)
            original = c.price_per_sqft
            c.price_per_sqft = round(c.price_per_sqft + adjustment, 2)
            c.adjustments_applied.append(
                f"SIZE_GRADIENT: adjusted ${original:.0f} → ${c.price_per_sqft:.0f}/sqft "
                f"(slope={slope:.4f}, subject {subject.sq_ft:.0f} sqft outside comp range "
                f"{comp_min:.0f}–{comp_max:.0f} sqft)"
            )

    return comps


# ---------------------------------------------------------------------------
# Main finder
# ---------------------------------------------------------------------------

PASSES = [
    dict(pass_num=1, months=12, size_pct=0.20, geo="zip"),
    dict(pass_num=2, months=24, size_pct=0.40, geo="zip"),
    dict(pass_num=3, months=24, size_pct=0.40, geo="county"),
    dict(pass_num=4, months=36, size_pct=0.40, geo="all"),
]


def find_comparables(parcel_id: str, con: sqlite3.Connection,
                     min_comps: int = MIN_COMP_COUNT) -> dict:
    subject = get_subject(parcel_id, con)
    if not subject:
        return {"error": f"parcel {parcel_id} not found in {VALUATION_YEAR} assessment roll"}

    has_gis = subject.lat is not None
    result = {
        "subject": subject,
        "comps": [],
        "pass_used": None,
        "outcome": "no_comps",
        "approved_count": 0,
        "outlier_count": 0,
        "median_price_per_sqft": None,
        "std_price_per_sqft": None,
        "supported_value": None,
        "delta_vs_assessed_pct": None,
        "proximity_mode": "haversine" if has_gis else "zip_fallback",
    }

    for p in PASSES:
        comps = query_comps(subject, con,
                            months=p["months"], size_pct=p["size_pct"],
                            geo=p["geo"], pass_num=p["pass_num"])
        if not comps:
            continue

        comps = detect_outliers(comps)
        comps = apply_size_gradient(comps, subject)
        comps = [score_comp(c, subject, p["pass_num"]) for c in comps]

        # Note if Pass 4 (time adjustment needed)
        if p["pass_num"] == 4:
            for c in comps:
                if not any("TIME_ADJUSTMENT" in a for a in c.adjustments_applied):
                    c.adjustments_applied.append(
                        "TIME_ADJUSTMENT_NEEDED: sale > 24 months ago — apply quarterly market rate before hearing"
                    )

        approved = [c for c in comps if not c.is_outlier]
        if len(approved) >= min_comps:
            # Sort: tier 1 first, then by score descending
            approved_sorted = sorted(approved, key=lambda c: (-c.tier, -c.per_comp_score))
            top_comps = approved_sorted[:10]

            prices = [c.price_per_sqft for c in top_comps]
            median_ppsf = round(statistics.median(prices), 2)
            std_ppsf = round(statistics.stdev(prices), 2) if len(prices) > 1 else 0.0
            supported_value = round(median_ppsf * subject.sq_ft, 0)
            delta_pct = round(
                (subject.just_value - supported_value) / subject.just_value * 100, 1
            ) if subject.just_value else None

            result.update({
                "comps": top_comps,
                "pass_used": p["pass_num"],
                "outcome": f"pass_{p['pass_num']}",
                "approved_count": len(approved),
                "outlier_count": sum(1 for c in comps if c.is_outlier),
                "median_price_per_sqft": median_ppsf,
                "std_price_per_sqft": std_ppsf,
                "supported_value": supported_value,
                "delta_vs_assessed_pct": delta_pct,
            })
            return result

    # Pass 5 — no comps
    result["outcome"] = "no_comps_income_approach_required"
    return result


# ---------------------------------------------------------------------------
# CLI output
# ---------------------------------------------------------------------------

def print_result(r: dict):
    if "error" in r:
        print(f"ERROR: {r['error']}")
        return

    s = r["subject"]
    print(f"\n{'='*70}")
    print(f"SUBJECT: {s.situs_addr1}, {s.situs_city} | Parcel: {s.parcel_id}")
    print(f"  Use Code: {s.dor_use_code} | Sq Ft: {s.sq_ft:,.0f} | Year Built: {s.year_built}")
    print(f"  Just Value (assessed): ${s.just_value:,.0f}")
    print(f"  Outcome: {r['outcome']} | Pass used: {r['pass_used']} | Proximity: {r.get('proximity_mode','?')}")
    print(f"{'='*70}")

    if not r["comps"]:
        print("  No comps found — income approach required.")
        return

    print(f"\n  Median price/sqft: ${r['median_price_per_sqft']:,.2f}")
    print(f"  Std dev price/sqft: ${r['std_price_per_sqft']:,.2f}")
    print(f"  Supported value:    ${r['supported_value']:,.0f}")
    if r["delta_vs_assessed_pct"] is not None:
        delta = r["delta_vs_assessed_pct"]
        if delta > 20:
            flag = "OVER-ASSESSED *** STRONG CASE"
        elif delta > 10:
            flag = "OVER-ASSESSED * MODERATE"
        elif delta > 0:
            flag = "OVER-ASSESSED — WEAK (<10%, check fee economics)"
        else:
            flag = "UNDER-ASSESSED — no case (market supports higher value)"
        print(f"  Delta vs assessed:  {delta:.1f}% — {flag}")

    print(f"\n  Approved comps: {r['approved_count']} | Outliers flagged: {r['outlier_count']}")
    print(f"\n  {'#':>2}  {'Address':<35} {'Use':>5} {'SqFt':>8} {'Sale':>8} "
          f"{'$/sqft':>8} {'Score':>6} {'Tier':>5} {'Geo':>15}")
    print(f"  {'-'*100}")

    for i, c in enumerate(r["comps"], 1):
        outlier_flag = " ⚠" if c.is_outlier else ""
        addr = f"{c.situs_addr1[:33]}"
        sale = f"{c.sale_year}/{c.sale_month:02d}"
        print(f"  {i:>2}  {addr:<35} {c.dor_use_code:>5} {c.sq_ft:>8,.0f} {sale:>8} "
              f"${c.price_per_sqft:>7,.2f} {c.per_comp_score:>6.3f} {'T'+str(c.tier):>5} "
              f"{c.distance_proxy:>15}{outlier_flag}")
        for adj in c.adjustments_applied:
            print(f"       → {adj}")

    print()


def main():
    if len(sys.argv) < 2:
        print("Usage: python execution/find_comparables.py <parcel_id>")
        print("Example: python execution/find_comparables.py 0101010401070")
        sys.exit(1)

    parcel_id = sys.argv[1]
    con = sqlite3.connect(DB_PATH)
    result = find_comparables(parcel_id, con)
    print_result(result)
    con.close()


if __name__ == "__main__":
    main()
