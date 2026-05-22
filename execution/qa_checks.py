"""
QA Module — runs before any output is generated.

Three check categories:
1. Data QA — parcel data completeness and plausibility (sq_ft, year_built,
             dor_use_code, just_value bounds, jv/sqft implausibility)
2. Comp QA — comparable sales quality (age, distance, price/sqft spread)
3. Form QA — DR-486 required field presence and folio format

Overall status per parcel:
    PASS  — all required checks pass; ready for output generation
    WARN  — non-blocking issues; human should review before filing
    BLOCK — filing blocked (comp count < 3 AND no income approach,
             OR folio format invalid, OR critical data missing)

Usage:
    python execution/qa_checks.py <parcel_id>
    python execution/qa_checks.py <parcel_id> --full
    python execution/qa_checks.py --batch [--min-class moderate]
    python execution/qa_checks.py --batch --output .tmp/qa_report.csv

Options:
    --full          Run find_comparables + valuation; enables comp QA checks.
    --batch         Check all triage filing candidates (priority/strong/moderate).
    --min-class     Minimum triage class for batch [priority|strong|moderate].
    --output        Write batch results to CSV path.
    --noi           Owner NOI for income approach (single-parcel --full only).
"""

import argparse
import csv
import sqlite3
import statistics
import sys
from datetime import datetime, date
from pathlib import Path
from typing import Optional

DB_PATH = Path(".tmp/parcels.db")
VALUATION_YEAR = 2025

# ---------------------------------------------------------------------------
# jv/sqft plausibility ceilings by use-code family ($/sqft)
# These are generous — they catch obviously broken NAL sq_ft values
# (e.g. 552 sqft on a $13.7M warehouse), not legitimate high-value properties.
# ---------------------------------------------------------------------------
PPSF_CEILINGS: dict[str, float] = {
    "003": 1_000.0,   # multifamily (per sqft of livable area)
    "011": 5_000.0,   # retail (Miami Beach can approach $3k+)
    "012": 4_000.0,   # mixed retail/office
    "017": 3_000.0,   # office
    "018": 3_000.0,   # office
    "019": 3_000.0,   # office
    "030": 3_000.0,   # hotel / lodging
    "039": 3_000.0,   # hotel / lodging variations
    "048": 2_000.0,   # warehouse / industrial (Doral, Hialeah)
}
DEFAULT_PPSF_CEILING = 4_000.0  # fallback for any unlisted use code

MIN_SQ_FT = 500.0
MIN_JUST_VALUE = 500_000.0
MAX_JUST_VALUE = 20_000_000.0

# Comp QA thresholds
COMP_MAX_AGE_MONTHS = 18
COMP_MAX_DISTANCE_MILES = 1.0
COMP_OUTLIER_SD = 2.0

# DR-486 required fields (from parcels table)
DR486_REQUIRED_FIELDS = ["parcel_id", "dor_use_code", "just_value",
                          "situs_addr1", "situs_city", "owner_name"]

# Miami-Dade: 13-digit folio; Broward: 12-digit numeric
FOLIO_LENGTHS = {23: 13, 16: 12}


# ---------------------------------------------------------------------------
# Data QA
# ---------------------------------------------------------------------------

