# How Do We Appeal Property Taxes — 3 Levels of Explanation

---

## Level 1 — The Core Argument

Every property tax appeal rests on a single claim:

> "The county assessed my property at $X, but the market says it's worth $Y, where Y < X. I'm being overtaxed on the difference."

To win, you need to prove Y with enough evidence that a VAB magistrate finds it more credible than the county's $X.

That's it. Everything else — data, processing, confidence scoring — exists to build and quantify that argument.

---

## Level 2 — Establishing Market Value (Y)

There are two standard approaches appraisers use. You present one or both depending on the property type and data available.

### Approach 1: Sales Comparison
Find recent sales of similar properties → derive a price per sq ft → apply it to the subject.

> "3 comparable warehouses nearby sold for an average of $85/sqft. My subject is 10,000 sqft. Supported value = $850,000. County assessed it at $1,100,000."

**What you need:** recent arm's-length sales of similar properties near the subject.

### Approach 2: Income Approach
Estimate what the property earns → divide by the market cap rate.

> "This strip center generates $120,000 NOI. Market cap rate for strip centers in Miami-Dade is 7.5%. Supported value = $1,600,000. County assessed it at $2,100,000."

**What you need:** the property's income (from the owner) and a market cap rate (from market data).

### Which approach wins?

| Property Type | Primary Approach | Why |
|---|---|---|
| Warehouse, office, retail | Sales Comparison | Lots of comps available |
| Self-storage, NNN retail, apartments | Income | Cap rate drives value in these asset classes |
| Both available | Use both, reconcile | Two approaches agreeing = stronger case |

---

## Level 3 — What Goes Into Each Approach

### Sales Comparison — What Makes a Valid Comp

A comp is a recent sale of a property that is similar enough to the subject that its price is meaningful evidence. Four criteria, in priority order:

**1. Property Type (hardest filter)**
Must be the same use category. A warehouse comp cannot support a retail strip center value. In the FL DOR data this is the `dor_use_code` — comps must match exactly or within a tight cluster (e.g. 10–19 for commercial offices).

**2. Recency (time filter)**
Sale must be within 24 months of the valuation date (Jan 1, 2025 for the 2025 appeal cycle). Older sales can be used with a time adjustment but magistrates discount them.

**3. Size (magnitude filter)**
Subject and comp must be within ±40% of each other by sq ft. A 2,000 sqft retail unit is not a valid comp for a 15,000 sqft one — economies of scale make price/sqft incomparable.

**4. Arm's-length transaction (validity filter)**
The sale must be between unrelated parties at market price. Foreclosure sales, related-party transfers, and estate sales are excluded. The SDF includes a `sale_type_code` field — only keep codes that indicate arm's-length.

**5. Proximity (tiebreaker)**
All else equal, closer is better. Same submarket means same demand drivers. Used to rank comps when you have more than you need.

### Income Approach — Two Inputs, One Formula

```
Value = NOI / Cap Rate
```

**NOI (Net Operating Income)**
Gross rental income minus vacancy minus operating expenses (taxes, insurance, maintenance — but not debt service). This comes from the owner. It's the one input you cannot derive from public data.

**Cap Rate**
The market's expected return on this property type in this market. Derived from actual sales where both the sale price and the income are known:

```
Cap Rate = NOI / Sale Price
```

You build a cap rate table by property type and submarket from the SDF sales data (where NOI can be estimated) plus third-party sources (caprateindex.com, broker surveys). Cap rates move slowly — quarterly updates are sufficient.

### Where the Two Approaches Meet

When both approaches are available, you reconcile:
- Within 10% of each other → average them → strong case
- Diverge by more than 10% → flag for human review → one approach may have bad inputs

---

## Data Sources

For Sales Comparison you need three things about every property — subject and comps: **attributes, transactions, and location.** Here's where each comes from:

