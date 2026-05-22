# Directive — Property Tax Appeal Pipeline

## Purpose

Automate the end-to-end process of identifying over-assessed commercial properties in Miami-Dade and Broward counties (FL), building the evidence case, generating the appeal forms, and tracking outcomes.

The fundamental argument in every appeal: the county assessed the property at $X, but market evidence supports $Y where Y < X. This directive defines how to produce that evidence reliably.

---

## Inputs

| Input | Source | Format |
|---|---|---|
| NAL file (2025) | FL DOR via PTOTechnology@floridarevenue.com | CSV |
| SDF file (2025) | FL DOR via PTOTechnology@floridarevenue.com | CSV |
| NAL file (2024) | FL DOR — pending | CSV |
| SDF file (2024) | FL DOR — pending | CSV |
| County GIS shapefiles | Miami-Dade + Broward GIS portals | Shapefile / GeoJSON |
| Owner NOI | Provided by property owner | Manual input |
| Cap rates | caprateindex.com, realtyrates.com | Scraped quarterly |

All raw files go in `.tmp/`. Database lives at `.tmp/parcels.db`.

---

## Pipeline Steps

Run steps in order. Each step has a QA gate — do not proceed past a gate until it passes.

### Step 1 — Data Ingestion

**Scripts:** `execution/ingest_fl_dor.py`, `execution/filter_commercial.py`

