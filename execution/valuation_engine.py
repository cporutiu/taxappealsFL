"""
Valuation engine for FL property tax appeals.

Two entry points:
1. Triage — batch preliminary delta estimate across all 36K commercial parcels.
   Uses county + use_code median price/sqft from arm's-length sales.
   Fast: runs in seconds, no comp search needed.

2. Full valuation — single parcel: calls find_comparables(), adds income
   approach if NOI provided, reconciles both, computes confidence score,
   and checks year-over-year assessment jump.

CLI:
    python execution/valuation_engine.py triage
    python execution/valuation_engine.py triage --output .tmp/triage.csv
    python execution/valuation_engine.py <parcel_id>
    python execution/valuation_engine.py <parcel_id> --noi 120000
"""

import sqlite3
import sys
import csv
import statistics
import argparse
from pathlib import Path

DB_PATH = Path(".tmp/parcels.db")
VALUATION_YEAR = 2025
PRIOR_YEAR = 2024
MAX_SALE_YEAR = 2024

# Confidence thresholds (from directive)
CONF_HIGH_MIN_T1_COMPS = 3
CONF_HIGH_MAX_CV = 0.15       # std dev / median < 15%
CONF_HIGH_MIN_DELTA = 20.0    # delta > 20%
CONF_MED_MIN_T1_COMPS = 2
CONF_MED_MAX_CV = 0.25        # std dev / median < 25%
CONF_MED_MIN_DELTA = 10.0     # delta > 10%

# Triage arm's-length codes
ARMS_LENGTH = {"01", "02", "03", "04", "05", "06"}


# ---------------------------------------------------------------------------
# Schema helpers
# ---------------------------------------------------------------------------

def ensure_cap_rates_table(con: sqlite3.Connection):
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
    con.commit()


