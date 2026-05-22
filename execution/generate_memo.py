"""
Generate an evidence memo PDF for FL property tax appeal VAB submissions.

Sections:
  Cover  — title bar, 4-cell metric banner, subject facts + Street View photo
  Page 2 — Mapbox comparables map + comparable sales grid
  Cond.  — income approach + sensitivity table (if income data present)
  Final  — reconciliation narrative + conclusion + appeal position + flags
  Exhibit A — owner-provided photos (conditional, last page)

Footer on every page: {FIRM_NAME} | Confidential — VAB | {parcel_id} | Page N

Usage:
    python execution/generate_memo.py <parcel_id> [--output PATH] [--photos DIR] [--noi FLOAT]
    python execution/generate_memo.py --batch [--min-class strong] [--output-dir .tmp/memos] [--skip-no-value]

Environment (.env):
    MAPBOX_TOKEN        — Mapbox access token (optional; text-table fallback if absent)
    GOOGLE_MAPS_API_KEY — Google Street View key (optional; placeholder box if absent)
    FIRM_NAME           — Display name in footers
"""

import argparse
import io
import sqlite3
import sys
import statistics
import urllib.request
import urllib.error
from pathlib import Path
from typing import Optional

from dotenv import dotenv_values
from reportlab.lib.colors import Color, white, black
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph
from reportlab.lib.styles import ParagraphStyle

sys.path.insert(0, str(Path(__file__).parent))
from valuation_engine import run_full_valuation

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DB_PATH = Path(".tmp/parcels.db")
VALUATION_YEAR = 2025
OUTPUT_DIR = Path(".tmp")
MEMOS_DIR = Path(".tmp/memos")
PHOTOS_BASE = Path(".tmp/photos")

W_PAGE, H_PAGE = LETTER          # 612 × 792 pt
MARGIN = 36                       # 0.5 inch
W = W_PAGE - 2 * MARGIN           # 540 pt usable width
FOOTER_H = 18

STEEL_BLUE = Color(0.27, 0.51, 0.71)
LIGHT_GRAY = Color(0.93, 0.93, 0.93)
MID_GRAY   = Color(0.55, 0.55, 0.55)
ALERT_RED  = Color(0.75, 0.15, 0.15)
DARK_GREEN = Color(0.10, 0.50, 0.10)

ROW_H  = 14   # table row height (pt)
SEC_H  = 16   # section bar height (pt)

# Comp grid columns: (label, width_pt, align)
COMP_COLS = [
    ("#",          20, "center"),
    ("Address",   128, "left"),
    ("Sale Date",  48, "center"),
    ("Sale Price", 62, "right"),
    ("Sq Ft",      52, "right"),
    ("$/Sq Ft",    48, "right"),
    ("Distance",   55, "center"),
    ("Pass",       28, "center"),
    ("Score",      35, "right"),
    ("Tier",       19, "center"),
]
COMP_GRID_W = sum(c[1] for c in COMP_COLS)   # 495 pt

COUNTY_NAMES = {23: "Miami-Dade", 16: "Broward"}
TRIAGE_ORDER = ["priority", "strong", "moderate"]

ENV          = dotenv_values(".env")
FIRM_NAME    = ENV.get("FIRM_NAME",    "Property Tax Appeal Services LLC")
MAPBOX_TOKEN = ENV.get("MAPBOX_TOKEN", "")
GOOGLE_KEY   = ENV.get("GOOGLE_MAPS_API_KEY", "")


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def _dollar(v) -> str:
    return f"${v:,.0f}" if v is not None else "—"

def _pct(v) -> str:
    return f"{v:+.1f}%" if v is not None else "—"


# ---------------------------------------------------------------------------
# Drawing primitives
# ---------------------------------------------------------------------------

def _sec_bar(c: canvas.Canvas, x: float, y: float, w: float,
             text: str, font_size: float = 8.5) -> float:
    """Steel-blue section header bar. Returns new y below bar + 4pt gap."""
    c.setFillColor(STEEL_BLUE)
    c.rect(x, y - SEC_H, w, SEC_H, fill=1, stroke=0)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", font_size)
    c.drawString(x + 4, y - SEC_H + (SEC_H - font_size) / 2 + 1, text)
    return y - SEC_H - 4


def _hline(c: canvas.Canvas, x: float, y: float, w: float,
           color: Color = None) -> None:
    c.setStrokeColor(color or MID_GRAY)
    c.setLineWidth(0.5)
    c.line(x, y, x + w, y)


def _footer(c: canvas.Canvas, x0: float, parcel_id: str, page_num: int) -> None:
    y = MARGIN - 4
    _hline(c, x0, y + FOOTER_H, W)
    c.setFont("Helvetica", 7)
    c.setFillColor(MID_GRAY)
    c.drawString(x0, y + 4,
                 f"{FIRM_NAME}  |  Confidential — VAB submission  |  {parcel_id}")
    c.drawRightString(x0 + W, y + 4, f"Page {page_num}")


def _maybe_newpage(c: canvas.Canvas, y: float, min_remaining: float,
                   x0: float, parcel_id: str, page_counter: list) -> float:
    """If less than min_remaining pt above bottom margin, flush and return top of new page."""
    if y - MARGIN >= min_remaining:
        return y
    _footer(c, x0, parcel_id, page_counter[0])
    c.showPage()
    page_counter[0] += 1
    return H_PAGE - MARGIN