def check_data_qa(parcel_id: str, conn: sqlite3.Connection) -> list[dict]:
    """
    Returns a list of QA findings for data completeness and plausibility.
    Each finding: {check, status, message}
    status: 'pass' | 'warn' | 'block'
    """
    findings = []

    row = conn.execute("""
        SELECT county_code, dor_use_code, just_value, sq_ft, year_built,
               owner_name, situs_addr1, situs_city, situs_zip
        FROM parcels
        WHERE parcel_id = ? AND assessment_year = ?
    """, (parcel_id, VALUATION_YEAR)).fetchone()

    if not row:
        findings.append({
            "check": "parcel_exists",
            "status": "block",
            "message": f"parcel {parcel_id} not found in parcels table for {VALUATION_YEAR}",
        })
        return findings

    county, uc, jv, sq_ft, year_built, owner, addr, city, zip_code = row

    # --- dor_use_code ---
    if not uc or not uc.strip():
        findings.append({"check": "dor_use_code", "status": "block",
                          "message": "dor_use_code missing"})
    else:
        findings.append({"check": "dor_use_code", "status": "pass",
                          "message": f"dor_use_code = {uc}"})

    # --- year_built ---
    if not year_built or str(year_built).strip() in ("", "0"):
        findings.append({"check": "year_built", "status": "warn",
                          "message": "year_built missing — cannot flag new construction"})
    else:
        yb = int(str(year_built).strip())
        if yb >= VALUATION_YEAR:
            findings.append({"check": "year_built", "status": "warn",
                              "message": f"year_built {yb} = assessment year — likely new construction, may be under-assessed; skip or flag separately"})
        else:
            findings.append({"check": "year_built", "status": "pass",
                              "message": f"year_built = {yb}"})

    # --- just_value bounds ---
    if not jv or jv <= 0:
        findings.append({"check": "just_value", "status": "block",
                          "message": "just_value missing or zero"})
    elif jv < MIN_JUST_VALUE:
        findings.append({"check": "just_value", "status": "warn",
                          "message": f"just_value ${jv:,.0f} below ${MIN_JUST_VALUE:,.0f} floor — check commercial filter"})
    elif jv > MAX_JUST_VALUE:
        findings.append({"check": "just_value", "status": "warn",
                          "message": f"just_value ${jv:,.0f} above ${MAX_JUST_VALUE:,.0f} ceiling — outside target market"})
    else:
        findings.append({"check": "just_value", "status": "pass",
                          "message": f"just_value = ${jv:,.0f}"})

    # --- sq_ft plausibility ---
    if not sq_ft or sq_ft <= 0:
        findings.append({"check": "sq_ft", "status": "block",
                          "message": "sq_ft missing or zero — cannot compute price/sqft"})
    elif sq_ft < MIN_SQ_FT:
        findings.append({"check": "sq_ft", "status": "block",
                          "message": f"sq_ft {sq_ft:.0f} < {MIN_SQ_FT:.0f} minimum — NAL TOT_LVG_AREA is not total footprint for this parcel; block output"})
    else:
        ceiling = PPSF_CEILINGS.get(str(uc or "").strip(), DEFAULT_PPSF_CEILING)
        jv_ppsf = jv / sq_ft if sq_ft else 0
        if jv_ppsf > ceiling:
            findings.append({"check": "sq_ft", "status": "block",
                              "message": f"jv/sqft ${jv_ppsf:,.0f} exceeds ${ceiling:,.0f} ceiling for use code {uc} — sq_ft almost certainly wrong (NAL living-area vs total footprint mismatch); block output"})
        else:
            findings.append({"check": "sq_ft", "status": "pass",
                              "message": f"sq_ft = {sq_ft:,.0f}  (${jv_ppsf:,.0f}/sqft, ceiling ${ceiling:,.0f})"})

    return findings


# ---------------------------------------------------------------------------
# Comp QA
# ---------------------------------------------------------------------------

