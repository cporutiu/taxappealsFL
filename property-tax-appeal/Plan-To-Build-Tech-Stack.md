# Plan To Build Tech Stack — Property Tax Appeal

## Status: Waiting on FL DOR data files

Email sent to PTOTechnology@floridarevenue.com on 2026-05-11 requesting:
- NAL (2025 Final + 2024 Final) — Miami-Dade (county 13), Broward (county 06)
- SDF (2025 Final + 2024 Final) — same counties
- Format: CSV preferred

**When files arrive, pick up from Step 1 below.**

---

## Step 1 — Data Ingestion (unblock this first)

Files expected: 4 CSVs (NAL_13_2025, NAL_06_2025, SDF_13_2025, SDF_06_2025 + 2024 equivalents)

1. Place all files in `.tmp/` (gitignored)
2. Create `execution/ingest_fl_dor.py`:
   - Parse NAL CSV → load into SQLite `parcels` table
   - Parse SDF CSV → load into SQLite `sales` table
   - Database path: `.tmp/parcels.db`
   - Key NAL fields to retain: parcel_id, county_code, dor_use_code, just_value, assessed_value_school, sq_ft, year_built, acreage, owner_name, situs_address
   - Key SDF fields to retain: parcel_id, sale_date, sale_price, sale_type_code (keep arm's-length only)
3. Create `execution/filter_commercial.py`:
   - Filter parcels: dor_use_code 10–39 AND just_value between $1M and $20M
   - Output: `commercial_parcels` view or table in SQLite
   - Sanity check: expect ~5,000–15,000 results for Miami-Dade

**Directive to write:** `property-tax-appeal/directive.md` (master SOP for the full pipeline)

---

## Step 2 — Comparable Finder

Once Step 1 is complete and verified:

1. Create `execution/find_comparables.py`:
   - Input: a subject parcel_id
   - **Multi-pass loop — run passes in order, stop when comp count ≥ 3:**
     - Pass 1 (tight): same dor_use_code, sale within 24 months, sq ft ±20%, radius ≤ 0.5 miles
     - Pass 2 (standard): same dor_use_code, sale within 24 months, sq ft ±40%, radius ≤ 2 miles
     - Pass 3 (wide geography): same dor_use_code, sale within 24 months, sq ft ±40%, full county
     - Pass 4 (wide time): same dor_use_code, sale within 36 months, sq ft ±40%, full county + adjacent counties; apply time adjustment
     - Pass 5 (no comps): return empty comp set → flag parcel for income approach only
   - Per-comp scoring: score each comp on type match, recency, size match, proximity (tier-1 vs borderline)
   - Mixed use handling: if secondary use > 25% sq ft, blend price/sqft by use code weight
   - Size adjustment: if comps straddle size band, apply size gradient correction derived from comp pool
   - Outlier detection: flag comps > 2 SD from use-code median price/sqft for human review
   - Output: top 5–10 ranked comps with sale_price, price_per_sqft, distance, sale_date, pass_used, per_comp_score
2. Create `execution/scrape_deed_records.py`:
   - Miami-Dade: publicrecords.netronline.com
   - Broward: broward.org/RecordsTaxesTreasury/Records
   - Purpose: supplement SDF with more recent sales (SDF lags ~30 days; deed records are near-real-time)
   - Output: append new records to `sales` table, deduped by parcel_id + sale_date

**QA gate:** For 3 known Miami-Dade commercial properties, manually verify comp results against county portal and Google Maps before proceeding. Verify that Pass 1 fires correctly for well-traded property types and that Pass 4 fires correctly for niche types (e.g. self-storage).

---

## Step 3 — Valuation Engine

1. Create `execution/valuation_engine.py`:
   - **Sales Comparison:** median price_per_sqft from approved comps × subject sq_ft = supported value
   - **Income Approach:** subject NOI / market cap rate = supported value (NOI input from client; cap rate from `cap_rates` table)
   - Reconcile: if both approaches within 10% → use average; if divergent → flag for human review
   - Output: supported_value, delta_vs_assessed ($ and %), approach_used
2. Create `execution/scrape_cap_rates.py`:
   - Sources: caprateindex.com (FL county + property type), realtyrates.com
   - Run quarterly; store in `cap_rates` table (county, property_type, cap_rate, as_of_date)

---

## Step 4 — Form Generation

1. Create `execution/generate_dr486.py`:
   - Pre-fill DR-486 petition form (PDF) using `pypdf` or `reportlab`
   - Fields: folio number, owner name, situs address, petition reason (over-assessment), Part 5 representative signature block
   - Output: `.tmp/dr486_<parcel_id>.pdf`
2. Create `execution/generate_dr486poa.py`:
   - Generate DR-486POA template PDF with owner name, parcel list, assessment year pre-filled
   - Leave signature blocks, witness lines, and notary block blank — client completes and returns
   - Output: `.tmp/dr486poa_<parcel_id>.pdf`

**QA gate:** Print test DR-486 and verify field-by-field against the blank official form from floridarevenue.com/property/documents/dr486.pdf

---

## Step 5 — Valuation Memo (Evidence Binder)

1. Create `execution/generate_memo.py`:
   - PDF output via `reportlab` or `weasyprint`
   - Sections: cover page (property address, assessed value, supported value, delta), comparable sales grid (5 comps with address, sale date, sale price, sq ft, price/sqft), cap rate analysis, conclusion
   - Photos: placeholder section (client provides; insert manually for MVP)
   - Output: `.tmp/memo_<parcel_id>.pdf`

---

## Step 6 — QA Module

1. Create `execution/qa_checks.py`:
   - **Data QA:** flag parcels with missing sq_ft, year_built, or dor_use_code; flag just_value outside $500K–$20M
   - **Comparable QA:** flag comps with sale_date > 18 months ago, distance > 1 mile, price/sqft > 2 SD from use-code median
   - **Form QA:** check all required DR-486 fields populated; check folio number format matches county pattern
   - Output: QA report (console + log file); block memo generation if < 3 approved comps

---

## Step 7 — Outcome Tracker

1. Create `execution/track_outcomes.py`:
   - Google Sheet columns: parcel_id, owner_name, county, assessed_value, supported_value, petition_filed_date, hearing_date, vab_result, tax_savings, contingency_earned
   - Use `gspread` to append rows
   - MVP alternative: maintain manually in Google Sheets until volume justifies automation

---

## Data Sources Reference

| Source | URL / Contact | Cost | Notes |
|--------|--------------|------|-------|
| FL DOR NAL + SDF | PTOTechnology@floridarevenue.com | Free | **Waiting on response** |
| Miami-Dade bulk | bbs.miamidade.gov | $50/file | Purchase after NAL arrives to fill gaps |
| Broward bulk | bcpa.net / 954-357-6830 | ~$50/file | Same timing |
| Miami-Dade deed records | publicrecords.netronline.com | Free | For scrape_deed_records.py |
| Broward deed records | broward.org/RecordsTaxesTreasury/Records | Free | Same |
| Cap rates | caprateindex.com, realtyrates.com | Free | Scrape quarterly |
| VAB filing fee | AXIA Web portal (per parcel) | $15/parcel | Paid at filing time |

## Forms Reference

| Form | URL | Notes |
|------|-----|-------|
| DR-486 (petition) | floridarevenue.com/property/documents/dr486.pdf | $15 filing fee; 25-day deadline from TRIM notice |
| DR-486POA | floridarevenue.com/property/Documents/dr486poa.pdf | Requires 2 witnesses + notary; client handles |
| DR-486MU | floridarevenue.com/property | Use when filing for multiple parcels simultaneously |

## Key Deadlines — 2026

| Event | Date |
|-------|------|
| TRIM notices mailed (Miami-Dade + Broward) | Last week of August 2026 |
| VAB petition deadline | ~September 17, 2026 (25 days after mailing) |
| Evidence submission to Property Appraiser | 15 days before hearing date |
| Evidence upload to AXIA (Miami-Dade) | 9:00 AM EST the day before hearing |