def _wrap_paragraph(c: canvas.Canvas, text: str, x: float, y: float,
                    w: float, font: str = "Helvetica", size: float = 8.5,
                    leading: float = 12, color: Color = None) -> float:
    """Wrapped text via Platypus Paragraph.drawOn(). Returns new y below text."""
    style = ParagraphStyle(
        "wrap",
        fontName=font,
        fontSize=size,
        leading=leading,
        textColor=color or black,
    )
    para = Paragraph(text, style)
    _, h = para.wrap(w, 10000)
    para.drawOn(c, x, y - h)
    return y - h - 4


# ---------------------------------------------------------------------------
# API fetchers
# ---------------------------------------------------------------------------

def _fetch_street_view(lat: float, lon: float, api_key: str) -> Optional[bytes]:
    if not api_key or lat is None or lon is None:
        return None
    url = (f"https://maps.googleapis.com/maps/api/streetview"
           f"?size=400x300&location={lat},{lon}&key={api_key}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "TaxAppealMemo/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = resp.read()
        # Tiny response = no imagery placeholder
        return data if len(data) > 10_000 else None
    except Exception as e:
        print(f"  [Street View] fetch failed: {e}")
        return None


def _fetch_mapbox_map(subject, comps: list, token: str) -> Optional[bytes]:
    if not token or subject.lat is None or subject.lon is None:
        return None
    markers = [f"pin-l+ff0000({subject.lon:.5f},{subject.lat:.5f})"]
    for comp in comps[:5]:
        if comp.lat is not None and comp.lon is not None:
            markers.append(f"pin-s+4482b6({comp.lon:.5f},{comp.lat:.5f})")
    if len(markers) == 1:   # no comp coords
        return None
    overlay = ",".join(markers)
    url = (f"https://api.mapbox.com/styles/v1/mapbox/streets-v12/static/"
           f"{overlay}/auto/800x400@2x?access_token={token}&padding=50")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "TaxAppealMemo/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read()
    except Exception as e:
        print(f"  [Mapbox] fetch failed: {e}")
        return None


# ---------------------------------------------------------------------------
# Section renderers
# ---------------------------------------------------------------------------

def _draw_header_bar(c: canvas.Canvas, x0: float, y: float,
                     parcel_id: str, county_name: str) -> float:
    bar_h = 28
    c.setFillColor(STEEL_BLUE)
    c.rect(x0, y - bar_h, W, bar_h, fill=1, stroke=0)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(x0 + 6, y - 14, "EVIDENCE MEMORANDUM — VALUE ADJUSTMENT BOARD")
    c.setFont("Helvetica", 8)
    c.drawString(x0 + 6, y - 24,
                 f"Tax Year {VALUATION_YEAR}  |  {county_name} County, Florida  |  Parcel: {parcel_id}")
    return y - bar_h - 6


def _draw_metric_banner(c: canvas.Canvas, x0: float, y: float, vr: dict) -> float:
    """4-cell banner: ASSESSED | SUPPORTED | DELTA | CONFIDENCE."""
    banner_h = 46
    cell_w = W / 4
    subject   = vr["subject"]
    assessed  = subject.just_value
    supported = vr.get("reconciled_value")
    delta_pct = vr.get("delta_vs_assessed_pct")
    delta_d   = vr.get("delta_vs_assessed_dollars")
    conf_raw  = vr.get("confidence", "low")
    confidence = conf_raw.upper()

    delta_str = (f"{delta_pct:+.1f}% / {_dollar(delta_d)}"
                 if delta_pct is not None else "N/A")

    labels = ["ASSESSED VALUE", "SUPPORTED VALUE", "DELTA", "CONFIDENCE"]
    values = [
        _dollar(assessed),
        _dollar(supported) if supported else "N/A",
        delta_str,
        confidence,
    ]

    conf_color = {"HIGH": STEEL_BLUE, "MEDIUM": DARK_GREEN, "LOW": ALERT_RED}.get(confidence, black)

    for i, (label, val) in enumerate(zip(labels, values)):
        cx = x0 + i * cell_w
        c.setStrokeColor(MID_GRAY)
        c.setLineWidth(0.5)
        c.rect(cx, y - banner_h, cell_w, banner_h, fill=0, stroke=1)

        c.setFont("Helvetica-Bold", 7)
        c.setFillColor(MID_GRAY)
        c.drawCentredString(cx + cell_w / 2, y - 11, label)

        # Value color
        if i == 2:   # DELTA
            vcolor = ALERT_RED if (delta_pct is not None and delta_pct <= 0) else black
        elif i == 3:  # CONFIDENCE
            vcolor = conf_color
        else:
            vcolor = black

        c.setFillColor(vcolor)
        # Shrink font for long values
        font_size = 13 if (i in (0, 1) and len(val) > 10) else 14
        if i == 2:
            font_size = 11
        c.setFont("Helvetica-Bold", font_size)
        c.drawCentredString(cx + cell_w / 2, y - banner_h + 13, val)

    return y - banner_h - 6


def _draw_photo_placeholder(c: canvas.Canvas, x: float, y: float,
                             w: float, h: float) -> None:
    c.setStrokeColor(MID_GRAY)
    c.setFillColor(LIGHT_GRAY)
    c.setLineWidth(0.5)
    c.rect(x, y, w, h, fill=1, stroke=1)
    c.setFont("Helvetica", 7)
    c.setFillColor(MID_GRAY)
    c.drawCentredString(x + w / 2, y + h / 2 + 6,  "Street view imagery unavailable")
    c.drawCentredString(x + w / 2, y + h / 2 - 6,  "— attach property photograph —")


def _draw_cover_row(c: canvas.Canvas, x0: float, y: float,
                    subject, vr: dict, street_view_png: Optional[bytes]) -> float:
    """Left 55%: subject facts table. Right 42%: Street View photo."""
    left_w  = W * 0.55
    right_w = W * 0.42
    right_x = x0 + W - right_w

    y = _sec_bar(c, x0, y, W, "SUBJECT PROPERTY")
    start_y = y

    # --- LEFT: subject facts ---
    sc = vr.get("sales_comparison")
    delta_pct   = vr.get("delta_vs_assessed_pct")
    yoy         = vr.get("yoy_jump_pct")
    assessed_ppsf = (subject.just_value / subject.sq_ft
                     if subject.sq_ft and subject.just_value else None)
    market_ppsf  = sc["median_ppsf"] if sc else None
    county_name  = COUNTY_NAMES.get(subject.county_code, f"County {subject.county_code}")

    rows = [
        ("Address",             f"{subject.situs_addr1}, {subject.situs_city}"),
        ("Parcel ID",           subject.parcel_id),
        ("County",              county_name),
        ("Use Code",            subject.dor_use_code),
        ("Sq Ft (bldg)",        f"{subject.sq_ft:,.0f}" if subject.sq_ft else "—"),
        ("Year Built",          str(subject.year_built) if subject.year_built else "—"),
        ("Assessed Value",      _dollar(subject.just_value)),
        ("Assessed $/sqft",     f"${assessed_ppsf:.2f}" if assessed_ppsf else "—"),
        ("Market $/sqft",       f"${market_ppsf:.2f}" if market_ppsf else "—"),
        ("Delta vs Market",     _pct(delta_pct)),
        ("YoY Assessment Jump", f"{yoy:+.1f}%" if yoy is not None else "—"),
    ]

    label_x_w = 115
    ly = start_y - 2
    for label, val in rows:
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(black)
        c.drawString(x0, ly, f"{label}:")
        # Special colors
        if label == "Delta vs Market" and delta_pct is not None:
            c.setFillColor(ALERT_RED if delta_pct <= 0 else DARK_GREEN)
        elif label == "YoY Assessment Jump" and yoy and yoy > 20:
            c.setFillColor(ALERT_RED)
        else:
            c.setFillColor(black)
        c.setFont("Helvetica", 8)
        c.drawString(x0 + label_x_w, ly, val)
        ly -= ROW_H

    # --- RIGHT: Street View photo ---
    photo_h = right_w * 0.75   # 4:3 aspect
    photo_y_top = start_y - 2

    if street_view_png:
        try:
            img = ImageReader(io.BytesIO(street_view_png))
            c.drawImage(img, right_x, photo_y_top - photo_h,
                        width=right_w, height=photo_h,
                        preserveAspectRatio=True, anchor="nw")
        except Exception:
            _draw_photo_placeholder(c, right_x, photo_y_top - photo_h, right_w, photo_h)
    else:
        _draw_photo_placeholder(c, right_x, photo_y_top - photo_h, right_w, photo_h)

    c.setFont("Helvetica", 6.5)
    c.setFillColor(MID_GRAY)
    c.drawCentredString(right_x + right_w / 2, photo_y_top - photo_h - 9,
                        "Google Street View")

    end_y = min(ly, photo_y_top - photo_h - 18)
    return end_y - 4


def _draw_comp_map_legend(c: canvas.Canvas, x0: float, y: float,
                           comps: list) -> float:
    active = [comp for comp in comps[:5]
              if not comp.is_outlier and comp.lat is not None]
    if not active:
        return y
    c.setFont("Helvetica", 7)
    c.setFillColor(MID_GRAY)
    c.drawString(x0, y - 10,
                 "Map pins:  ● Subject (red, large)   ● Comps (steel blue, numbered 1–N)")
    y -= 14

    col_w = [20, 200, 80]
    headers = ["#", "Address", "Distance"]
    cx = x0
    c.setFont("Helvetica-Bold", 7)
    c.setFillColor(black)
    for hdr, cw in zip(headers, col_w):
        c.drawString(cx + 2, y - ROW_H + 3, hdr)
        cx += cw
    _hline(c, x0, y - ROW_H, sum(col_w))
    y -= ROW_H

    for i, comp in enumerate(active, 1):
        cx = x0
        c.setFont("Helvetica", 7)
        c.setFillColor(black)
        for val, cw in zip(
            [str(i), f"{comp.situs_addr1[:30]}, {comp.situs_city}", comp.distance_proxy],
            col_w,
        ):
            c.drawString(cx + 2, y - ROW_H + 3, val)
            cx += cw
        y -= ROW_H

    return y - 4


def _draw_comp_proximity_table(c: canvas.Canvas, x0: float, y: float,
                                comps: list) -> float:
    """Text fallback when MAPBOX_TOKEN is absent."""
    c.setFont("Helvetica", 7.5)
    c.setFillColor(MID_GRAY)
    c.drawString(x0, y - 10,
                 "Comparables map unavailable (no MAPBOX_TOKEN). Proximity table:")
    y -= 14

    col_w = [20, 200, 80, 65]
    headers = ["#", "Address", "Distance", "$/Sq Ft"]
    cx = x0
    c.setFont("Helvetica-Bold", 7.5)
    c.setFillColor(black)
    for hdr, cw in zip(headers, col_w):
        c.drawString(cx + 2, y - ROW_H + 3, hdr)
        cx += cw
    _hline(c, x0, y - ROW_H, sum(col_w))
    y -= ROW_H

    active = [comp for comp in comps[:5] if not comp.is_outlier]
    for i, comp in enumerate(active, 1):
        cx = x0
        c.setFont("Helvetica", 7.5)
        c.setFillColor(black)
        for val, cw in zip(
            [str(i),
             f"{comp.situs_addr1[:30]}, {comp.situs_city}",
             comp.distance_proxy,
             f"${comp.price_per_sqft:.2f}"],
            col_w,
        ):
            c.drawString(cx + 2, y - ROW_H + 3, val)
            cx += cw
        y -= ROW_H

    return y - 4


def _draw_comp_map(c: canvas.Canvas, x0: float, y: float,
                   mapbox_png: Optional[bytes], comps: list, subject) -> float:
    y = _sec_bar(c, x0, y, W, "COMPARABLE SALES — LOCATION MAP")

    if mapbox_png:
        map_h = W * 0.5   # 270 pt tall for 540 pt wide (800×400 @2x → 2:1 ratio)
        try:
            img = ImageReader(io.BytesIO(mapbox_png))
            c.drawImage(img, x0, y - map_h, width=W, height=map_h,
                        preserveAspectRatio=False)
            y = y - map_h - 4
            y = _draw_comp_map_legend(c, x0, y, comps)
            return y - 4
        except Exception:
            pass   # fall through to text table

    y = _draw_comp_proximity_table(c, x0, y, comps)
    return y - 4


def _draw_comp_header(c: canvas.Canvas, x0: float, y: float) -> None:
    c.setFillColor(STEEL_BLUE)
    c.rect(x0, y - ROW_H, COMP_GRID_W, ROW_H, fill=1, stroke=0)
    cx = x0
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 7)
    for label, cw, align in COMP_COLS:
        if align == "center":
            c.drawCentredString(cx + cw / 2, y - ROW_H + 3, label)
        elif align == "right":
            c.drawRightString(cx + cw - 2, y - ROW_H + 3, label)
        else:
            c.drawString(cx + 2, y - ROW_H + 3, label)
        cx += cw


