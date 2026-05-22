"""
Generate a pre-filled DR-486 Petition to the Value Adjustment Board.

Two render modes (auto-selected):
  AcroForm (primary): fills the official blank form using pypdf.
    Requires:  property-tax-appeal/forms/dr486_blank.pdf
    Download:  https://floridarevenue.com/property/Pages/Taxpayers.aspx

  Standalone (fallback): generates a DR-486-compliant form with ReportLab
    when no blank template is found. Print and verify layout before filing.

Firm info comes from .env:
    FIRM_NAME, FIRM_ADDRESS, FIRM_PHONE, FIRM_EMAIL

Supported value is pulled from the triage table.
For a comp-based value, run valuation_engine.py first and pass --supported.

Usage:
    python execution/generate_dr486.py <parcel_id>
    python execution/generate_dr486.py <parcel_id> --supported 2500000
    python execution/generate_dr486.py <parcel_id> --output .tmp/test.pdf
    python execution/generate_dr486.py --batch --min-class strong
    python execution/generate_dr486.py --batch --output-dir .tmp/petitions
"""

import argparse
import csv
import io
import sqlite3
import sys
from pathlib import Path

from dotenv import dotenv_values

DB_PATH = Path(".tmp/parcels.db")
VALUATION_YEAR = 2025
FORMS_DIR = Path("property-tax-appeal/forms")
BLANK_TEMPLATE = FORMS_DIR / "dr486_blank.pdf"

COUNTY_NAMES = {23: "Miami-Dade", 16: "Broward"}
# Values exactly as they appear in the form's county dropdown /Opt list
COUNTY_OPTS  = {23: "Dade ", 16: "Broward "}

# DOR use-code → DR-486 property type checkbox name
def _prop_type_checkbox(dor_uc: str) -> str:
    code = int(dor_uc.lstrip("0") or "0")
    if 40 <= code <= 49:
        return "Industrial and miscellaneous"
    if code == 3:
        return "Res 5 units"       # multifamily 10+ units → residential 5+
    return "Commercial"