def check_comp_qa(valuation_result: dict) -> list[dict]:
    """
    Validate comparable sales quality. Requires a full valuation result dict
    from valuation_engine.run_full_valuation().
    """
    findings = []
    sc = valuation_result.get("sales_comparison")

    if not sc:
        findings.append({"check": "comp_pool", "status": "warn",
                          "message": "no sales comparison result — comp QA skipped"})
        return findings

    comps = sc.get("comps", [])
    approved = [c for c in comps if not c.is_outlier]
    outliers = [c for c in comps if c.is_outlier]
    approved_count = len(approved)
    has_income = valuation_result.get("income_approach") is not None

    # --- Block rule: < 3 comps and no income approach ---
    if approved_count < 3 and not has_income:
        findings.append({"check": "comp_pool", "status": "block",
                          "message": f"only {approved_count} approved comp(s) and no income approach — block output, mark no-file"})
    elif approved_count < 3:
        findings.append({"check": "comp_pool", "status": "warn",
                          "message": f"only {approved_count} approved comp(s); income approach provides corroboration"})
    else:
        findings.append({"check": "comp_pool", "status": "pass",
                          "message": f"{approved_count} approved comps, {len(outliers)} outlier(s)"})

    # --- Comp age ---
    cutoff_date = date(VALUATION_YEAR, 1, 1)
    stale = []
    for c in approved:
        sale_date = date(c.sale_year, c.sale_month, 1)
        months_old = (cutoff_date.year - sale_date.year) * 12 + (cutoff_date.month - sale_date.month)
        if months_old > COMP_MAX_AGE_MONTHS:
            stale.append((c.parcel_id, months_old))

    if stale:
        stale_ids = ", ".join(f"{pid}({m}mo)" for pid, m in stale[:3])
        status = "warn" if len(stale) < approved_count else "warn"
        findings.append({"check": "comp_age", "status": status,
                          "message": f"{len(stale)} comp(s) older than {COMP_MAX_AGE_MONTHS} months: {stale_ids}"})
    else:
        findings.append({"check": "comp_age", "status": "pass",
                          "message": f"all comps within {COMP_MAX_AGE_MONTHS} months of valuation date"})

    # --- Comp distance ---
    distant = []
    for c in approved:
        if c.distance_miles is not None and c.distance_miles > COMP_MAX_DISTANCE_MILES:
            distant.append((c.parcel_id, c.distance_miles))

    if distant:
        dist_ids = ", ".join(f"{pid}({d:.1f}mi)" for pid, d in distant[:3])
        findings.append({"check": "comp_distance", "status": "warn",
                          "message": f"{len(distant)} comp(s) beyond {COMP_MAX_DISTANCE_MILES} mile: {dist_ids}"})
    else:
        findings.append({"check": "comp_distance", "status": "pass",
                          "message": f"all comps within {COMP_MAX_DISTANCE_MILES} mile"})

    # --- Price/sqft spread (outlier check against use-code median) ---
    prices = [c.price_per_sqft for c in approved]
    if len(prices) >= 2:
        med = statistics.median(prices)
        std = statistics.stdev(prices)
        suspect = [(c.parcel_id, c.price_per_sqft)
                   for c in approved
                   if abs(c.price_per_sqft - med) > COMP_OUTLIER_SD * std]
        if suspect:
            s_ids = ", ".join(f"{pid}(${p:,.0f}/sqft)" for pid, p in suspect[:3])
            findings.append({"check": "comp_spread", "status": "warn",
                              "message": f"{len(suspect)} approved comp(s) > {COMP_OUTLIER_SD} SD from median ${med:,.0f}/sqft: {s_ids} -- flag for human review"})
        else:
            cv = std / med if med > 0 else 0
            findings.append({"check": "comp_spread", "status": "pass",
                              "message": f"median ${med:,.0f}/sqft, CV {cv*100:.1f}%"})

    # --- Outlier comps flagged but not dropped ---
    if outliers:
        out_ids = ", ".join(c.parcel_id for c in outliers[:3])
        findings.append({"check": "comp_outliers", "status": "warn",
                          "message": f"{len(outliers)} outlier comp(s) excluded: {out_ids} — verify exclusion is defensible"})

    # --- Pass used ---
    pass_used = sc.get("pass_used", 0)
    if pass_used >= 4:
        findings.append({"check": "comp_pass", "status": "warn",
                          "message": f"Pass {pass_used} required — comps may need time adjustment; document in memo"})
    elif pass_used:
        findings.append({"check": "comp_pass", "status": "pass",
                          "message": f"comps found at Pass {pass_used}"})

    # --- Upward reassessment risk ---
    # VAB is not bound by our supported value — it can reassess upward.
    # If our reconciled value >= just_value, filing creates net-negative risk for the client.
    reconciled = valuation_result.get("reconciled_value")
    delta_pct = valuation_result.get("delta_vs_assessed_pct")

    # subject is a namedtuple — access .just_value directly
    subject_obj = valuation_result.get("subject")
    just_value = getattr(subject_obj, "just_value", None)

    # Fallback: derive just_value from delta when subject object unavailable
    if reconciled is not None and just_value is None and delta_pct is not None:
        # delta_pct = (jv - reconciled) / jv * 100  →  jv = reconciled / (1 - delta_pct/100)
        denom = 1.0 - delta_pct / 100.0
        if denom > 0:
            just_value = reconciled / denom

    if reconciled is None:
        findings.append({"check": "upward_reassessment_risk", "status": "block",
                          "message": "no reconciled value — cannot assess direction of appeal; block output"})
    elif just_value is not None:
        if reconciled >= just_value:
            findings.append({"check": "upward_reassessment_risk", "status": "block",
                              "message": (
                                  f"reconciled value ${reconciled:,.0f} >= assessed ${just_value:,.0f} — "
                                  "filing could trigger upward reassessment; block output"
                              )})
        elif delta_pct is not None and delta_pct < 10.0:
            findings.append({"check": "upward_reassessment_risk", "status": "block",
                              "message": (
                                  f"delta {delta_pct:.1f}% below 10% filing threshold — "
                                  "savings too thin to justify VAB risk; block output"
                              )})
        elif delta_pct is not None and delta_pct < 15.0:
            margin = just_value - reconciled
            findings.append({"check": "upward_reassessment_risk", "status": "warn",
                              "message": (
                                  f"delta {delta_pct:.1f}% — thin margin (${margin:,.0f}); "
                                  "VAB adjustment of ~5% could eliminate savings; human review before filing"
                              )})
        else:
            findings.append({"check": "upward_reassessment_risk", "status": "pass",
                              "message": (
                                  f"reconciled ${reconciled:,.0f} is {delta_pct:.1f}% below assessed "
                                  f"${just_value:,.0f} — direction safe for filing"
                              )})

    return findings