1. Parse NAL CSV → `parcels` table (parcel_id, county_code, dor_use_code, just_value, assessed_value_school, sq_ft, year_built, acreage, owner_name, situs_address, lat, lon)
2. Parse SDF CSV → `sales` table (parcel_id, sale_date, sale_price, sale_type_code — arm's-length only)
3. Geocode addresses → populate lat/lon in `parcels` from county GIS shapefiles
4. Filter commercial parcels: dor_use_code 10–39 AND just_value $1M–$20M → `commercial_parcels` view

**QA gate:** expect 5,000–15,000 results in `commercial_parcels` for Miami-Dade. Flag if outside this range.

---

### Step 2 — Triage (Delta Filter)

**Script:** `execution/valuation_engine.py` (preliminary pass)

For each parcel in `commercial_parcels`, compute a rough delta using median price/sqft from same use code county-wide:

- Delta < 10% → mark `no_file`, skip
- Delta 10–20% → mark `moderate`, proceed with caution
- Delta > 20% → mark `strong`, prioritize

This cuts the working set before running the expensive comparable finder.

---

### Step 3 — Comparable Finder

**Script:** `execution/find_comparables.py`

Input: a subject parcel_id. Run multi-pass loop — stop when comp count ≥ 3:

| Pass | Use Code | Recency | Size | Radius |
|---|---|---|---|---|
| 1 (tight) | Exact match | 12 months | ±20% | 0.5 miles |
| 2 (standard) | Exact match | 24 months | ±40% | 2 miles |
| 3 (wide geo) | Exact match | 24 months | ±40% | Full county |
| 4 (wide time) | Exact match | 36 months | ±40% | Full county + adjacent |
| 5 (no comps) | — | — | — | Return empty → income approach only |

**Per-comp scoring** (each criterion: strong / weak):
- Type: exact use code = strong; same cluster = weak
- Recency: ≤ 12 months = strong; 12–24 months = weak
- Size: ±20% = strong; ±40% = weak
- Proximity: ≤ 0.5 miles = strong; 0.5–2 miles = weak
- Arm's-length: confirmed = strong; unverified = weak

**Edge case handling:**
- Mixed use (secondary use > 25% sq ft): blend price/sqft by use code weight
- Size band straddle: apply size gradient correction derived from comp pool; document adjustment in output
- Outlier comps (> 2 SD from use-code median): flag for human review; never silently drop
- Pass 4 used: apply time adjustment (% market change per quarter from broader market data)

Output per comp: sale_price, price_per_sqft, distance, sale_date, pass_used, per_comp_score, adjustments_applied.

**QA gate:** manually verify comp results for 3 known Miami-Dade properties against county portal. Verify Pass 1 fires for well-traded types; Pass 4 fires for niche types (self-storage, car wash).

---

### Step 4 — Supplement with Deed Records

**Script:** `execution/scrape_deed_records.py`

SDF lags ~30 days. Scrape deed records for recent sales not yet in SDF:
- Miami-Dade: publicrecords.netronline.com
- Broward: broward.org/RecordsTaxesTreasury/Records

Append to `sales` table, deduped by parcel_id + sale_date. Re-run `find_comparables.py` after appending.

---

### Step 5 — Valuation Engine

**Script:** `execution/valuation_engine.py`

**Sales Comparison:**
- Compute median price/sqft from approved comps (after outlier removal)
- Supported value = median price/sqft × subject sq ft
- Comp pool consistency = standard deviation of price/sqft across comps

**Income Approach** (when NOI provided or Pass 5 reached):
- Supported value = owner NOI / market cap rate from `cap_rates` table
- Cap rate sourced by county + dor_use_code + as_of_date

**Reconciliation:**
- Both approaches within 10% → average → high confidence
- Diverge > 10% → flag for human review

**Confidence score:**
- High: 3+ tier-1 comps, std dev < 15% of median, delta > 20%
- Medium: 2 tier-1 comps or std dev 15–25%, delta 10–20%
- Low / no-file: < 2 good comps, std dev > 25%, or delta < 10%

**Year-over-year jump check** (when 2024 NAL available):
- Compare 2024 vs 2025 assessed values
- If jump > 20% with no comp support → flag as strongest case type

---

### Step 6 — QA Module

**Script:** `execution/qa_checks.py`

Run before any output is generated:

- **Data QA:** flag parcels missing sq_ft, year_built, or dor_use_code; flag just_value outside $500K–$20M; flag sq_ft < 500 OR jv/sqft above use-code ceiling (NAL TOT_LVG_AREA mismatch)
- **Comp QA:** flag comps > 18 months old, distance > 1 mile, price/sqft > 2 SD from approved pool median; flag pass 4 comps as needing time adjustment
- **Form QA:** check all required DR-486 fields populated; check folio format (Miami-Dade: 13-digit numeric; Broward: 12-char, alphanumeric OK for condos/plats)
- **Block rule:** if approved comp count < 3 AND income approach not available → block output, mark no-file
- **Upward reassessment risk check:** VAB is not bound by our supported value — it can reassess upward. Before generating any output, confirm reconciled value < just_value AND delta ≥ 10%. See thresholds below.

**jv/sqft ceilings by use code** (generous — catch broken NAL sq_ft, not premium markets):

| Use Code | Type | Ceiling |
|---|---|---|
| 003 | Multifamily | $1,000/sqft |
| 011 | Retail | $5,000/sqft |
| 017–019 | Office | $3,000/sqft |
| 030–039 | Hotel/Lodging | $3,000/sqft |
| 048 | Warehouse | $2,000/sqft |
| other | Default | $4,000/sqft |

**Upward reassessment risk thresholds** (enforced in `check_comp_qa`, requires `--full`):

| Condition | Status | Reason |
|---|---|---|
| No reconciled value | BLOCK | Cannot assess appeal direction |
| reconciled ≥ just_value | BLOCK | Filing hands VAB evidence to raise taxes |
| delta_pct < 10% | BLOCK | Below filing threshold — VAB variance can wipe savings entirely |
| delta_pct 10–15% | WARN | Thin margin — VAB adjustment of ~5% could eliminate savings; human review required |
| delta_pct ≥ 15% | PASS | Safe cushion above threshold |

**CLI modes:**
- `python execution/qa_checks.py <parcel_id>` — data + form QA only
- `python execution/qa_checks.py <parcel_id> --full [--noi N]` — full valuation + comp QA (includes upward reassessment risk check)
- `python execution/qa_checks.py --batch [--min-class moderate] [--output csv]` — batch across triage candidates

Exit codes: 0=PASS, 1=WARN, 2=BLOCK (usable in shell pipelines).

---

### Step 7 — Form Generation

**Scripts:** `execution/generate_dr486.py`, `execution/generate_dr486poa.py`

Two render modes (auto-detected):
- **AcroForm mode** (primary): fills the official blank form using pypdf field injection.
  Blank templates: `property-tax-appeal/forms/dr486_blank.pdf` / `dr486poa_blank.pdf`
- **Standalone mode** (fallback): generates a DR-486-compliant form with ReportLab when templates are absent.

**DR-486 field mappings:**
| Form field | Source |
|---|---|
| Taxpayer name | owner_name (title-cased from parcels table) |
| Representative | FIRM_NAME (.env) |
| Mailing address for notices | FIRM_ADDRESS (.env) |
| Parcel ID and physical address | parcel_id + situs address |
| Phone / Email | FIRM_PHONE / FIRM_EMAIL (.env) |
| Property type checkbox | Commercial, Industrial, or Res 5+ (mapped from dor_use_code) |
| Type of petition | Real property value — decrease |
| Tax year / County | VALUATION_YEAR last 2 digits / county dropdown |
| Hearing time | 15 minutes (default) |
| Part 5 rep checkboxes | Compensated representative + POA attached |
| Print name_3 | FIRM_NAME (rep's printed name) |

**DR-486POA field mappings:** owner_name, FIRM_NAME, county, tax year (2-digit), up to 8 parcel IDs, notary year + owner name repeated for notary block.

**Checkbox on-state:** `/On` (not `/Yes`) — confirmed from form's /AP dictionary.

**County dropdown values:** `'Dade '` (Miami-Dade, county 23) and `'Broward '` (county 16) — note trailing space.

Output: `.tmp/dr486_<parcel_id>.pdf`, `.tmp/dr486poa_<owner>_<parcel_id>.pdf`

CLI:
- `python execution/generate_dr486.py <parcel_id> [--supported VALUE] [--output PATH]`
- `python execution/generate_dr486poa.py <parcel_id> [--output PATH]`
- Both: `--batch [--min-class strong] [--output-dir .tmp/petitions]` — skips QA-blocked parcels

**QA gate:** open `.tmp/dr486_test.pdf` and `.tmp/dr486poa_test.pdf` and verify field-by-field against the blank official forms before filing at scale. Update firm info in .env (FIRM_NAME, FIRM_ADDRESS, FIRM_PHONE, FIRM_EMAIL) before batch generation.

---

### Step 8 — Evidence Memo

**Script:** `execution/generate_memo.py`

PDF sections:
1. Cover page: property address, assessed value, supported value, delta, confidence score
2. Comparable sales grid: 5 comps with address, sale date, sale price, sq ft, price/sqft, pass used, adjustments
3. Cap rate analysis (if income approach used)
4. Reconciliation summary
5. Conclusion: recommended appeal position

Output: `.tmp/memo_<parcel_id>.pdf`

---

### Step 9 — Outcome Tracking

**Script:** `execution/track_outcomes.py`

Google Sheet columns: parcel_id, owner_name, county, assessed_value, supported_value, confidence_score, petition_filed_date, hearing_date, vab_result, tax_savings, contingency_earned, re_protest_next_year.

Flag won cases for automatic re-protest in the next appeal cycle.

---

## Edge Cases Quick Reference

| Situation | Action |
|---|---|
| Comp count < 3 after Pass 2 | Continue to Pass 3, 4 |
| Comp count < 3 after Pass 4 | Switch to income approach only |
| Still no income data | Mark no-file |
| Mixed use > 25% secondary | Blend price/sqft by use weight |
| Size band straddle | Apply size gradient; document adjustment |
| Outlier comp (> 2 SD) | Investigate; exclude only if explainable; document |
| Assessment jump > 20% YoY | Flag as priority case; pull 2024 NAL for comparison |
| Both approaches diverge > 10% | Flag for human review; do not auto-file |

---

## Key Deadlines — 2026

| Event | Date |
|---|---|
| TRIM notices mailed (Miami-Dade + Broward) | Last week of August 2026 |
| VAB petition deadline | ~September 17, 2026 |
| Evidence submission to Property Appraiser | 15 days before hearing |
| Evidence upload to AXIA (Miami-Dade) | 9:00 AM EST day before hearing |

---

## Learnings Log

*Update this section as the pipeline runs and edge cases are encountered.*

- 2026-05-11: FL DOR data requested. 2025 NAL + SDF received for Miami-Dade (county 23) and Broward (county 16). 2024 files still pending.
- 2026-05-13: Multi-pass comp loop added to directive and tech stack plan. Single-pass was insufficient for niche property types with low transaction volume.
- 2026-05-14: Step 1 complete. All 8 files (NAL + SDF, 2024 + 2025, both counties) ingested into .tmp/parcels.db. Schema issues resolved:
  - 2024 NAL (117 cols) vs 2025 NAL (165 cols): handled via usecols by name — exemption columns ignored entirely.
  - QUAL_CD arm's-length codes confirmed from official FL DOR table: keep 01-02 (fully qualified), 03-06 (conditional arm's-length); exclude all others.
  - DOR_UC commercial filter expanded from plan's 10-39 to include industrial (040-049) and multi-family (003). Warehouses = code 048.
  - DOR_UC is a 3-character zero-padded string (e.g. "048" not 48).
  - SDF has duplicate (parcel_id, year, or_book, or_page) rows — no PRIMARY KEY on sales table; deduplication handled in find_comparables.py.
- 2026-05-14: GIS resolved. Geocoded 32,863 / 35,668 commercial parcels (92.1%) via US Census Batch Geocoder (free, no API key). geocode_parcels.py handles batches of 1,000 addresses. 2,805 unmatched parcels fall back to zip-code proximity. haversine distance now active in find_comparables.py for Pass 1/2 radius filtering; Pass 3/4 remain county/all scope with no radius cap. Key finding: haversine vs zip proxy makes a large difference — for a Biscayne Blvd retail property, zip proxy pulled county-wide comps ($538/sqft median, 94% CV), haversine restricted to 2-mile radius yielded tight local comps ($830/sqft median, 50% CV) and changed the delta from 36% strong case to 1.7% weak. GIS precision is essential for correct case triage.
- 2026-05-14: Step 2 complete. find_comparables.py built and QA'd against 3 Miami-Dade parcels:
  - Dedup fix required: same sale appears in both 2024 and 2025 SDF — fixed with GROUP BY (parcel_id, sale_year, sale_month, sale_price) in query.
  - All 3 test parcels fired Pass 3 (not Pass 1/2) — zip code proximity proxy is coarser than real distance. Expected. Will improve when GIS lat/lon added.
  - Code 011 (stores) has very wide price/sqft spread (std dev ~$507 on median $538). High coefficient of variation. Comp pool for stores is heterogeneous county-wide — magistrate will probe this. Consider tightening to same neighborhood_code or market_area when std dev > 50% of median.
  - Code 048 (warehouse) found 21 comps county-wide at Pass 3. Niche type confirmed: needs county-wide search to get sufficient comps.
  - New buildings (year_built matching assessment year) may be under-assessed in the first roll — exclude from appeal targets or flag separately.
- 2026-05-14: Step 1 sanity check results:
  - parcels table: 3,368,210 rows (4 county/year combos as expected)
  - sales table: 500,914 rows (~215,000 fully qualified arm's-length across both counties/years)
  - commercial_parcels view: 36,664 parcels (Miami-Dade: 23,555; Broward: 13,109) across commercial, industrial, and multi-family categories
- 2026-05-14: Step 3 complete. valuation_engine.py built and QA'd. Key findings:
  - Triage results: 36,664 commercial parcels scored → 2,912 filing candidates (676 priority + 1,705 strong + 531 moderate).
  - sq_ft data quality issue: NAL field TOT_LVG_AREA captures finished/living area, not total commercial footprint. Many commercial parcels show implausible sq_ft (552 sqft on a $13.7M warehouse). These inflate triage deltas artificially. QA module (Step 6) must filter: flag sq_ft < 500 and jv/sqft > type-specific ceiling before generating any output.
  - Code 048 (warehouse) and 011 (retail) show very high CV (195–237%) at county level due to market area heterogeneity — premium Wynwood/Design District properties mixed with suburban industrial. Confidence correctly scores LOW for sales-comparison-only in these cases.
  - Confidence boost: when income approach confirms sales comp within 10% (reconciliation = "agreed"), confidence floor lifts to MEDIUM even if CV > 25%. Rationale: two independent methods converging is meaningful corroboration regardless of comp pool spread.
  - Income approach confirmed correct: NOI $165,000 / cap 5.80% = $2,844,828 vs comp-based $2,858,322 (0.5% spread). Reconciles to $2,851,575.
  - Test parcel 0131250281160 (142 NW 29 ST, Miami, warehouse, 6,016 sqft): assessed $7.1M, supported $2.85M, delta +60%, YoY jump +69.6% — priority case, MEDIUM confidence with income support.
- 2026-05-14: Step 4 complete. scrape_deed_records.py built. Key findings:
  - Miami-Dade: Clerk Commercial API at www2.miamidadeclerk.gov/Developers/ — $0.20/folio, requires paid developer account. Set MDCLERK_API_KEY in .env. Script queries triage candidates by folio, filters for WD/SPWD/QCD/DEED/OFD doc types, inserts records since SDF cutoff. Not yet activated (no API key configured).
  - Broward: Public SFTP at bcftp.broward.org:22 (user: crpublic, pass: crpublic, path: /Official_Records_Download). File format: pipe-delimited MM-DD-YYYYdoc-ver.txt per the published layout spec. LEGAL file provides additional parcel IDs for multi-parcel deeds. Parcel IDs are 12-char numeric — exact match with our DB format. Filter: consideration < $1,000 excluded (FL nominal transfers use $10 placeholder).
  - Broward SFTP limitation: only retains last 10 business days. Historical gap (Oct 2025 - Apr 2026) requires bulk purchase from Broward Records Division at 954-831-4000.
  - First live run: 16 commercial sales inserted for Broward (Apr 30 - May 13, 2026). 10 files × ~290 deed records each; ~5 commercial hits/day is consistent with low transaction frequency for commercial properties.
  - SDF data gap: Broward commercial sales now extend to May 2026. Miami-Dade commercial gap (Oct 2025 - present) remains open until API key obtained.
- 2026-05-15: Step 5 complete. qa_checks.py built and validated against all 2,912 triage candidates. Key findings:
  - Batch QA results: 2,762 PASS (94.8%), 1 WARN (0.0%), 149 BLOCK (5.1%).
  - Block breakdown: 74 sq_ft < 500 (implausibly small from NAL TOT_LVG_AREA); 74 jv/sqft > use-code ceiling (same root cause — NAL living-area vs total footprint); 1 missing DR-486 field.
  - Broward folio format: Broward uses alphanumeric folios (e.g., 514213AP0020) for condos and platted subdivisions. The folio format check was updated to allow alphanumeric for Broward (county 16), numeric-only for Miami-Dade (county 23).
  - jv/sqft ceilings calibrated: warehouse 048 at $2,000/sqft correctly catches $24,803/sqft anomaly while passing legitimate $1,188/sqft warehouses.
  - Comp QA runs only in --full mode (requires full valuation per parcel). Batch mode runs data + form QA only (fast).
  - Exit codes: 0=PASS, 1=WARN, 2=BLOCK — usable in shell pipelines from form generation scripts.
  - Net filing candidates after QA: 2,763 parcels (down from 2,912 — 5.1% blocked at data/form layer before any comp analysis).
- 2026-05-15: Step 6 complete. generate_dr486.py and generate_dr486poa.py built. Key findings:
  - Both official blank forms (dr486.pdf / dr486poa.pdf) from FL DOR have AcroForm fields. Placed in property-tax-appeal/forms/ as dr486_blank.pdf and dr486poa_blank.pdf.
  - DR-486: 64 AcroForm fields, 3 pages. Checkboxes use /On (not /Yes) — confirmed from /AP dictionary. County dropdown values: 'Dade ' and 'Broward ' (note trailing space).
  - DR-486POA: 30 AcroForm fields, 1 page. Ambiguous field labels (field names = surrounding form text): 'evidence and testimony...' = owner name field (x=35); 'name as my attorney-in-fact to present' = agent name field (x=243).
  - AcroForm fill uses pypdf PdfWriter.update_page_form_field_values with auto_regenerate=False. Standalone fallback uses ReportLab if blank templates not found.
  - Compensated non-licensed rep (our case): check Part 5 'I am a compensated representative...' + 'Attached is a power of attorney...' — NOT Part 4 (licensed professional).
  - FIRM_NAME, FIRM_ADDRESS, FIRM_PHONE, FIRM_EMAIL now in .env. Update before batch generation.
  - QA gate: open .tmp/dr486_test.pdf and .tmp/dr486poa_test.pdf and verify field placement against blank official forms before batch filing.
- 2026-05-21: Upward reassessment risk check added to qa_checks.py (check_comp_qa, requires --full). FL VAB is not bound by our supported value and can reassess upward — if reconciled_value >= just_value, we would be providing evidence for a tax increase. New BLOCK conditions: reconciled >= assessed, or delta < 10%. New WARN: delta 10–15% (thin margin). The valuation_engine already set an UNDER_ASSESSED flag in result["flags"] but it never blocked form generation — this closes that gap at the QA gate. just_value is read from subject namedtuple via getattr; fallback derives it algebraically from delta_vs_assessed_pct when subject is unavailable.