def _draw_comp_row(c: canvas.Canvas, x0: float, y: float,
                   comp, idx: int, bg: Color) -> None:
    c.setFillColor(bg)
    c.rect(x0, y - ROW_H, COMP_GRID_W, ROW_H, fill=1, stroke=0)
    _hline(c, x0, y - ROW_H, COMP_GRID_W, color=LIGHT_GRAY)

    addr = comp.situs_addr1[:22] + ("…" if len(comp.situs_addr1) > 22 else "")
    sale_date = f"{comp.sale_month:02d}/{comp.sale_year}"
    vals = [
        str(idx),
        addr,
        sale_date,
        f"${comp.sale_price:,.0f}",
        f"{comp.sq_ft:,.0f}",
        f"${comp.price_per_sqft:.2f}",
        comp.distance_proxy[:12],
        str(comp.pass_used),
        f"{comp.per_comp_score:.1f}",
        str(comp.tier),
    ]

    cx = x0
    c.setFont("Helvetica", 7.5)
    c.setFillColor(black)
    for val, (_, cw, align) in zip(vals, COMP_COLS):
        if align == "center":
            c.drawCentredString(cx + cw / 2, y - ROW_H + 3, val)
        elif align == "right":
            c.drawRightString(cx + cw - 2, y - ROW_H + 3, val)
        else:
            c.drawString(cx + 2, y - ROW_H + 3, val)
        cx += cw