ENV = dotenv_values(".env")
FIRM_NAME    = ENV.get("FIRM_NAME",    "Property Tax Appeal Services LLC")
FIRM_ADDRESS = ENV.get("FIRM_ADDRESS", "[FIRM ADDRESS — set FIRM_ADDRESS in .env]")
FIRM_PHONE   = ENV.get("FIRM_PHONE",   "[PHONE — set FIRM_PHONE in .env]")
FIRM_EMAIL   = ENV.get("FIRM_EMAIL",   "[EMAIL — set FIRM_EMAIL in .env]")


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def get_parcel(parcel_id: str, conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("""
        SELECT county_code, dor_use_code, just_value, assessed_value_school,
               sq_ft, year_built, owner_name, situs_addr1, situs_city, situs_zip
        FROM parcels
        WHERE parcel_id = ? AND assessment_year = ?
    """, (parcel_id, VALUATION_YEAR)).fetchone()
    if not row:
        return None
    return {
        "parcel_id":     parcel_id,
        "county_code":   row[0],
        "dor_use_code":  row[1],
        "just_value":    row[2],
        "sq_ft":         row[4],
        "year_built":    row[5],
        "owner_name":    (row[6] or "").title(),
        "situs_addr1":   (row[7] or "").title(),
        "situs_city":    (row[8] or "").title(),
        "situs_zip":     str(row[9] or "").strip(),
    }


def get_triage_value(parcel_id: str, conn: sqlite3.Connection) -> float | None:
    row = conn.execute(
        "SELECT estimated_value FROM triage WHERE parcel_id = ?", (parcel_id,)
    ).fetchone()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# AcroForm helpers
# ---------------------------------------------------------------------------

def _fix_text_field_font(writer) -> None:
    """
    Set /DA to Helvetica 8pt on every text field and enable NeedAppearances
    so the viewer regenerates appearances with the compact font instead of
    the form's original wide/monospace default.
    """
    from pypdf.generic import NameObject, BooleanObject, TextStringObject

    root = writer._root_object
    if "/AcroForm" not in root:
        return
    acroform = root["/AcroForm"].get_object()
    # Tell viewers to regenerate field appearances from /DA values
    acroform[NameObject("/NeedAppearances")] = BooleanObject(True)

    def _visit(field_ref):
        field = field_ref.get_object()
        ft = field.get("/FT")
        if ft == NameObject("/Tx"):
            # Use Helvetica 8pt — compact, proportional, always embedded
            field[NameObject("/DA")] = TextStringObject("/Helv 8 Tf 0 g")
        kids = field.get("/Kids")
        if kids:
            for kid in kids:
                _visit(kid)

    fields = acroform.get("/Fields", [])
    for f in fields:
        _visit(f)


# ---------------------------------------------------------------------------
# AcroForm fill mode (primary — uses official blank)
# ---------------------------------------------------------------------------

def generate_dr486_acroform(parcel: dict, supported_value: float | None,
                              output_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject

    county_opt = COUNTY_OPTS.get(parcel["county_code"], "")
    full_addr  = (f"{parcel['situs_addr1']}, {parcel['situs_city']}, "
                  f"FL {parcel['situs_zip']}")
    parcel_field = f"{parcel['parcel_id']} | {full_addr}"
    sup_str    = f"${supported_value:,.0f}" if supported_value else ""
    prop_type  = _prop_type_checkbox(parcel["dor_use_code"])
    year_suffix = str(VALUATION_YEAR)[-2:]   # '25' for 2025

    # Page 0 — Part 1 (petition info) + petition type + property type
    page0_fields: dict = {
        "Tax year 20":                               year_suffix,
        "County Combo Box4":                         county_opt,
        "Taxpayer name":                             parcel["owner_name"],
        "Representative":                            FIRM_NAME,
        "Mailing address for notices":               FIRM_ADDRESS,
        "Parcel ID and physical address or TPP account": parcel_field,
        "Phone":                                     FIRM_PHONE,
        "Email":                                     FIRM_EMAIL,
        "email":                                     NameObject("/On"),
        prop_type:                                   NameObject("/On"),
        "Real property value check one":             NameObject("/On"),
        "decrease":                                  NameObject("/On"),
        "Enter the time in minutes you think you need to present your case Most hearings take 15 minutes The VAB is not bound":
                                                     "15",
    }

    # Page 1 — Parts 2–5 (owner auth, rep qualification, authorization type)
    page1_fields: dict = {
        "I authorize the person I appoint in part 5 to have access to any confidential information related to this petition":
                                                     NameObject("/On"),
        "Print name":                                parcel["owner_name"],
        # Part 5 — compensated non-licensed rep with attached POA
        "I am a compensated representative not acting as one of the licensed representatives or employees listed in part 4 above":
                                                     NameObject("/On"),
        "Attached is a power of attorney that conforms to the requirements of Part II of Chapter 709 FS executed with the":
                                                     NameObject("/On"),
        "Print name_3":                              FIRM_NAME,
    }

    reader = PdfReader(str(BLANK_TEMPLATE))
    writer = PdfWriter()
    writer.append(reader)

    writer.update_page_form_field_values(
        writer.pages[0], page0_fields, auto_regenerate=False
    )
    if len(writer.pages) > 1:
        writer.update_page_form_field_values(
            writer.pages[1], page1_fields, auto_regenerate=False
        )

    _fix_text_field_font(writer)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "wb") as fh:
        writer.write(fh)


# ---------------------------------------------------------------------------
# Standalone mode (ReportLab fallback — no blank template required)
# ---------------------------------------------------------------------------

def generate_dr486_standalone(parcel: dict, supported_value: float | None,
                               output_path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph
    from reportlab.pdfgen import canvas as rl_canvas

    W, H = letter
    MARGIN = 0.6 * inch
    COL_W = W - 2 * MARGIN
    TITLE_FONT = "Helvetica-Bold"
    BODY_FONT  = "Helvetica"
    LIGHT_GRAY = colors.Color(0.85, 0.85, 0.85)
    MID_GRAY   = colors.Color(0.5, 0.5, 0.5)

    def _sec(c, x, y, w, text):
        h = 13
        c.setFillColor(LIGHT_GRAY)
        c.rect(x, y - h, w, h, fill=1, stroke=0)
        c.setFillColor(colors.black)
        c.setFont(TITLE_FONT, 8.5)
        c.drawString(x + 4, y - h + 3, text)
        return y - h - 6

    def _field(c, x, y, w, h, label, value):
        c.setStrokeColor(MID_GRAY)
        c.rect(x, y - h, w, h, stroke=1, fill=0)
        c.setFillColor(MID_GRAY)
        c.setFont(BODY_FONT, 7)
        c.drawString(x + 3, y - 8, label)
        c.setFillColor(colors.black)
        c.setFont(BODY_FONT, 9)
        c.drawString(x + 3, y - h + 4, value or "")

    def _cb(c, x, y, checked, label):
        c.setStrokeColor(colors.black)
        c.rect(x, y, 8, 8, stroke=1, fill=0)
        if checked:
            c.setFont(TITLE_FONT, 8)
            c.drawString(x + 1, y + 1, "X")
        c.setFont(BODY_FONT, 8)
        c.setFillColor(colors.black)
        c.drawString(x + 11, y + 1, label)

    def _hline(c, x, y, w):
        c.setStrokeColor(MID_GRAY)
        c.line(x, y, x + w, y)

    county_name = COUNTY_NAMES.get(parcel["county_code"], str(parcel["county_code"]))
    full_addr   = f"{parcel['situs_addr1']}, {parcel['situs_city']}, FL {parcel['situs_zip']}"
    jv_str      = f"${parcel['just_value']:,.0f}" if parcel.get("just_value") else ""
    sup_str     = f"${supported_value:,.0f}" if supported_value else "[see attached memo]"
    prop_type   = _prop_type_checkbox(parcel["dor_use_code"])

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=letter)
    c.setTitle(f"DR-486 Petition — {parcel['parcel_id']}")
    x0, y = MARGIN, H - MARGIN * 0.7

    c.setFont(TITLE_FONT, 11)
    c.drawCentredString(W / 2, y, "PETITION TO THE VALUE ADJUSTMENT BOARD")
    y -= 13
    c.setFont(BODY_FONT, 9)
    c.drawCentredString(W / 2, y,
        f"DR-486 — Tax Year {VALUATION_YEAR} — {county_name} County, Florida")
    y -= 16
    _hline(c, x0, y, COL_W)
    y -= 10

    fh = 28
    y = _sec(c, x0, y, COL_W, "PART I — PETITION INFORMATION")
    _field(c, x0, y, COL_W / 2, fh, "Taxpayer / Owner Name", parcel["owner_name"])
    _field(c, x0 + COL_W/2 + 3, y, COL_W/4 - 3, fh, "Tax Year", str(VALUATION_YEAR))
    _field(c, x0 + COL_W*3/4 + 3, y, COL_W/4 - 3, fh, "County", county_name)
    y -= fh + 4
    _field(c, x0, y, COL_W, fh, "Mailing Address for Notices (sent to representative)", FIRM_ADDRESS)
    y -= fh + 4
    _field(c, x0, y, COL_W * 0.6, fh,
           "Parcel / Folio ID | Property Address", f"{parcel['parcel_id']} | {full_addr}")
    _field(c, x0 + COL_W*0.6 + 3, y, COL_W * 0.2, fh, "Phone", FIRM_PHONE)
    _field(c, x0 + COL_W*0.8 + 6, y, COL_W * 0.2 - 6, fh, "Email", FIRM_EMAIL)
    y -= fh + 10

    y = _sec(c, x0, y, COL_W, "PART II — PROPERTY TYPE  (check one)")
    for checked, label in [
        (prop_type == "Commercial",               "Commercial"),
        (prop_type == "Industrial and miscellaneous", "Industrial and miscellaneous"),
        (prop_type == "Res 5 units",              "Residential 5+ units"),
        (False, "Other"),
    ]:
        _cb(c, x0, y, checked, label)
        y -= 13
    y -= 4

    y = _sec(c, x0, y, COL_W, "PART III — TYPE OF PETITION")
    _cb(c, x0, y, True,  f"Real property just/market value — requesting DECREASE from ${parcel['just_value']:,.0f} to {sup_str}")
    y -= 13
    _cb(c, x0, y, False, "Denial of exemption / classification / other")
    y -= 20

    y = _sec(c, x0, y, COL_W, "PART IV — OWNER AUTHORIZATION")
    grounds = (
        f"I authorize my representative in Part V to access confidential information. "
        f"I declare the information in this petition is true and correct. "
        f"The county's assessment of {jv_str} exceeds the market value of this property. "
        f"Market evidence supports a just value of approximately {sup_str}. "
        f"See attached evidence memorandum."
    )
    style = ParagraphStyle("b", fontName=BODY_FONT, fontSize=8, leading=11)
    p = Paragraph(grounds, style)
    pw, ph = p.wrap(COL_W - 6, 60)
    c.setStrokeColor(MID_GRAY); c.rect(x0, y - ph - 8, COL_W, ph + 8, stroke=1, fill=0)
    p.drawOn(c, x0 + 3, y - ph - 4)
    y -= ph + 18
    _hline(c, x0, y, COL_W * 0.5)
    _hline(c, x0 + COL_W * 0.55, y, COL_W * 0.35)
    y -= 10
    c.setFont(BODY_FONT, 7)
    c.drawString(x0, y, "Owner Signature (leave blank — owner signs)")
    c.drawString(x0 + COL_W * 0.55, y, "Date")
    y -= 5
    c.setFont(BODY_FONT, 9)
    c.drawString(x0, y - 13, parcel["owner_name"])
    y -= 25

    y = _sec(c, x0, y, COL_W, "PART V — REPRESENTATIVE (compensated, DR-486POA attached)")
    _field(c, x0, y, COL_W / 2, fh, "Representative Name", FIRM_NAME)
    _field(c, x0 + COL_W/2 + 3, y, COL_W/4 - 3, fh, "Phone", FIRM_PHONE)
    _field(c, x0 + COL_W*3/4 + 3, y, COL_W/4 - 3, fh, "Email", FIRM_EMAIL)
    y -= fh + 4
    _field(c, x0, y, COL_W, fh, "Representative Address", FIRM_ADDRESS)
    y -= fh + 10

    _hline(c, x0, y, COL_W)
    y -= 9
    c.setFont(BODY_FONT, 6.5)
    c.setFillColor(MID_GRAY)
    c.drawCentredString(W / 2, y,
        f"DR-486 (Rev. 01/23) — {FIRM_NAME} | {parcel['parcel_id']} | Year {VALUATION_YEAR}")
    c.save()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(buf.getvalue())


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def generate(parcel_id: str, conn: sqlite3.Connection,
             supported_value: float | None = None,
             output_path: Path | None = None) -> Path:
    parcel = get_parcel(parcel_id, conn)
    if not parcel:
        raise ValueError(f"Parcel {parcel_id} not found for {VALUATION_YEAR}")

    if supported_value is None:
        supported_value = get_triage_value(parcel_id, conn)

    if output_path is None:
        output_path = Path(f".tmp/dr486_{parcel_id}.pdf")

    if BLANK_TEMPLATE.exists():
        generate_dr486_acroform(parcel, supported_value, output_path)
        print(f"  [acroform] {output_path}")
    else:
        generate_dr486_standalone(parcel, supported_value, output_path)
        print(f"  [standalone] {output_path}")

    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate pre-filled DR-486.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("parcel_id", nargs="?")
    group.add_argument("--batch", action="store_true")

    parser.add_argument("--supported", type=float)
    parser.add_argument("--output")
    parser.add_argument("--output-dir", default=".tmp/petitions")
    parser.add_argument("--min-class", default="strong",
                        choices=["priority", "strong", "moderate"])

    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"ERROR: database not found at {DB_PATH}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)

    if args.parcel_id:
        out = Path(args.output) if args.output else None
        path = generate(args.parcel_id, conn, supported_value=args.supported,
                        output_path=out)
        print(f"Generated: {path}")
    else:
        blocked = set()
        qa_path = Path(".tmp/qa_report.csv")
        if qa_path.exists():
            with open(qa_path, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    if row["status"] == "BLOCK":
                        blocked.add(row["parcel_id"])
            print(f"QA: {len(blocked)} blocked parcels excluded")

        ordered = ["priority", "strong", "moderate"]
        eligible = ordered[:ordered.index(args.min_class) + 1]
        placeholders = ",".join("?" for _ in eligible)
        rows = conn.execute(
            f"SELECT parcel_id FROM triage WHERE triage_class IN ({placeholders}) "
            f"ORDER BY triage_class ASC, delta_pct DESC",
            eligible
        ).fetchall()

        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        n_ok = n_skip = n_err = 0
        for (pid,) in rows:
            if pid in blocked:
                n_skip += 1
                continue
            try:
                generate(pid, conn, output_path=out_dir / f"dr486_{pid}.pdf")
                n_ok += 1
            except Exception as e:
                print(f"  ERROR {pid}: {e}", file=sys.stderr)
                n_err += 1

        print(f"\nBatch: {n_ok} generated, {n_skip} skipped, {n_err} errors")

    conn.close()


if __name__ == "__main__":
    main()
