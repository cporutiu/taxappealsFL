# Property Tax Appeal Automation (Mid-Market Commercial)

## The Niche

Residential property tax appeal has a few players (Ownwell, Paradigm, and various Ownwell-clones in TX, IL, and CA), but **mid-market commercial** — small office buildings, strip centers, self-storage facilities, warehouses worth $1M–20M — is wide open.

The reason: commercial appeals require a slightly more sophisticated comparable analysis, and the existing big-firm appraisers want $5,000+ retainers. Owners of one or two buildings just eat the over-assessment because the process is annoying. Industry estimates put 30–60% of properties as over-assessed, but only ~5% of owners ever appeal.

## The System

Agent stack:

- **Comparable scraping**: pull county assessor data via the patchwork of public APIs and portals, plus comparable sales from public records.
- **Valuation memo**: run a CAP-rate-and-comparables analysis to determine the supportable assessed value.
- **Protest filing**: generate the protest paperwork in the format the county expects.
- **Hearing prep**: produce a hearing-ready evidence binder with exhibits, photos, and comparable summaries.
- **Outcome tracking**: monitor protest results and roll the win into next year's automatic re-protest.

## Distribution

- Targeted LinkedIn outreach to small commercial owners and CRE brokers.
- Geo-fenced Facebook ads in high-protest-window markets.
- CRE broker referral splits — brokers want their clients' NOI to look better.
- Local Chamber of Commerce and BOMA chapter sponsorships.

## Pricing

**Contingency-only**: 30–35% of year-one tax savings. No win, no fee. This is the killer offer because it removes all risk for the owner.

## First 90 Days

**Launch markets: Miami-Dade FL → Broward FL.**
Texas deferred — requires TDLR license. FL allows any authorized agent with owner POA/written authorization. Zero licensing friction.

GA dropped entirely for 2026 — both Gwinnett (mid-July deadline) and Fulton (~August 1 deadline) leave insufficient runway for tech build and referral relationship development. GA is a 2027 target.

1. Build FL DOR NAL scraper and valuation pipeline — one engine covers all 67 FL counties.
2. Establish Miami-Dade and Broward CRE broker referral relationships before TRIM notices mail (August 2026).
3. TRIM notices mailed last week of August 2026 → 25-day VAB petition deadline (~Sep 17, 2026).
4. Do first 5–10 deals free for case studies; charge 30–35% contingency on subsequent wins.

## Path to $300K Profit

Average year-one tax savings on a $5M commercial property: $4,000–8,000. At a 30% contingency, that's $1,200–2,400 per win. ~150–250 wins per year clears $300K profit.

The compounding factor: contingency revenue **stacks year-over-year** because winning customers re-protest automatically next year, often without much new work.

**Timeline: 24–30 months.** Slower than the trucking play because protest windows are seasonal — most of the revenue compresses into a few months per county per year.

## Risks & Moat

- **Risk**: counties can change their data access rules and protest procedures.
- **Moat**: county-by-county data integrations and procedural knowledge. Each new county is a multi-week build, which keeps generalist competitors out.
- **Watch**: licensing requirements vary. Texas requires a tax consultant license; some states require an attorney. FL and GA are confirmed clear — see Agent Authorization section below.

---

## Priority Market Analysis — TAM & Scraper Reusability (researched May 2026)

### Why GA and FL first

Neither Georgia nor Florida requires a license, attorney, or CPA to represent a commercial property owner for compensation in a tax appeal. Any authorized agent with a signed owner POA or written authorization can file and argue. Zero licensing friction = zero wait time to first revenue.

Texas was the original target but requires a TDLR Property Tax Consultant license before accepting any compensation. Deferred indefinitely.

### Recommended build order and rationale

| Priority | County | State | Why | 2026 Deadline |
|----------|--------|-------|-----|---------------|
| **1** | **Miami-Dade** | FL | Largest FL commercial market; FL DOR NAL format reusable across all 67 FL counties | **~Sep 17, 2026 ⚠️** |
| **2** | **Broward** | FL | Second-largest FL market; same FL DOR NAL scraper as Miami-Dade, near-zero marginal build cost | **~Sep 17, 2026 ⚠️** |

*GA dropped for 2026 — both Gwinnett (mid-July) and Fulton (~August 1) leave insufficient runway for tech build and referral development. GA revisited in 2027.*

### Scraper engine strategy — one engine covers all of Florida