def _draw_comp_grid(c: canvas.Canvas, x0: float, y: float,
                    comps: list, sc_result: dict,
                    parcel_id: str, page_counter: list) -> float:
    y = _sec_bar(c, x0, y, W, "COMPARABLE SALES — SALES COMPARISON APPROACH")

    if not comps:
        c.setFont("Helvetica", 8.5)
        c.setFillColor(MID_GRAY)
        c.drawString(x0, y - 14, "No comparable sales identified for this property.")
        return y - 22

    approved = [comp for comp in comps if not comp.is_outlier][:5]
    outliers  = [comp for comp in comps if comp.is_outlier]

    # Check room for header + first row
    y = _maybe_newpage(c, y, ROW_H * 4, x0, parcel_id, page_counter)

    _draw_comp_header(c, x0, y)
    y -= ROW_H
    _hline(c, x0, y, COMP_GRID_W)

    for idx, comp in enumerate(approved):
        adj_lines = comp.adjustments_applied or []
        needed = ROW_H + len(adj_lines) * 10 + 4
        if y - needed < MARGIN + FOOTER_H + 20:
            _footer(c, x0, parcel_id, page_counter[0])
            c.showPage()
            page_counter[0] += 1
            y = H_PAGE - MARGIN
            y = _sec_bar(c, x0, y, W, "COMPARABLE SALES (continued)")
            _draw_comp_header(c, x0, y)
            y -= ROW_H
            _hline(c, x0, y, COMP_GRID_W)

        bg = LIGHT_GRAY if idx % 2 == 0 else white
        _draw_comp_row(c, x0, y, comp, idx + 1, bg)
        y -= ROW_H

        for adj in adj_lines:
            c.setFont("Helvetica-Oblique", 6.5)
            c.setFillColor(MID_GRAY)
            c.drawString(x0 + 24, y - 8, f"  adj: {adj}")
            y -= 10

    # Stats row
    prices = [comp.price_per_sqft for comp in approved]
    if len(prices) >= 2:
        med = statistics.median(prices)
        std = statistics.stdev(prices)
        cv_pct = std / med * 100 if med else 0
        _hline(c, x0, y, COMP_GRID_W)
        y -= 4
        pass_used  = sc_result.get("pass_used", "—")
        comp_count = sc_result.get("comp_count", len(approved))
        c.setFont("Helvetica-Bold", 7.5)
        c.setFillColor(black)
        c.drawString(x0 + 2, y - 10,
                     f"Median $/Sq Ft: ${med:.2f}   Std Dev: ${std:.2f}   CV: {cv_pct:.1f}%"
                     f"   Pool: {comp_count} approved comps (pass {pass_used})")
        y -= 14

    # Outlier footnote
    if outliers:
        _hline(c, x0, y, COMP_GRID_W, color=LIGHT_GRAY)
        y -= 4
        c.setFont("Helvetica-Oblique", 7)
        c.setFillColor(MID_GRAY)
        parts = [f"{comp.situs_addr1[:18]} (${comp.price_per_sqft:.2f}/sqft)"
                 for comp in outliers[:3]]
        c.drawString(x0, y - 10, f"  †Outliers excluded: {'; '.join(parts)}")
        y -= 12

    return y - 4