def ensure_triage_table(con: sqlite3.Connection):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS triage (
            parcel_id           TEXT,
            county_code         INTEGER,
            assessment_year     INTEGER,
            dor_use_code        TEXT,
            just_value          REAL,
            sq_ft               REAL,
            benchmark_ppsf      REAL,
            estimated_value     REAL,
            delta_pct           REAL,
            yoy_jump_pct        REAL,
            triage_class        TEXT,
            PRIMARY KEY (parcel_id, assessment_year)
        );
    """)
    con.commit()


# ---------------------------------------------------------------------------
# Triage — batch preliminary delta
# ---------------------------------------------------------------------------

def build_benchmarks(con: sqlite3.Connection) -> dict:
    """
    Compute median price/sqft by (county_code, dor_use_code) from arm's-length
    sales within 24 months of Jan 1, 2025. Used for quick triage.
    """
    rows = con.execute(f"""
        SELECT
            p.county_code,
            p.dor_use_code,
            s.sale_price / p.sq_ft AS ppsf
        FROM sales s
        JOIN parcels p
            ON s.parcel_id = p.parcel_id
            AND p.assessment_year = {VALUATION_YEAR}
        WHERE s.qual_code IN ({','.join('?' for _ in ARMS_LENGTH)})
          AND s.sale_year >= 2023
          AND s.sale_year <= {MAX_SALE_YEAR}
          AND p.sq_ft > 0
          AND s.sale_price > 0
        GROUP BY p.county_code, p.dor_use_code, s.parcel_id, s.sale_year, s.sale_month, s.sale_price
    """, list(ARMS_LENGTH)).fetchall()

    # Group by county + use code
    groups: dict[tuple, list[float]] = {}
    for county, uc, ppsf in rows:
        key = (county, uc)
        groups.setdefault(key, []).append(ppsf)

    benchmarks = {}
    for key, values in groups.items():
        if len(values) >= 3:
            benchmarks[key] = statistics.median(values)

    print(f"  Built benchmarks for {len(benchmarks)} county/use-code combinations.")
    return benchmarks


def get_yoy_jumps(con: sqlite3.Connection) -> dict[str, float]:
    """
    Compare 2025 vs 2024 assessed values. Returns parcel_id -> yoy_jump_pct.
    """
    rows = con.execute("""
        SELECT p25.parcel_id,
               (p25.just_value - p24.just_value) / p24.just_value * 100 AS yoy_jump_pct
        FROM parcels p25
        JOIN parcels p24
            ON p25.parcel_id = p24.parcel_id
            AND p24.assessment_year = 2024
        WHERE p25.assessment_year = 2025
          AND p24.just_value > 0
    """).fetchall()
    return {r[0]: round(r[1], 1) for r in rows}


def run_triage(con: sqlite3.Connection, output_path: str = None) -> list[dict]:
    """
    Run preliminary delta triage on all commercial parcels.
    Writes results to triage table and optionally to CSV.
    """
    print("Running triage...")
    ensure_triage_table(con)

    print("  Computing sale benchmarks...")
    benchmarks = build_benchmarks(con)

    print("  Computing year-over-year assessment jumps...")
    yoy = get_yoy_jumps(con)

    print("  Fetching commercial parcels...")
    parcels = con.execute("""
        SELECT parcel_id, county_code, assessment_year, dor_use_code,
               just_value, sq_ft
        FROM commercial_parcels
        WHERE sq_ft > 0 AND just_value > 0
    """).fetchall()

    results = []
    for parcel_id, county, year, uc, jv, sq_ft in parcels:
        benchmark = benchmarks.get((county, uc))
        if not benchmark:
            # Try county-agnostic fallback
            benchmark = benchmarks.get((None, uc))
        if not benchmark:
            continue

        estimated = benchmark * sq_ft
        delta_pct = round((jv - estimated) / jv * 100, 1)
        yoy_jump = yoy.get(parcel_id)

        # Triage classification
        if delta_pct > 20:
            triage_class = "strong"
        elif delta_pct > 10:
            triage_class = "moderate"
        elif delta_pct > 0:
            triage_class = "weak"
        else:
            triage_class = "no_file"

        # Upgrade to "priority" if large YoY jump + over-assessed
        if yoy_jump and yoy_jump > 20 and delta_pct > 10:
            triage_class = "priority"

        results.append({
            "parcel_id": parcel_id,
            "county_code": county,
            "assessment_year": year,
            "dor_use_code": uc,
            "just_value": jv,
            "sq_ft": sq_ft,
            "benchmark_ppsf": round(benchmark, 2),
            "estimated_value": round(estimated, 0),
            "delta_pct": delta_pct,
            "yoy_jump_pct": yoy_jump,
            "triage_class": triage_class,
        })

    # Write to triage table
    con.execute("DELETE FROM triage")
    con.executemany("""
        INSERT OR REPLACE INTO triage VALUES
        (:parcel_id, :county_code, :assessment_year, :dor_use_code,
         :just_value, :sq_ft, :benchmark_ppsf, :estimated_value,
         :delta_pct, :yoy_jump_pct, :triage_class)
    """, results)
    con.commit()

    # Summary
    from collections import Counter
    counts = Counter(r["triage_class"] for r in results)
    print(f"\n  Triage results ({len(results):,} parcels scored):")
    for cls in ["priority", "strong", "moderate", "weak", "no_file"]:
        n = counts.get(cls, 0)
        print(f"    {cls:>10}: {n:>6,}  ({n/len(results)*100:.1f}%)")

    if output_path:
        with open(output_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=results[0].keys())
            writer.writeheader()
            writer.writerows(results)
        print(f"\n  Saved to {output_path}")

    return results


# ---------------------------------------------------------------------------
# Confidence score
# ---------------------------------------------------------------------------

def compute_confidence(comp_result: dict, delta_pct: float,
                        reconciliation: str) -> str:
    """
    High / medium / low based on comp quality, consistency, and delta.
    """
    comps = comp_result.get("comps", [])
    if not comps or delta_pct <= 0:
        return "low"

    tier1_count = sum(1 for c in comps if c.tier == 1 and not c.is_outlier)
    prices = [c.price_per_sqft for c in comps if not c.is_outlier]
    if len(prices) < 2:
        return "low"

    median_p = statistics.median(prices)
    std_p = statistics.stdev(prices)
    cv = std_p / median_p if median_p > 0 else 1.0

    if (tier1_count >= CONF_HIGH_MIN_T1_COMPS
            and cv <= CONF_HIGH_MAX_CV
            and delta_pct >= CONF_HIGH_MIN_DELTA
            and reconciliation != "divergent"):
        return "high"

    if (tier1_count >= CONF_MED_MIN_T1_COMPS
            and cv <= CONF_MED_MAX_CV
            and delta_pct >= CONF_MED_MIN_DELTA):
        return "medium"

    # Income approach confirms weak comp pool — floor at medium when both agree
    if reconciliation == "agreed" and delta_pct >= CONF_MED_MIN_DELTA:
        return "medium"

    return "low"


# ---------------------------------------------------------------------------
# Income approach
# ---------------------------------------------------------------------------

def get_cap_rate(con: sqlite3.Connection, county_code: int,
                 dor_use_code: str) -> tuple[float | None, str | None]:
    """
    Fetch most recent cap rate for this county + use code from cap_rates table.
    Returns (cap_rate, as_of_date) or (None, None) if not found.
    """
    row = con.execute("""
        SELECT cap_rate, as_of_date, source
        FROM cap_rates
        WHERE county_code = ? AND dor_use_code = ?
        ORDER BY as_of_date DESC
        LIMIT 1
    """, (county_code, dor_use_code)).fetchone()

    if row:
        return row[0], row[1]

    # Fallback: any county for this use code
    row = con.execute("""
        SELECT cap_rate, as_of_date
        FROM cap_rates
        WHERE dor_use_code = ?
        ORDER BY as_of_date DESC
        LIMIT 1
    """, (dor_use_code,)).fetchone()

    return (row[0], row[1]) if row else (None, None)


def income_approach(noi: float, cap_rate: float) -> float:
    return round(noi / cap_rate, 0)


# ---------------------------------------------------------------------------
# Full valuation — single parcel
# ---------------------------------------------------------------------------

def run_full_valuation(parcel_id: str, con: sqlite3.Connection,
                       noi: float = None) -> dict:
    """
    Full valuation for a single parcel.
    Returns structured result with all inputs, outputs, and confidence score.
    """
    # Import here to avoid circular dependency if this module is ever split
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from find_comparables import find_comparables, get_subject

    subject = get_subject(parcel_id, con)
    if not subject:
        return {"error": f"parcel {parcel_id} not found"}

    result = {
        "parcel_id": parcel_id,
        "subject": subject,
        "sales_comparison": None,
        "income_approach": None,
        "reconciled_value": None,
        "reconciliation": None,
        "confidence": "low",
        "delta_vs_assessed_pct": None,
        "delta_vs_assessed_dollars": None,
        "yoy_jump_pct": None,
        "approach_used": None,
        "flags": [],
    }

    # --- Year-over-year jump check ---
    yoy_row = con.execute("""
        SELECT p24.just_value
        FROM parcels p24
        WHERE p24.parcel_id = ? AND p24.assessment_year = 2024
    """, (parcel_id,)).fetchone()

    if yoy_row and yoy_row[0] and subject.just_value:
        yoy_jump = (subject.just_value - yoy_row[0]) / yoy_row[0] * 100
        result["yoy_jump_pct"] = round(yoy_jump, 1)
        if yoy_jump > 20:
            result["flags"].append(
                f"YOY_JUMP: assessed value increased {yoy_jump:.1f}% from 2024 — priority case"
            )

    # --- Sales comparison ---
    comp_result = find_comparables(parcel_id, con)
    if comp_result.get("supported_value"):
        result["sales_comparison"] = {
            "supported_value": comp_result["supported_value"],
            "median_ppsf": comp_result["median_price_per_sqft"],
            "std_ppsf": comp_result["std_price_per_sqft"],
            "comp_count": comp_result["approved_count"],
            "outlier_count": comp_result["outlier_count"],
            "pass_used": comp_result["pass_used"],
            "outcome": comp_result["outcome"],
            "comps": comp_result["comps"],
        }

    # --- Income approach (if NOI provided) ---
    if noi is not None:
        cap_rate, cap_as_of = get_cap_rate(con, subject.county_code, subject.dor_use_code)
        if cap_rate:
            inc_value = income_approach(noi, cap_rate)
            result["income_approach"] = {
                "noi": noi,
                "cap_rate": cap_rate,
                "cap_rate_as_of": cap_as_of,
                "supported_value": inc_value,
            }
        else:
            result["flags"].append(
                f"INCOME_APPROACH: no cap rate found for use code {subject.dor_use_code} — skipped"
            )

    # --- Reconciliation ---
    sc_val = result["sales_comparison"]["supported_value"] if result["sales_comparison"] else None
    ia_val = result["income_approach"]["supported_value"] if result["income_approach"] else None
    reconciled = None

    if sc_val and ia_val:
        spread = abs(sc_val - ia_val) / max(sc_val, ia_val)
        if spread <= 0.10:
            reconciled = round((sc_val + ia_val) / 2, 0)
            result["reconciliation"] = "agreed"
            result["approach_used"] = "both"
        else:
            reconciled = sc_val  # default to sales comparison when divergent
            result["reconciliation"] = "divergent"
            result["approach_used"] = "sales_comparison_primary"
            result["flags"].append(
                f"DIVERGENT: sales comparison ${sc_val:,.0f} vs income ${ia_val:,.0f} "
                f"({spread*100:.1f}% apart) - human review required"
            )
    elif sc_val:
        reconciled = sc_val
        result["reconciliation"] = "sales_comparison_only"
        result["approach_used"] = "sales_comparison"
    elif ia_val:
        reconciled = ia_val
        result["reconciliation"] = "income_only"
        result["approach_used"] = "income_approach"
    else:
        result["reconciliation"] = "no_value"
        result["flags"].append("NO_SUPPORTED_VALUE: no comps and no NOI — cannot file")

    result["reconciled_value"] = reconciled

    # --- Delta ---
    if reconciled and subject.just_value:
        delta_pct = round((subject.just_value - reconciled) / subject.just_value * 100, 1)
        delta_dollars = round(subject.just_value - reconciled, 0)
        result["delta_vs_assessed_pct"] = delta_pct
        result["delta_vs_assessed_dollars"] = delta_dollars

        if delta_pct < 0:
            result["flags"].append("UNDER_ASSESSED: market supports higher value — no appeal case")

    # --- Confidence ---
    if result["sales_comparison"] and result["delta_vs_assessed_pct"]:
        fake_comp_result = {"comps": result["sales_comparison"]["comps"]}
        result["confidence"] = compute_confidence(
            fake_comp_result,
            result["delta_vs_assessed_pct"],
            result["reconciliation"],
        )

    return result


# ---------------------------------------------------------------------------
# CLI output
# ---------------------------------------------------------------------------

def print_full_result(r: dict):
    if "error" in r:
        print(f"ERROR: {r['error']}")
        return

    s = r["subject"]
    delta = r.get("delta_vs_assessed_pct")
    delta_d = r.get("delta_vs_assessed_dollars")
    conf = r.get("confidence", "—")

    print(f"\n{'='*70}")
    print(f"VALUATION: {s.situs_addr1}, {s.situs_city} | {s.parcel_id}")
    print(f"  Use Code: {s.dor_use_code} | Sq Ft: {s.sq_ft:,.0f} | Built: {s.year_built}")
    print(f"  Assessed (just value): ${s.just_value:,.0f}")

    if r.get("yoy_jump_pct") is not None:
        yoy = r["yoy_jump_pct"]
        yoy_flag = " *** PRIORITY" if yoy > 20 else ""
        print(f"  YoY assessment jump:   {yoy:+.1f}%{yoy_flag}")

    print(f"{'='*70}")

    sc = r.get("sales_comparison")
    ia = r.get("income_approach")

    if sc:
        print(f"\n  Sales Comparison Approach:")
        print(f"    Supported value:  ${sc['supported_value']:,.0f}")
        print(f"    Median $/sqft:    ${sc['median_ppsf']:,.2f}  (std dev: ${sc['std_ppsf']:,.2f})")
        print(f"    CV:               {sc['std_ppsf']/sc['median_ppsf']*100:.1f}%  (<15% = tight, >25% = wide)")
        print(f"    Comps:            {sc['comp_count']} approved, {sc['outlier_count']} outliers | pass {sc['pass_used']}")

    if ia:
        print(f"\n  Income Approach:")
        print(f"    NOI:              ${ia['noi']:,.0f}")
        print(f"    Cap Rate:         {ia['cap_rate']*100:.2f}%  (as of {ia['cap_rate_as_of']})")
        print(f"    Supported value:  ${ia['supported_value']:,.0f}")

    print(f"\n  Reconciliation: {r['reconciliation']} | Approach: {r['approach_used']}")
    if r["reconciled_value"]:
        print(f"  Reconciled value: ${r['reconciled_value']:,.0f}")

    if delta is not None:
        if delta > 20:
            label = "OVER-ASSESSED *** STRONG CASE"
        elif delta > 10:
            label = "OVER-ASSESSED * MODERATE"
        elif delta > 0:
            label = "OVER-ASSESSED — WEAK"
        else:
            label = "UNDER-ASSESSED — no case"
        print(f"\n  Delta:      {delta:+.1f}%  (${delta_d:+,.0f})  — {label}")
        print(f"  Confidence: {conf.upper()}")

    if r.get("flags"):
        print(f"\n  Flags:")
        for flag in r["flags"]:
            print(f"    [!] {flag}")
    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Valuation engine for FL tax appeals")
    parser.add_argument("command", help="'triage' or a parcel_id")
    parser.add_argument("--noi", type=float, default=None, help="Net Operating Income (income approach)")
    parser.add_argument("--output", type=str, default=None, help="CSV output path for triage")
    args = parser.parse_args()

    con = sqlite3.connect(DB_PATH)
    ensure_cap_rates_table(con)

    if args.command == "triage":
        run_triage(con, output_path=args.output)
    else:
        result = run_full_valuation(args.command, con, noi=args.noi)
        print_full_result(result)

    con.close()


if __name__ == "__main__":
    main()