# ---------------------------------------------------------------------------
# Form QA
# ---------------------------------------------------------------------------

def check_form_qa(parcel_id: str, conn: sqlite3.Connection) -> list[dict]:
    """
    Validate that all DR-486 required fields are present and folio format is correct.
    """
    findings = []

    row = conn.execute("""
        SELECT county_code, dor_use_code, just_value,
               situs_addr1, situs_city, owner_name
        FROM parcels
        WHERE parcel_id = ? AND assessment_year = ?
    """, (parcel_id, VALUATION_YEAR)).fetchone()

    if not row:
        findings.append({"check": "form_parcel_lookup", "status": "block",
                          "message": f"parcel not found — cannot generate DR-486"})
        return findings

    county, uc, jv, addr, city, owner = row
    field_map = {
        "parcel_id": parcel_id,
        "dor_use_code": uc,
        "just_value": jv,
        "situs_addr1": addr,
        "situs_city": city,
        "owner_name": owner,
    }

    # Required field presence
    missing = [f for f, v in field_map.items() if not v or str(v).strip() == ""]
    if missing:
        findings.append({"check": "dr486_required_fields", "status": "block",
                          "message": f"DR-486 required field(s) missing: {', '.join(missing)}"})
    else:
        findings.append({"check": "dr486_required_fields", "status": "pass",
                          "message": "all DR-486 required fields present"})

    # Folio format
    # Miami-Dade: 13-digit numeric.
    # Broward: 12-char, may include letters for condos / platted subdivisions
    #          (e.g., 514213AP0020) — alphanumeric is valid for Broward.
    clean_folio = parcel_id.replace("-", "").replace(" ", "").replace(".", "")
    expected_len = FOLIO_LENGTHS.get(county)
    if county == 23 and not clean_folio.isdigit():
        findings.append({"check": "folio_format", "status": "block",
                          "message": f"Miami-Dade folio '{parcel_id}' must be numeric"})
    elif expected_len and len(clean_folio) != expected_len:
        findings.append({"check": "folio_format", "status": "block",
                          "message": f"folio length {len(clean_folio)} != expected {expected_len} for county {county}"})
    elif not clean_folio.replace(" ", "").isalnum():
        findings.append({"check": "folio_format", "status": "block",
                          "message": f"folio '{parcel_id}' contains unexpected characters"})
    else:
        folio_type = "numeric" if clean_folio.isdigit() else "alphanumeric"
        findings.append({"check": "folio_format", "status": "pass",
                          "message": f"folio format valid ({len(clean_folio)} chars, {folio_type})"})

    return findings


# ---------------------------------------------------------------------------
# Aggregate result
# ---------------------------------------------------------------------------

def _overall_status(all_findings: list[dict]) -> str:
    statuses = {f["status"] for f in all_findings}
    if "block" in statuses:
        return "BLOCK"
    if "warn" in statuses:
        return "WARN"
    return "PASS"


def _block_reasons(all_findings: list[dict]) -> list[str]:
    return [f["message"] for f in all_findings if f["status"] == "block"]


def run_qa(parcel_id: str, conn: sqlite3.Connection,
           valuation_result: Optional[dict] = None) -> dict:
    """
    Run all QA checks for a single parcel. Returns structured result.

    valuation_result: if provided (from valuation_engine.run_full_valuation),
                      enables comp QA checks. Otherwise comp QA is skipped.
    """
    data_findings = check_data_qa(parcel_id, conn)
    comp_findings = check_comp_qa(valuation_result) if valuation_result else []
    form_findings = check_form_qa(parcel_id, conn)

    all_findings = data_findings + comp_findings + form_findings
    status = _overall_status(all_findings)
    blocks = _block_reasons(all_findings)

    return {
        "parcel_id": parcel_id,
        "status": status,
        "block_reasons": blocks,
        "data_qa": data_findings,
        "comp_qa": comp_findings,
        "form_qa": form_findings,
    }


# ---------------------------------------------------------------------------
# Batch mode
# ---------------------------------------------------------------------------

TRIAGE_CLASSES_ORDERED = ["priority", "strong", "moderate", "weak", "no_file"]