def _draw_income_approach(c: canvas.Canvas, x0: float, y: float,
                           ia: dict, assessed_value: float) -> float:
    y = _sec_bar(c, x0, y, W, "INCOME APPROACH")

    noi       = ia["noi"]
    cap       = ia["cap_rate"]
    cap_as_of = ia.get("cap_rate_as_of", "—")
    supported = ia["supported_value"]

    # Main 3-row table
    main_rows = [
        ("Net Operating Income (NOI)",            _dollar(noi),      "Owner-provided"),
        (f"Market Cap Rate (as of {cap_as_of})",  f"{cap*100:.2f}%", "DOR / CapRateIndex"),
        ("Indicated Value  (NOI ÷ Cap Rate)",     _dollar(supported), ""),
    ]
    col_w = [220, 100, 150]
    headers = ["Item", "Value", "Source"]

    # Header
    cx = x0
    c.setFillColor(STEEL_BLUE)
    c.rect(x0, y - ROW_H, sum(col_w), ROW_H, fill=1, stroke=0)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 7.5)
    for hdr, cw in zip(headers, col_w):
        c.drawString(cx + 2, y - ROW_H + 3, hdr)
        cx += cw
    y -= ROW_H

    for i, (item, val, src) in enumerate(main_rows):
        bg = LIGHT_GRAY if i % 2 == 0 else white
        c.setFillColor(bg)
        c.rect(x0, y - ROW_H, sum(col_w), ROW_H, fill=1, stroke=0)
        c.setFont("Helvetica", 8)
        c.setFillColor(black)
        cx = x0
        for text, cw in zip([item, val, src], col_w):
            c.drawString(cx + 2, y - ROW_H + 3, text)
            cx += cw
        y -= ROW_H

    y -= 8

    # Sensitivity table
    c.setFont("Helvetica-Bold", 8)
    c.setFillColor(black)
    c.drawString(x0, y - 10, "Sensitivity Analysis:")
    y -= 14

    cap_lo = max(cap - 0.005, 0.001)
    cap_hi = cap + 0.005
    val_lo  = round(noi / cap_lo, 0)
    val_mid = supported
    val_hi  = round(noi / cap_hi, 0)

    s_col_w = [140, 90, 90, 90, 90]
    s_hdrs  = [
        "Scenario",
        f"−0.5% Cap ({cap_lo*100:.2f}%)",
        f"Market Cap ({cap*100:.2f}%)",
        f"+0.5% Cap ({cap_hi*100:.2f}%)",
        "Assessed Value",
    ]

    cx = x0
    c.setFillColor(STEEL_BLUE)
    c.rect(x0, y - ROW_H, sum(s_col_w), ROW_H, fill=1, stroke=0)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 6.5)
    for hdr, cw in zip(s_hdrs, s_col_w):
        c.drawString(cx + 2, y - ROW_H + 3, hdr)
        cx += cw
    y -= ROW_H

    c.setFillColor(LIGHT_GRAY)
    c.rect(x0, y - ROW_H, sum(s_col_w), ROW_H, fill=1, stroke=0)
    c.setFont("Helvetica", 8)
    c.setFillColor(black)
    cx = x0
    for val, cw in zip(
        ["Indicated Value",
         _dollar(val_lo), _dollar(val_mid), _dollar(val_hi),
         _dollar(assessed_value)],
        s_col_w,
    ):
        c.drawString(cx + 2, y - ROW_H + 3, val)
        cx += cw
    y -= ROW_H

    return y - 6