| Data Needed | Source | Gap? |
|---|---|---|
| Subject attributes (sq ft, use code, assessed value) | FL DOR NAL | No gap |
| Comp attributes (sq ft, use code) | FL DOR NAL — join on parcel_id | No gap |
| Comp sales (price, date, arm's-length code) | FL DOR SDF | Lags ~30 days |
| Recent sales not yet in SDF | County deed records (Miami-Dade: netronline.com, Broward: broward.org) | Fills the lag |
| Geographic coordinates for proximity | County GIS parcel centroid shapefiles | Not in NAL — one-time download per year |

**On geographic coordinates:** the NAL has street addresses but no lat/lon. County GIS portals (Miami-Dade and Broward both publish parcel centroid shapefiles) are the preferred source — parcel-level accuracy, free, no per-call cost. Geocoding APIs (Google Maps, Nominatim) are the fallback.

### Full Data Source List

| # | Source | Used For | Cost |
|---|---|---|---|
| 1 | FL DOR NAL | Property attributes — subject and comps | Free |
| 2 | FL DOR SDF | Sales transactions | Free |
| 3 | County deed records | Fill SDF recency gap (~30 days) | Free |
| 4 | County GIS shapefiles | Parcel coordinates for proximity ranking | Free |
| 5 | Owner-provided | NOI (income approach only) | N/A |
| 6 | caprateindex.com / realtyrates.com | Cap rate benchmarks (income approach only) | Free |

---

## Edge Cases — When the Standard Logic Breaks Down

### Edge Case 1 — Not Enough Comps

The standard requires 3+ comps to file with confidence. What if the subject is a niche property type with few sales?

**Why it happens:** self-storage, car washes, marinas, fuel stations — low transaction volume by nature. You might find 1–2 sales in the county in 24 months.

**What you do, in order:**
1. **Widen the geography** — expand search radius beyond 2 miles, up to the full county, then adjacent counties
2. **Widen the time window** — go back 36 months and apply a time adjustment (% change in market values per quarter, derived from broader market data)
3. **Switch approaches** — if comps are thin, pivot to income approach as primary. Niche properties are often better valued on income anyway (car washes, self-storage)
4. **Combine both with a note** — present 1–2 weak comps + income approach together. Two imperfect signals pointing the same direction are better than one

**Flag:** if after all of the above you still can't build a case, mark the parcel as **no-file** and move on. A weak case wastes hearing time and damages your credibility with the magistrate over repeat filings.

---

### Edge Case 2 — Mixed Use Codes

Some parcels have a primary use plus secondary uses (e.g. a building that's 70% office, 30% retail). The `dor_use_code` reflects the primary use only.

**Why it matters:** if you pull comps on the primary use code, you may be comparing against pure-play properties that price differently.

**What you do:**
1. Check the physical description in the NAL — sq ft breakdown by use if available
2. If mixed use is material (secondary use > 25% of sq ft), weight the price/sqft: 70% of office comp median + 30% of retail comp median
3. Flag in the memo — magistrates respect transparency about adjustments more than they respect a clean number that ignores reality

---

### Edge Case 3 — Properties That Straddle Size Bands

The ±40% size filter is a rule of thumb, not a law. A 10,000 sqft subject with only 6,500 sqft and 14,500 sqft comps available straddles the band on both ends.

**What you do:**
1. **Apply a size adjustment** — price/sqft is not linear with size. Larger buildings sell at a lower price/sqft (economies of scale). Use the size gradient implied by your comp pool to adjust
2. **Be explicit about the adjustment** — show the unadjusted comp price/sqft, the adjustment factor, and the adjusted figure. Magistrates can follow math; they distrust unexplained numbers
3. **Tighten other criteria to compensate** — if size match is loose, require tighter recency and proximity to offset

---

### Edge Case 4 — Sale Price Outliers in the Comp Pool

You have 6 comps. Five cluster around $85/sqft. One is at $140/sqft.

**What you do:**
1. Investigate the outlier first — was it a portfolio sale? A distressed buyer overpaying? A data error in the SDF?
2. If explainable → exclude it and document why in the memo
3. If not explainable → flag for human review before excluding. Unexplained outliers sometimes reveal that the subject is actually in a higher-value submarket than assumed
4. Never silently drop a comp — the county's appraiser will have the same data and will notice

---

### Edge Case 5 — Recent Assessment Jump With No Market Justification

The county reassessed the property up 30% in one year but market sales don't support it.

**Why it happens:** mass appraisal models the county uses can misfire on individual properties, especially after a nearby high-profile sale inflates the model's output for an entire block.

**What you do:**
- This is actually your strongest case type — the delta is large and the explanation is simple
- Pull the prior year assessed value from the 2024 NAL and show the year-over-year jump
- Show that nearby sales did not move proportionally
- Frame the argument as: "the model misfired on this property specifically"

---

### What All Edge Cases Have in Common

Every edge case resolves to the same principle: **be explicit about every adjustment and every limitation.** Magistrates are not adversarial — they want to find the right value. A memo that says "we had only 2 comps so we widened the radius and applied a time adjustment, here's the math" is more persuasive than a memo that pretends the problem doesn't exist.

---

## The VAB Hearing Process

Filing the petition is not the end — there is a mandatory hearing before a special magistrate.

### How It Works

**Step 1 — Scheduling**
After filing the DR-486, the VAB clerk schedules a hearing date and notifies both parties. Miami-Dade and Broward both allow remote hearings (phone or video) — no in-person appearance required.

**Step 2 — Pre-hearing evidence exchange**
- Submit evidence binder to the property appraiser's office 15 days before the hearing
- Upload to AXIA (Miami-Dade portal) by 9:00 AM the day before
- County's appraiser submits their counter-evidence on the same timeline

**Step 3 — The hearing**
A special magistrate (a licensed appraiser or attorney, not a judge) conducts an informal hearing — typically 15–30 minutes. Both sides present. The magistrate can and does ask clarifying questions: "Why did you use this comp and not that one?" "How did you derive this cap rate?" Every adjustment in the memo must be defensible out loud.

**Step 4 — Magistrate's recommendation**
Written recommendation issued after the hearing. The VAB (a board of county officials) formally adopts it — almost always a rubber stamp.

**Step 5 — Written decision mailed**
Both parties receive the decision. If the appeal fails, escalation to circuit court requires an attorney — outside our scope.

---

## ⚠️ Issue / Risk — Hearing Volume Bottleneck

**The problem:** At scale (150+ cases filed), all hearings compress into a 4–6 week window in early 2027. That means 5–8 hearings per day, each requiring a prepared rep who can answer the magistrate's questions in real time.

**Why it matters:** Someone must appear at every hearing — either us, the owner, or a designated rep. Remote is allowed but it is still a real 15–30 minute commitment per case. The evidence pipeline (comps, memo, forms) can be fully automated. The hearing appearance cannot.

**Resolution needed — options to evaluate:**

1. **Owner appears, we prep them** — provide a hearing script and Q&A prep sheet tailored to their specific case. Lowest cost, but owners may be unavailable or unprepared.
2. **We appear for all hearings** — requires dedicated hearing rep capacity during the 4–6 week window. Feasible at low volume; breaks at scale.
3. **Hire seasonal hearing reps** — contract licensed appraisers or trained reps to appear on our behalf during the hearing season. Adds cost but scales.
4. **Batch scheduling** — negotiate with the VAB clerk to cluster our hearings into blocks, reducing context-switching overhead.

**Status: unresolved — needs a decision before first filing season (August 2026).**