def run_batch(conn: sqlite3.Connection, min_class: str = "moderate",
              output_path: str = None) -> list[dict]:
    """
    Run data QA + form QA on all triage filing candidates at or above min_class.
    Comp QA is skipped in batch mode (requires running full valuation per parcel).
    """
    eligible = TRIAGE_CLASSES_ORDERED[:TRIAGE_CLASSES_ORDERED.index(min_class) + 1]

    placeholders = ",".join("?" for _ in eligible)
    rows = conn.execute(f"""
        SELECT parcel_id, county_code, dor_use_code, just_value, sq_ft,
               delta_pct, yoy_jump_pct, triage_class
        FROM triage
        WHERE triage_class IN ({placeholders})
        ORDER BY triage_class ASC, delta_pct DESC
    """, eligible).fetchall()

    print(f"Batch QA: {len(rows):,} parcels at classes {eligible}")

    results = []
    counters = {"PASS": 0, "WARN": 0, "BLOCK": 0}

    for row in rows:
        pid, county, uc, jv, sq_ft, delta, yoy, tclass = row
        qa = run_qa(pid, conn)
        qa["triage_class"] = tclass
        qa["delta_pct"] = delta
        qa["yoy_jump_pct"] = yoy
        results.append(qa)
        counters[qa["status"]] += 1

    print(f"\nResults:")
    for status, n in counters.items():
        print(f"  {status:>5}: {n:>6,}  ({n/len(results)*100:.1f}%)")

    if output_path:
        _write_batch_csv(results, Path(output_path))
        print(f"\nSaved to {output_path}")

    return results


def _write_batch_csv(results: list[dict], path: Path) -> None:
    fieldnames = [
        "parcel_id", "triage_class", "delta_pct", "yoy_jump_pct",
        "status", "block_reasons",
        "data_flags", "form_flags",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in results:
            data_warns = [f["message"] for f in r["data_qa"] if f["status"] != "pass"]
            form_warns = [f["message"] for f in r["form_qa"] if f["status"] != "pass"]
            writer.writerow({
                "parcel_id": r["parcel_id"],
                "triage_class": r.get("triage_class", ""),
                "delta_pct": r.get("delta_pct", ""),
                "yoy_jump_pct": r.get("yoy_jump_pct", ""),
                "status": r["status"],
                "block_reasons": " | ".join(r["block_reasons"]),
                "data_flags": " | ".join(data_warns),
                "form_flags": " | ".join(form_warns),
            })


# ---------------------------------------------------------------------------
# Print helpers
# ---------------------------------------------------------------------------

def print_qa_result(result: dict) -> None:
    pid = result["parcel_id"]
    status = result["status"]
    bar = "=" * 70
    print(f"\n{bar}")
    print(f"QA RESULT: {pid}  [{status}]")
    print(bar)

    for section, label in [("data_qa", "DATA QA"), ("comp_qa", "COMP QA"), ("form_qa", "FORM QA")]:
        findings = result.get(section, [])
        if not findings:
            continue
        print(f"\n  {label}:")
        for f in findings:
            icon = {"pass": "  OK", "warn": "WARN", "block": "BLOK"}.get(f["status"], "    ")
            print(f"    [{icon}] {f['check']}: {f['message']}")

    if result["block_reasons"]:
        print(f"\n  BLOCKED ({len(result['block_reasons'])} reason(s)):")
        for r in result["block_reasons"]:
            print(f"    - {r}")

    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="QA checks before DR-486 form generation."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("parcel_id", nargs="?", help="Single parcel to check")
    group.add_argument("--batch", action="store_true",
                       help="Check all triage filing candidates")

    parser.add_argument("--full", action="store_true",
                        help="Run full valuation (enables comp QA) — single parcel only")
    parser.add_argument("--noi", type=float,
                        help="Owner NOI for income approach (with --full)")
    parser.add_argument("--min-class", default="moderate",
                        choices=["priority", "strong", "moderate"],
                        help="Minimum triage class for --batch (default: moderate)")
    parser.add_argument("--output", help="Output CSV path (--batch only)")

    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"ERROR: database not found at {DB_PATH}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    if args.batch:
        run_batch(conn, min_class=args.min_class, output_path=args.output)
    else:
        valuation_result = None
        if args.full:
            import sys as _sys
            _sys.path.insert(0, str(Path(__file__).parent))
            from valuation_engine import run_full_valuation
            print(f"Running full valuation for {args.parcel_id}...")
            valuation_result = run_full_valuation(args.parcel_id, conn, noi=args.noi)
            if "error" in valuation_result:
                print(f"ERROR: {valuation_result['error']}", file=sys.stderr)
                sys.exit(1)

        result = run_qa(args.parcel_id, conn, valuation_result=valuation_result)
        print_qa_result(result)

        # Exit code reflects block status for use in shell pipelines
        if result["status"] == "BLOCK":
            sys.exit(2)
        elif result["status"] == "WARN":
            sys.exit(1)

    conn.close()


if __name__ == "__main__":
    main()