def _draw_reconciliation(c: canvas.Canvas, x0: float, y: float,
                          vr: dict, parcel_id: str, page_counter: list) -> float:
    y = _maybe_newpage(c, y, 80, x0, parcel_id, page_counter)
    y = _sec_bar(c, x0, y, W, "RECONCILIATION")

    recon      = vr.get("reconciliation", "no_value")
    sc         = vr.get("sales_comparison")
    ia         = vr.get("income_approach")
    reconciled = vr.get("reconciled_value")

    if recon == "agreed":
        text = (
            f"Two independent valuation approaches were applied. "
            f"The <b>Sales Comparison Approach</b> yielded an indicated value of "
            f"<b>{_dollar(sc['supported_value'])}</b>, and the <b>Income Approach</b> "
            f"indicated <b>{_dollar(ia['supported_value'])}</b>. "
            f"The spread between approaches is within 10%, indicating strong agreement. "
            f"The reconciled value of <b>{_dollar(reconciled)}</b> represents an equal "
            f"weighting of both approaches, reflecting high methodological confidence."
        )
    elif recon == "divergent":
        sc_v = _dollar(sc["supported_value"]) if sc else "—"
        ia_v = _dollar(ia["supported_value"]) if ia else "—"
        text = (
            f"Two independent valuation approaches were applied. "
            f"The <b>Sales Comparison Approach</b> indicated <b>{sc_v}</b>; "
            f"the <b>Income Approach</b> indicated <b>{ia_v}</b>. "
            f"The spread exceeds 10%, indicating divergent results that warrant human review. "
            f"The Sales Comparison Approach is given primary weight as the more direct market evidence. "
            f"Reconciled value: <b>{_dollar(reconciled)}</b>."
        )
    elif recon == "sales_comparison_only":
        comp_count = sc["comp_count"] if sc else "—"
        text = (
            f"Valuation relies on the <b>Sales Comparison Approach</b>, which yielded an "
            f"indicated value of <b>{_dollar(sc['supported_value'] if sc else None)}</b> "
            f"based on {comp_count} arm's-length sales. No owner-provided NOI was available "
            f"for the Income Approach. "
            f"The reconciled value of <b>{_dollar(reconciled)}</b> reflects the sales comparison result."
        )
    elif recon == "income_only":
        noi_s = _dollar(ia["noi"]) if ia else "—"
        cap_s = f"{ia['cap_rate']*100:.2f}%" if ia else "—"
        cap_d = ia.get("cap_rate_as_of", "—") if ia else "—"
        text = (
            f"No qualified comparable sales were identified within acceptable proximity "
            f"and time constraints. The <b>Income Approach</b>, based on owner-provided "
            f"NOI of {noi_s} capitalized at the market rate of {cap_s} (as of {cap_d}), "
            f"yields an indicated value of <b>{_dollar(ia['supported_value'] if ia else None)}</b>. "
            f"The reconciled value of <b>{_dollar(reconciled)}</b> reflects the income approach result."
        )
    else:  # no_value
        text = (
            f"<font color='#BF2626'><b>Insufficient Evidence:</b></font> "
            f"No comparable sales were identified and no owner NOI was provided. "
            f"A supported value cannot be established from available evidence. "
            f"This parcel is not recommended for filing without additional data."
        )

    y = _wrap_paragraph(c, text, x0, y, W)
    return y - 4


def _draw_conclusion(c: canvas.Canvas, x0: float, y: float,
                     vr: dict, subject, parcel_id: str, page_counter: list) -> float:
    y = _maybe_newpage(c, y, 120, x0, parcel_id, page_counter)
    y = _sec_bar(c, x0, y, W, "CONCLUSION AND RECOMMENDED APPEAL POSITION")

    reconciled = vr.get("reconciled_value")
    delta_pct  = vr.get("delta_vs_assessed_pct")
    delta_d    = vr.get("delta_vs_assessed_dollars")
    confidence = vr.get("confidence", "low").upper()
    sc         = vr.get("sales_comparison")
    assessed   = subject.just_value
    assessed_ppsf = assessed / subject.sq_ft if subject.sq_ft else None
    market_ppsf   = sc["median_ppsf"] if sc else None
    no_value  = vr.get("reconciliation") == "no_value" or reconciled is None

    # Summary table
    s_col_w = [160, 100, 100, 130]
    s_hdrs  = ["Item", "Assessed (JV)", "Market Evidence", "Overassessment"]

    cx = x0
    c.setFillColor(STEEL_BLUE)
    c.rect(x0, y - ROW_H, sum(s_col_w), ROW_H, fill=1, stroke=0)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 7.5)
    for hdr, cw in zip(s_hdrs, s_col_w):
        c.drawString(cx + 2, y - ROW_H + 3, hdr)
        cx += cw
    y -= ROW_H

    over_text = (f"{_dollar(delta_d)} ({delta_pct:+.1f}%)"
                 if delta_pct is not None else "N/A")
    row1 = ["Value", _dollar(assessed),
            _dollar(reconciled) if reconciled else "N/A", over_text]
    row2 = ["Per Sq Ft",
            f"${assessed_ppsf:.2f}/sqft" if assessed_ppsf else "—",
            f"${market_ppsf:.2f}/sqft" if market_ppsf else "—",
            "—"]

    for i, row_vals in enumerate([row1, row2]):
        bg = LIGHT_GRAY if i % 2 == 0 else white
        c.setFillColor(bg)
        c.rect(x0, y - ROW_H, sum(s_col_w), ROW_H, fill=1, stroke=0)
        c.setFont("Helvetica", 8)
        c.setFillColor(black)
        cx = x0
        for val, cw in zip(row_vals, s_col_w):
            c.drawString(cx + 2, y - ROW_H + 3, val)
            cx += cw
        y -= ROW_H

    y -= 8

    # Appeal position statement
    if no_value:
        c.setFillColor(ALERT_RED)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(x0, y - 12,
                     "INSUFFICIENT EVIDENCE — Appeal not recommended without additional data.")
        y -= 18
    elif delta_pct is not None and delta_pct <= 0:
        c.setFillColor(ALERT_RED)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(x0, y - 12,
                     "UNDER-ASSESSED — Market evidence supports a higher value. No reduction supported.")
        y -= 18
    else:
        text = (
            f"Based on market evidence presented herein, the petitioner respectfully requests "
            f"that the Value Adjustment Board adopt a Just Value of "
            f"<b>{_dollar(reconciled)}</b> for Tax Year {VALUATION_YEAR}, representing a "
            f"reduction of <b>{_dollar(delta_d)}</b> ({delta_pct:.1f}%) from the current "
            f"assessment of <b>{_dollar(assessed)}</b>. "
            f"Evidence confidence: <b>{confidence}</b>."
        )
        y = _wrap_paragraph(c, text, x0, y, W)

    # Flags
    flags = vr.get("flags", [])
    if flags:
        y -= 4
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(MID_GRAY)
        c.drawString(x0, y - 10, "Notes & Flags:")
        y -= 14
        for flag in flags:
            is_critical = any(k in flag for k in ("DIVERGENT", "BLOCK", "UNDER"))
            c.setFillColor(ALERT_RED if is_critical else MID_GRAY)
            c.setFont("Helvetica-Oblique", 7.5)
            c.drawString(x0 + 8, y - 10, f"• {flag}")
            y -= 12

    return y - 6


