"""
Generate a pre-filled DR-486POA Designation of Authorized Representative.

The DR-486POA authorizes the firm to represent the property owner at the VAB.
The owner must sign and have it notarized. This script pre-fills everything
except signatures and notary details.

Firm info from .env: FIRM_NAME, FIRM_ADDRESS, FIRM_PHONE, FIRM_EMAIL

Two render modes (auto-selected):
  AcroForm (primary): fills official blank at property-tax-appeal/forms/dr486poa_blank.pdf
  Standalone (fallback): generates DR-486POA-compliant form with ReportLab

Usage:
    python execution/generate_dr486poa.py <parcel_id>
    python execution/generate_dr486poa.py <parcel_id> --output .tmp/test_poa.pdf
    python execution/generate_dr486poa.py --batch --min-class strong
    python execution/generate_dr486poa.py --batch --output-dir .tmp/petitions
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
BLANK_TEMPLATE = FORMS_DIR / "dr486poa_blank.pdf"

COUNTY_NAMES = {23: "Miami-Dade", 16: "Broward"}
COUNTY_OPTS  = {23: "Dade ", 16: "Broward "}

ENV = dotenv_values(".env")
FIRM_NAME    = ENV.get("FIRM_NAME",    "Property Tax Appeal Services LLC")
FIRM_ADDRESS = ENV.get("FIRM_ADDRESS", "[FIRM ADDRESS — set FIRM_ADDRESS in .env]")
FIRM_PHONE   = ENV.get("FIRM_PHONE",   "[PHONE — set FIRM_PHONE in .env]")
FIRM_EMAIL   = ENV.get("FIRM_EMAIL",   "[EMAIL — set FIRM_EMAIL in .env]")

# The POA can hold up to 8 parcel IDs in named fields
_PARCEL_FIELD_NAMES = [
    "Parcel IDAccount",
    "Parcel IDAccount_2",
    "Parcel IDAccount_3",
    "Parcel IDAccount_4",
    "Parcel IDAccount_5",
    "Parcel IDAccount_6",
    "Parcel IDAccount_7",
    "Parcel IDAccount_8",
]


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def get_parcel(parcel_id: str, conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("""
        SELECT county_code, dor_use_code, just_value, owner_name,
               situs_addr1, situs_city, situs_zip
        FROM parcels
        WHERE parcel_id = ? AND assessment_year = ?
    """, (parcel_id, VALUATION_YEAR)).fetchone()
    if not row:
        return None
    return {
        "parcel_id":   parcel_id,
        "county_code": row[0],
        "dor_use_code":row[1],
        "just_value":  row[2],
        "owner_name":  (row[3] or "").title(),
        "situs_addr1": (row[4] or "").title(),
        "situs_city":  (row[5] or "").title(),
        "situs_zip":   str(row[6] or "").strip(),
    }


def get_owner_parcels(owner_name_raw: str, county_code: int,
                       conn: sqlite3.Connection) -> list[str]:
    """Return parcel IDs for same owner + county that are triage-eligible."""
    rows = conn.execute("""
        SELECT DISTINCT p.parcel_id
        FROM parcels p
        JOIN triage t ON p.parcel_id = t.parcel_id
        WHERE p.owner_name = ? AND p.county_code = ? AND p.assessment_year = ?
          AND t.triage_class IN ('priority','strong','moderate','weak')
        ORDER BY p.just_value DESC
    """, (owner_name_raw.upper(), county_code, VALUATION_YEAR)).fetchall()
    return [r[0] for r in rows]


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
    acroform[NameObject("/NeedAppearances")] = BooleanObject(True)

    def _visit(field_ref):
        field = field_ref.get_object()
        ft = field.get("/FT")
        if ft == NameObject("/Tx"):
            field[NameObject("/DA")] = TextStringObject("/Helv 8 Tf 0 g")
        kids = field.get("/Kids")
        if kids:
            for kid in kids:
                _visit(kid)

    for f in acroform.get("/Fields", []):
        _visit(f)


# ---------------------------------------------------------------------------
# AcroForm fill mode
# ---------------------------------------------------------------------------

def generate_dr486poa_acroform(parcel: dict, parcel_ids: list[str],
                                 output_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject

    county_opt  = COUNTY_OPTS.get(parcel["county_code"], "")
    year_suffix = str(VALUATION_YEAR)[-2:]

    fields: dict = {
        # Authorization sentence fields
        "evidence and testimony and act on my behalf in any lawful way before the":
                                        parcel["owner_name"],
        "name as my attorneyinfact to present":
                                        FIRM_NAME,
        # County + year
        "County Combo Box3":            county_opt,
        "Text3":                        year_suffix,
        # Parcel IDs (fill as many slots as we have parcels)
        **{_PARCEL_FIELD_NAMES[i]: pid
           for i, pid in enumerate(parcel_ids[:8])},
        # Multiple parcels checkbox
        "parcels or accounts":          NameObject("/On") if len(parcel_ids) > 1 else "",
        # Owner prints name
        "Print name":                   parcel["owner_name"],
        # Notary county
        "County Combo Box4":            county_opt,
        # Notary date (year only — leave day/month for notary)
        "year by":                      str(VALUATION_YEAR),
        # Owner name repeated for notary acknowledgment
        "who signed in the presence of the witnesses": parcel["owner_name"],
    }

    reader = PdfReader(str(BLANK_TEMPLATE))
    writer = PdfWriter()
    writer.append(reader)
    writer.update_page_form_field_values(
        writer.pages[0], fields, auto_regenerate=False
    )
    _fix_text_field_font(writer)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "wb") as fh:
        writer.write(fh)


# ---------------------------------------------------------------------------
# Standalone mode (ReportLab fallback)
# ---------------------------------------------------------------------------

def generate_dr486poa_standalone(parcel: dict, parcel_ids: list[str],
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

    def _hline(c, x, y, w):
        c.setStrokeColor(MID_GRAY)
        c.line(x, y, x + w, y)

    county_name = COUNTY_NAMES.get(parcel["county_code"], str(parcel["county_code"]))
    full_addr   = f"{parcel['situs_addr1']}, {parcel['situs_city']}, FL {parcel['situs_zip']}"

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=letter)
    c.setTitle(f"DR-486POA — {parcel['owner_name']}")
    x0, y = MARGIN, H - MARGIN * 0.7

    c.setFont(TITLE_FONT, 11)
    c.drawCentredString(W / 2, y, "DESIGNATION OF AUTHORIZED REPRESENTATIVE")
    y -= 13
    c.setFont(BODY_FONT, 9)
    c.drawCentredString(W / 2, y,
        f"DR-486POA — Tax Year {VALUATION_YEAR} — {county_name} County, Florida")
    y -= 7
    c.setFont(BODY_FONT, 7)
    c.drawCentredString(W / 2, y, "Section 194.034, Florida Statutes | Rule 12D-9.014, F.A.C.")
    y -= 14
    _hline(c, x0, y, COL_W)
    y -= 10

    fh = 28
    y = _sec(c, x0, y, COL_W, "PART I — PROPERTY OWNER INFORMATION")
    _field(c, x0, y, COL_W, fh, "Property Owner Name (as on tax roll)", parcel["owner_name"])
    y -= fh + 4
    _field(c, x0, y, COL_W, fh, "Property Owner Mailing Address", full_addr)
    y -= fh + 4
    _field(c, x0,              y, COL_W/3, fh, "City", parcel["situs_city"])
    _field(c, x0+COL_W/3+3,   y, COL_W/6, fh, "State", "FL")
    _field(c, x0+COL_W/2+3,   y, COL_W/6, fh, "ZIP", parcel["situs_zip"])
    _field(c, x0+COL_W*2/3+6, y, COL_W/3-6, fh, "County", county_name)
    y -= fh + 10

    y = _sec(c, x0, y, COL_W, "PART II — PROPERTY(IES) COVERED")
    # Table
    col_x = [x0, x0 + COL_W*0.4, x0 + COL_W*0.75]
    row_h = 14
    c.setFillColor(LIGHT_GRAY)
    c.rect(x0, y - row_h, COL_W, row_h, fill=1, stroke=0)
    c.setFillColor(colors.black)
    c.setFont(TITLE_FONT, 7.5)
    for cx, hdr in zip(col_x, ["Parcel / Folio Number", "Property Address", "Just Value"]):
        c.drawString(cx + 2, y - row_h + 4, hdr)
    c.setStrokeColor(MID_GRAY)
    c.rect(x0, y - row_h, COL_W, row_h, stroke=1, fill=0)
    y -= row_h

    c.setFont(BODY_FONT, 8)
    for i, pid in enumerate(parcel_ids):
        bg = colors.white if i % 2 == 0 else colors.Color(0.95, 0.95, 0.95)
        c.setFillColor(bg)
        c.rect(x0, y - row_h, COL_W, row_h, fill=1, stroke=0)
        c.setFillColor(colors.black)
        p_row = get_parcel(pid, None) if pid != parcel["parcel_id"] else parcel
        jv_str = f"${p_row['just_value']:,.0f}" if p_row and p_row.get("just_value") else ""
        addr   = (p_row["situs_addr1"] if p_row else "")[:40]
        c.drawString(col_x[0] + 2, y - row_h + 4, pid)
        c.drawString(col_x[1] + 2, y - row_h + 4, addr)
        c.drawString(col_x[2] + 2, y - row_h + 4, jv_str)
        c.setStrokeColor(MID_GRAY)
        c.rect(x0, y - row_h, COL_W, row_h, stroke=1, fill=0)
        y -= row_h
        if y < 3.5 * inch:
            c.showPage(); y = H - MARGIN
    y -= 10

    y = _sec(c, x0, y, COL_W, "PART III — AUTHORIZED REPRESENTATIVE")
    _field(c, x0, y, COL_W*0.55, fh, "Representative Name", FIRM_NAME)
    _field(c, x0+COL_W*0.55+3, y, COL_W*0.25, fh, "Phone", FIRM_PHONE)
    _field(c, x0+COL_W*0.80+6, y, COL_W*0.20-6, fh, "Email", FIRM_EMAIL)
    y -= fh + 4
    _field(c, x0, y, COL_W, fh, "Representative Address", FIRM_ADDRESS)
    y -= fh + 10

    # Authorization text
    auth = (
        f"I, {parcel['owner_name']}, hereby designate {FIRM_NAME} as my authorized representative "
        f"and attorney-in-fact to present evidence and testimony and act on my behalf in any lawful "
        f"way before the {county_name} County Value Adjustment Board for tax year {VALUATION_YEAR}, "
        f"for the property(ies) listed in Part II above. I authorize access to any confidential "
        f"information related to this petition. I certify this is true and correct."
    )
    y = _sec(c, x0, y, COL_W, "PART IV — AUTHORIZATION")
    style = ParagraphStyle("a", fontName=BODY_FONT, fontSize=8, leading=11)
    p = Paragraph(auth, style)
    pw, ph = p.wrap(COL_W - 6, 60)
    c.setStrokeColor(MID_GRAY)
    c.rect(x0, y - ph - 8, COL_W, ph + 8, stroke=1, fill=0)
    c.setFillColor(colors.black)
    p.drawOn(c, x0 + 3, y - ph - 4)
    y -= ph + 18

    sw = COL_W * 0.55
    _hline(c, x0, y, sw); _hline(c, x0 + sw + 15, y, COL_W * 0.35)
    y -= 10
    c.setFont(BODY_FONT, 7)
    c.drawString(x0, y, "Signature of Property Owner")
    c.drawString(x0 + sw + 15, y, "Date")
    y -= 5
    c.setFont(BODY_FONT, 9); c.drawString(x0, y - 12, parcel["owner_name"])
    y -= 25

    # Notary block
    c.setFont(TITLE_FONT, 7.5); c.drawString(x0, y, "NOTARY ACKNOWLEDGMENT")
    y -= 12
    notary = (
        f"State of Florida, County of {county_name}. The foregoing instrument was acknowledged "
        f"before me this ____ day of __________, {VALUATION_YEAR}, by "
        f"{parcel['owner_name']}, who is personally known to me or produced "
        f"__________________________ as identification."
    )
    style2 = ParagraphStyle("n", fontName=BODY_FONT, fontSize=7.5, leading=11)
    p2 = Paragraph(notary, style2)
    pw2, ph2 = p2.wrap(COL_W - 6, 50)
    c.setStrokeColor(MID_GRAY)
    c.rect(x0, y - ph2 - 8, COL_W, ph2 + 8, stroke=1, fill=0)
    c.setFillColor(colors.black); p2.drawOn(c, x0 + 3, y - ph2 - 4)
    y -= ph2 + 18
    _hline(c, x0, y, sw); _hline(c, x0 + sw + 15, y, COL_W * 0.35)
    y -= 10
    c.setFont(BODY_FONT, 7)
    c.drawString(x0, y, "Notary Signature / Commission #")
    c.drawString(x0 + sw + 15, y, "Commission Expires")
    y -= 20

    _hline(c, x0, y, COL_W)
    y -= 9
    c.setFont(BODY_FONT, 6.5)
    c.setFillColor(MID_GRAY)
    c.drawCentredString(W / 2, y,
        f"DR-486POA (Rev. 01/23) — {FIRM_NAME} | Owner: {parcel['owner_name']} | "
        f"Tax Year: {VALUATION_YEAR}")
    c.save()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(buf.getvalue())


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def generate(parcel_id: str, conn: sqlite3.Connection,
             output_path: Path | None = None) -> Path:
    parcel = get_parcel(parcel_id, conn)
    if not parcel:
        raise ValueError(f"Parcel {parcel_id} not found for {VALUATION_YEAR}")

    parcel_ids = get_owner_parcels(parcel["owner_name"], parcel["county_code"], conn)
    if not parcel_ids:
        parcel_ids = [parcel_id]

    if output_path is None:
        safe_owner = parcel["owner_name"].replace(" ", "_").replace("/", "_")[:25]
        output_path = Path(f".tmp/dr486poa_{safe_owner}_{parcel_id}.pdf")

    if BLANK_TEMPLATE.exists():
        generate_dr486poa_acroform(parcel, parcel_ids, output_path)
        print(f"  [acroform] {output_path}  ({len(parcel_ids)} parcel(s))")
    else:
        generate_dr486poa_standalone(parcel, parcel_ids, output_path)
        print(f"  [standalone] {output_path}  ({len(parcel_ids)} parcel(s))")

    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate pre-filled DR-486POA.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("parcel_id", nargs="?")
    group.add_argument("--batch", action="store_true")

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
        path = generate(args.parcel_id, conn, output_path=out)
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

        # One POA per unique owner (covers all their parcels)
        seen: set[tuple] = set()
        n_ok = n_skip = n_dup = n_err = 0
        for (pid,) in rows:
            if pid in blocked:
                n_skip += 1
                continue
            try:
                p = get_parcel(pid, conn)
                if not p:
                    n_err += 1
                    continue
                key = (p["owner_name"], p["county_code"])
                if key in seen:
                    n_dup += 1
                    continue
                seen.add(key)
                generate(pid, conn, output_path=out_dir / f"dr486poa_{pid}.pdf")
                n_ok += 1
            except Exception as e:
                print(f"  ERROR {pid}: {e}", file=sys.stderr)
                n_err += 1

        print(f"\nBatch: {n_ok} POAs generated, {n_skip} skipped, "
              f"{n_dup} deduped (same owner), {n_err} errors")

    conn.close()


if __name__ == "__main__":
    main()