**Engine: FL DOR NAL (Name Address Legal) statewide format**
- Florida DOR publishes a uniform parcel data format used by all 67 FL counties
- Available via `floridarevenue.com/property/Pages/DataPortal.aspx`
- Build once for Miami-Dade → covers Broward, Palm Beach, Orange, Hillsborough, all 67 FL counties

**Bottom line:** One scraper engine covers the entire 2026 market.

*GA engines (qPublic/Tyler Technologies for Gwinnett-class counties; ArcGIS REST API for Fulton) deferred to 2027.*

---

## Agent Authorization — Verified Procedures (researched May 2026)

### Florida (VAB — Value Adjustment Board)

**Statute:** FL § 194.011 — no licensing requirement for paid representatives.

**How we file:** As an "unlicensed compensated representative" (Part 5 of DR-486 petition form).

**What the owner must sign:**
- Part 3 of the DR-486 petition (owner co-signature required for unlicensed reps)
- DR-486POA — *Power of Attorney for Representation Before the Value Adjustment Board* (official FL DOR form)
- Alternative: DR-486A — *Written Authorization for Representation Before the VAB* (for uncompensated reps; use DR-486POA for paid engagements)

**"Licensed" reps (Part 4) — not us, for reference:** FL Bar attorneys, FL real estate appraisers (Ch. 475), FL CPAs (Ch. 473), employees of the taxpayer entity. These don't need the owner's co-signature. We are not in this category, and that's fine — Part 5 works identically.

**Filing fee:** $15 per parcel (nonrefundable)

**Deadlines — Florida (annual cycle):**
| County | TRIM Notice Mailing | VAB Petition Deadline | 2026 Deadline (est.) |
|--------|--------------------|-----------------------|----------------------|
| Miami-Dade | Last week of August | 25 days after mailing | ~Sep 17, 2026 |
| Broward | Last week of August | 25 days after mailing | ~Sep 17, 2026 |

**Where to file:**
- Miami-Dade: VAB online portal or Miami-Dade Clerk's office
- Broward: 115 S. Andrews Ave., Fort Lauderdale, FL 33301, Room 120 (online or in person)

**Sources:** [FL § 194.011](https://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0100-0199/0194/Sections/0194.011.html) · [FL DOR VAB page](https://floridarevenue.com/property/Pages/VAB.aspx) · [DR-486POA form](https://floridarevenue.com/property/Documents/dr486poa.pdf)

---

### Georgia (BOE — Board of Equalization)

**Statute:** O.C.G.A. § 48-5-311 — taxpayer may appear "by his or her authorized agent or representative." Taxpayer must specify agent's name in writing to the board before any appearance. No license required.

**How we file:** File the PT-311A appeal form on the owner's behalf (owner signs it), then submit written notice to the BOE naming us as their authorized representative before the hearing date.

**What the owner must sign:**
- PT-311A — *Appeal of Assessment Form* (uniform state form, revised July 2018) — filed with the County Board of Tax Assessors within 45 days of assessment notice
- Written letter identifying us as their agent (submitted to the BOE before the hearing; no standard state form — a simple signed letter suffices)

**Filing fee:** Free for BOE hearing. $25 if appealed to Superior Court (rare — that's attorney territory).

**Filing methods:** Online portal, mail, or in person. Gwinnett does NOT accept email or fax.

**Deadlines — Georgia (annual cycle):**
| County | Assessment Notices Mailed | Appeal Deadline | 2026 Deadline |
|--------|--------------------------|-----------------|---------------|
| Gwinnett | May 2026 | 45 days from notice date | ~mid-July 2026 *(dropped)* |
| Fulton | ~June 2026 | 45 days from notice date | **~August 1, 2026 ⚠️** |
| DeKalb | ~June 2026 | 45 days from notice date | ~August 2026 |

**Where to file:**
- Gwinnett: [gwinnettcounty.com](https://www.gwinnettcounty.com/departments/financialservices/taxassessorsoffice/propertyappeals) — online portal, mail, or in person at Tax Assessors' Office
- Fulton: [fultonassessor.org/property-appeals](https://fultonassessor.org/property-appeals/) — written appeal to Board of Tax Assessors

**Sources:** [O.C.G.A. § 48-5-311](https://law.justia.com/codes/georgia/title-48/chapter-5/article-5/part-2/section-48-5-311/) · [PT-311A form](https://dor.georgia.gov/pt-311a-appeal-assessment-form) · [Fulton BOE](https://fultoncountyga.gov/inside-fulton-county/fulton-county-departments/board-of-assessors/boards-of-equalization) · [Gwinnett Appeals](https://www.gwinnettcounty.com/departments/financialservices/taxassessorsoffice/propertyappeals)