def _draw_owner_photos(c: canvas.Canvas, x0: float,
                        photo_paths: list, parcel_id: str, page_counter: list) -> None:
    """Always starts on a new page. Draws up to 8 owner photos 2-up."""
    _footer(c, x0, parcel_id, page_counter[0])
    c.showPage()
    page_counter[0] += 1
    y = H_PAGE - MARGIN

    y = _sec_bar(c, x0, y, W, "OWNER-PROVIDED PROPERTY PHOTOGRAPHS — EXHIBIT A")

    photo_w = (W - 10) / 2    # 2-up with 10pt gutter
    photo_h = photo_w * 0.75   # 4:3
    col     = 0
    row_top = y - 4

    for path in photo_paths[:8]:
        try:
            img = ImageReader(str(path))
        except Exception:
            print(f"  [Photos] skipping unreadable: {path}")
            continue

        px = x0 if col == 0 else x0 + photo_w + 10
        py = row_top - photo_h

        if py < MARGIN + FOOTER_H + 20:
            _footer(c, x0, parcel_id, page_counter[0])
            c.showPage()
            page_counter[0] += 1
            row_top = H_PAGE - MARGIN - 4
            py = row_top - photo_h
            col = 0
            px = x0

        c.drawImage(img, px, py, width=photo_w, height=photo_h,
                    preserveAspectRatio=True, anchor="nw")
        c.setFont("Helvetica", 7)
        c.setFillColor(MID_GRAY)
        c.drawCentredString(px + photo_w / 2, py - 10, Path(path).stem[:40])

        col += 1
        if col == 2:
            col = 0
            row_top -= photo_h + 20


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def generate(parcel_id: str, conn: sqlite3.Connection,
             valuation_result: dict = None,
             output_path: Path = None,
             photo_dir: Path = None) -> Path:
    """Generate the evidence memo PDF. Returns the output path."""

    if valuation_result is None:
        valuation_result = run_full_valuation(parcel_id, conn)

    if "error" in valuation_result:
        raise ValueError(f"Valuation error: {valuation_result['error']}")

    vr      = valuation_result
    subject = vr["subject"]
    county_name = COUNTY_NAMES.get(subject.county_code, f"County {subject.county_code}")

    # Output path
    if output_path is None:
        OUTPUT_DIR.mkdir(exist_ok=True)
        output_path = OUTPUT_DIR / f"memo_{parcel_id}.pdf"
    else:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

    # Resolve owner photos
    if photo_dir is None:
        auto = PHOTOS_BASE / parcel_id
        photo_dir = auto if auto.exists() else None
    photo_paths = []
    if photo_dir and Path(photo_dir).exists():
        photo_paths = sorted(
            p for p in Path(photo_dir).iterdir()
            if p.suffix.lower() in (".jpg", ".jpeg", ".png")
        )[:8]

    # Pre-fetch API images
    print(f"  Generating memo: {parcel_id}")

    sc    = vr.get("sales_comparison")
    comps = sc["comps"] if sc else []

    street_view_png = None
    if GOOGLE_KEY and subject.lat is not None:
        print("    Fetching Street View...")
        street_view_png = _fetch_street_view(subject.lat, subject.lon, GOOGLE_KEY)
        if street_view_png:
            print("    Street View OK")
        else:
            print("    Street View: no imagery — using placeholder")

    mapbox_png = None
    if MAPBOX_TOKEN and comps:
        print("    Fetching Mapbox map...")
        mapbox_png = _fetch_mapbox_map(subject, comps, MAPBOX_TOKEN)
        if mapbox_png:
            print("    Mapbox OK")
        else:
            print("    Mapbox: fetch failed — using text table")

    # -------------------------------------------------------------------------
    # Build PDF
    # -------------------------------------------------------------------------
    c = canvas.Canvas(str(output_path), pagesize=LETTER)
    c.setTitle(f"Evidence Memorandum — {parcel_id}")
    c.setAuthor(FIRM_NAME)

    x0 = MARGIN
    page_counter = [1]

    # ---- PAGE 1: cover ----
    y = H_PAGE - MARGIN
    y = _draw_header_bar(c, x0, y, parcel_id, county_name)
    y -= 4
    y = _draw_metric_banner(c, x0, y, vr)
    y -= 6
    y = _draw_cover_row(c, x0, y, subject, vr, street_view_png)   # noqa: F841 (y used implicitly)

    _footer(c, x0, parcel_id, page_counter[0])
    c.showPage()
    page_counter[0] += 1

    # ---- PAGE 2: map + comp grid ----
    y = H_PAGE - MARGIN
    y = _draw_comp_map(c, x0, y, mapbox_png, comps, subject)
    y -= 8
    y = _draw_comp_grid(c, x0, y, comps, sc or {}, parcel_id, page_counter)

    # ---- Income approach (conditional) ----
    ia = vr.get("income_approach")
    if ia:
        y = _maybe_newpage(c, y, 100, x0, parcel_id, page_counter)
        y -= 6
        y = _draw_income_approach(c, x0, y, ia, subject.just_value)

    # ---- Reconciliation ----
    y -= 6
    y = _draw_reconciliation(c, x0, y, vr, parcel_id, page_counter)

    # ---- Conclusion ----
    y -= 6
    y = _draw_conclusion(c, x0, y, vr, subject, parcel_id, page_counter)

    # ---- Exhibit A (owner photos, conditional) ----
    if photo_paths:
        _draw_owner_photos(c, x0, photo_paths, parcel_id, page_counter)

    # Final page footer + save
    _footer(c, x0, parcel_id, page_counter[0])
    c.save()

    print(f"    Saved: {output_path}")
    return output_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate VAB evidence memo PDF."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("parcel_id", nargs="?", help="Single parcel ID")
    group.add_argument("--batch", action="store_true",
                       help="Batch: generate memos for all filing candidates")

    parser.add_argument("--output",     help="Output PDF path (single mode)")
    parser.add_argument("--photos",     help="Owner photo directory (single mode)")
    parser.add_argument("--noi",        type=float, help="Owner NOI for income approach")
    parser.add_argument("--output-dir", default=str(MEMOS_DIR),
                        help="Output directory (batch mode)")
    parser.add_argument("--min-class",
                        choices=["priority", "strong", "moderate"],
                        default="strong",
                        help="Minimum triage class for batch mode")
    parser.add_argument("--skip-no-value", action="store_true",
                        help="Skip parcels with no supported value (batch mode)")

    args = parser.parse_args()
    conn = sqlite3.connect(DB_PATH)

    if args.batch:
        classes = TRIAGE_ORDER[: TRIAGE_ORDER.index(args.min_class) + 1]
        placeholders = ",".join("?" * len(classes))
        rows = conn.execute(
            f"SELECT parcel_id FROM triage "
            f"WHERE triage_class IN ({placeholders}) "
            f"ORDER BY CASE triage_class "
            f"WHEN 'priority' THEN 0 WHEN 'strong' THEN 1 ELSE 2 END, delta_pct DESC",
            classes,
        ).fetchall()

        qa_blocked: set = set()
        try:
            blocked = conn.execute(
                "SELECT parcel_id FROM qa_results WHERE status = 'BLOCK'"
            ).fetchall()
            qa_blocked = {r[0] for r in blocked}
        except sqlite3.OperationalError:
            pass

        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        total = len(rows)
        ok = skip = err = 0
        print(f"Batch: {total} parcels (min-class: {args.min_class}) → {out_dir}")

        for (parcel_id,) in rows:
            if parcel_id in qa_blocked:
                print(f"  SKIP {parcel_id} (QA blocked)")
                skip += 1
                continue

            try:
                vr = run_full_valuation(parcel_id, conn)
                if "error" in vr:
                    print(f"  SKIP {parcel_id}: {vr['error']}")
                    skip += 1
                    continue
                if args.skip_no_value and vr.get("reconciliation") == "no_value":
                    skip += 1
                    continue
                out_path = out_dir / f"memo_{parcel_id}.pdf"
                generate(parcel_id, conn, valuation_result=vr, output_path=out_path)
                ok += 1
            except Exception as e:
                print(f"  ERROR {parcel_id}: {e}")
                err += 1

        print(f"\nBatch complete: {ok} generated, {skip} skipped, {err} errors")

    else:
        parcel_id = args.parcel_id
        if not parcel_id:
            parser.error("parcel_id required when not using --batch")

        vr = run_full_valuation(parcel_id, conn, noi=args.noi)
        if "error" in vr:
            print(f"Error: {vr['error']}")
            sys.exit(1)

        out = generate(
            parcel_id,
            conn,
            valuation_result=vr,
            output_path=args.output,
            photo_dir=args.photos,
        )
        print(f"Memo saved: {out}")


if __name__ == "__main__":
    main()
