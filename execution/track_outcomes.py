"""
Outcome Tracker — Google Sheets integration for VAB pipeline management.

Pushes parcel data to the "VAB Pipeline 2026" Google Sheet and provides
CLI commands to update case status (hearing dates, results, tax savings).

Sheet columns:
    A  parcel_id           B  owner_name          C  county
    D  address             E  dor_use_code        F  triage_class
    G  assessed_value      H  supported_value     I  delta_pct
    J  confidence          K  petition_filed_date L  hearing_date
    M  vab_result          N  tax_savings         O  contingency_earned
    P  re_protest_next_year Q notes               R  last_updated

Update flow: Python writes A–J and R on push/batch; K–Q can be set via
`update` subcommand or typed directly in the sheet. push/batch never
overwrites K–Q, so manual edits are always preserved.

One-time setup:
    1. Google Cloud Console — enable Google Sheets API + Google Drive API
    2. APIs & Services → Credentials → Create Credentials → OAuth 2.0 Client ID
       → Application type: Desktop app → Download JSON
       → save to credentials.json in project root
    3. Add to .env:
           GSHEET_ID=<sheet_id_from_url /d/<ID>/>
    4. pip install gspread google-auth google-auth-oauthlib
    5. First run opens a browser for one-time Google sign-in → saves token.json
       All subsequent runs are silent (token auto-refreshes).

Apps Script (add via Tools → Apps Script in the sheet):
    - onEdit trigger (col M): sends win-notification email
    - Time-driven daily trigger: sends hearing reminders 3 days out

Usage:
    python execution/track_outcomes.py push <parcel_id>
    python execution/track_outcomes.py batch [--min-class strong]
    python execution/track_outcomes.py update <parcel_id>
        [--filed-date YYYY-MM-DD] [--hearing-date YYYY-MM-DD]
        [--result won|lost|settled|pending] [--savings DOLLARS] [--notes TEXT]
    python execution/track_outcomes.py report
"""

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import gspread
from dotenv import dotenv_values
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request

DB_PATH = Path(".tmp/parcels.db")
VALUATION_YEAR = 2025

COUNTY_NAMES = {23: "Miami-Dade", 16: "Broward"}

TRIAGE_CLASSES_ORDERED = ["priority", "strong", "moderate", "weak", "no_file"]

TRIAGE_TO_CONFIDENCE = {
    "priority": "HIGH",
    "strong":   "MEDIUM",
    "moderate": "MEDIUM",
    "weak":     "LOW",
    "no_file":  "LOW",
}

HEADERS = [
    "parcel_id",            # A  1
    "owner_name",           # B  2
    "county",               # C  3
    "address",              # D  4
    "dor_use_code",         # E  5
    "triage_class",         # F  6
    "assessed_value",       # G  7
    "supported_value",      # H  8
    "delta_pct",            # I  9
    "confidence",           # J  10
    "petition_filed_date",  # K  11
    "hearing_date",         # L  12
    "vab_result",           # M  13
    "tax_savings",          # N  14
    "contingency_earned",   # O  15
    "re_protest_next_year", # P  16
    "notes",                # Q  17
    "last_updated",         # R  18
]

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

ENV = dotenv_values(".env")

# Max entries per batch_update call (Sheets API limit is 1000)
_BATCH_CHUNK = 900


# ---------------------------------------------------------------------------
# Google Sheets connection
# ---------------------------------------------------------------------------

def _get_creds() -> Credentials:
    """Load OAuth credentials from token.json, refreshing or re-authing as needed."""
    creds_path = Path("credentials.json")
    token_path = Path("token.json")

    if not creds_path.exists():
        print(
            "ERROR: credentials.json not found in project root.\n"
            "  Google Cloud Console → APIs & Services → Credentials\n"
            "  → Create Credentials → OAuth 2.0 Client ID → Desktop app\n"
            "  → Download JSON → save as credentials.json",
            file=sys.stderr,
        )
        sys.exit(1)

    creds = None
    if token_path.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        except Exception:
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json())

    return creds


def _get_sheet() -> gspread.Worksheet:
    sheet_id = ENV.get("GSHEET_ID", "")

    if not sheet_id:
        print(
            "ERROR: GSHEET_ID not set in .env\n"
            "  Create 'VAB Pipeline 2026' in Google Drive, copy the sheet ID\n"
            "  from the URL (/d/<ID>/) and add GSHEET_ID=<ID> to .env.",
            file=sys.stderr,
        )
        sys.exit(1)

    creds = _get_creds()
    client = gspread.authorize(creds)
    wb = client.open_by_key(sheet_id)

    try:
        ws = wb.worksheet("Pipeline")
    except gspread.WorksheetNotFound:
        ws = wb.add_worksheet("Pipeline", rows=5000, cols=len(HEADERS))

    if not ws.row_values(1):
        ws.append_row(HEADERS)

    return ws


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def _fetch_parcel_data(parcel_id: str, conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("""
        SELECT p.owner_name, p.county_code,
               p.situs_addr1 || ', ' || p.situs_city AS address,
               p.dor_use_code,
               t.triage_class, t.just_value, t.estimated_value, t.delta_pct
        FROM parcels p
        LEFT JOIN triage t
               ON p.parcel_id = t.parcel_id
              AND t.assessment_year = p.assessment_year
        WHERE p.parcel_id = ? AND p.assessment_year = ?
    """, (parcel_id, VALUATION_YEAR)).fetchone()

    if not row:
        return None

    owner, county_code, address, uc, tclass, jv, sv, delta = row
    return {
        "owner_name":      (owner or "").strip(),
        "county":          COUNTY_NAMES.get(county_code, str(county_code or "")),
        "address":         (address or "").strip(),
        "dor_use_code":    uc or "",
        "triage_class":    tclass or "",
        "assessed_value":  int(jv) if jv else "",
        "supported_value": int(sv) if sv else "",
        "delta_pct":       round(delta, 1) if delta else "",
        "confidence":      TRIAGE_TO_CONFIDENCE.get(tclass or "", ""),
    }


def _push_values(parcel_id: str, data: dict) -> list:
    return [
        parcel_id,
        data["owner_name"],
        data["county"],
        data["address"],
        data["dor_use_code"],
        data["triage_class"],
        data["assessed_value"],
        data["supported_value"],
        data["delta_pct"],
        data["confidence"],
    ]


# ---------------------------------------------------------------------------
# Upsert helpers
# ---------------------------------------------------------------------------

def _find_row(parcel_id: str, all_ids: list[str]) -> int | None:
    """Return 1-based sheet row for parcel_id, or None if not present.

    all_ids = sheet.col_values(1), which includes the header at index 0.
    """
    try:
        return all_ids.index(parcel_id) + 1
    except ValueError:
        return None


def _push_single(sheet: gspread.Worksheet, parcel_id: str,
                 conn: sqlite3.Connection) -> str:
    """Upsert one parcel. Returns 'added', 'updated', or 'not_found'."""
    data = _fetch_parcel_data(parcel_id, conn)
    if not data:
        return "not_found"

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    vals = _push_values(parcel_id, data)
    all_ids = sheet.col_values(1)
    row_num = _find_row(parcel_id, all_ids)

    if row_num:
        sheet.update(f"A{row_num}:J{row_num}", [vals], value_input_option="USER_ENTERED")
        sheet.update_cell(row_num, 18, now)  # col R = last_updated
        return "updated"
    else:
        sheet.append_row(vals + [""] * 7 + [now], value_input_option="USER_ENTERED")
        return "added"


def _update_single(sheet: gspread.Worksheet, parcel_id: str, fields: dict) -> bool:
    """Write editable fields (K–Q, R) for an existing row. Returns False if not found."""
    all_ids = sheet.col_values(1)
    row_num = _find_row(parcel_id, all_ids)
    if not row_num:
        return False

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    updates: list[dict] = []

    if "filed_date" in fields:
        updates.append({"range": f"K{row_num}", "values": [[fields["filed_date"]]]})
    if "hearing_date" in fields:
        updates.append({"range": f"L{row_num}", "values": [[fields["hearing_date"]]]})
    if "result" in fields:
        updates.append({"range": f"M{row_num}", "values": [[fields["result"]]]})
        updates.append({"range": f"P{row_num}",
                        "values": [["Y" if fields["result"] == "won" else ""]]})
    if "savings" in fields:
        savings = int(fields["savings"])
        contingency = round(savings * 0.325)
        updates.append({"range": f"N{row_num}", "values": [[savings]]})
        updates.append({"range": f"O{row_num}", "values": [[contingency]]})
    if "notes" in fields:
        updates.append({"range": f"Q{row_num}", "values": [[fields["notes"]]]})

    updates.append({"range": f"R{row_num}", "values": [[now]]})
    sheet.batch_update(updates, value_input_option="USER_ENTERED")
    return True


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_push(parcel_id: str, conn: sqlite3.Connection, sheet: gspread.Worksheet) -> None:
    print(f"Pushing {parcel_id}...")
    result = _push_single(sheet, parcel_id, conn)
    if result == "not_found":
        print(f"  ERROR: {parcel_id} not found in database (year {VALUATION_YEAR})",
              file=sys.stderr)
        sys.exit(1)
    print(f"  {result.upper()} — {parcel_id}")


def cmd_batch(conn: sqlite3.Connection, min_class: str,
              sheet: gspread.Worksheet) -> None:
    eligible = TRIAGE_CLASSES_ORDERED[:TRIAGE_CLASSES_ORDERED.index(min_class) + 1]
    placeholders = ",".join("?" for _ in eligible)

    db_rows = conn.execute(f"""
        SELECT p.parcel_id, p.owner_name, p.county_code,
               p.situs_addr1 || ', ' || p.situs_city AS address,
               p.dor_use_code,
               t.triage_class, t.just_value, t.estimated_value, t.delta_pct
        FROM parcels p
        JOIN triage t
          ON p.parcel_id = t.parcel_id AND t.assessment_year = p.assessment_year
        WHERE t.triage_class IN ({placeholders}) AND p.assessment_year = ?
        ORDER BY t.triage_class ASC, t.delta_pct DESC
    """, [*eligible, VALUATION_YEAR]).fetchall()

    print(f"Batch push: {len(db_rows):,} parcels  (classes: {eligible})")

    # Fetch existing sheet state in one API call
    all_ids = sheet.col_values(1)  # header at index 0
    existing_set = set(all_ids[1:])
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    new_rows: list[list] = []
    update_data: list[dict] = []
    added = updated = skipped = 0

    for row in db_rows:
        pid, owner, county_code, address, uc, tclass, jv, sv, delta = row
        data = {
            "owner_name":      (owner or "").strip(),
            "county":          COUNTY_NAMES.get(county_code, str(county_code or "")),
            "address":         (address or "").strip(),
            "dor_use_code":    uc or "",
            "triage_class":    tclass or "",
            "assessed_value":  int(jv) if jv else "",
            "supported_value": int(sv) if sv else "",
            "delta_pct":       round(delta, 1) if delta else "",
            "confidence":      TRIAGE_TO_CONFIDENCE.get(tclass or "", ""),
        }
        vals = _push_values(pid, data)

        if pid in existing_set:
            # all_ids includes header at [0], so index == sheet row (1-based)
            row_num = all_ids.index(pid) + 1
            update_data.append({"range": f"A{row_num}:J{row_num}", "values": [vals]})
            update_data.append({"range": f"R{row_num}", "values": [[now]]})
            updated += 1
        else:
            new_rows.append(vals + [""] * 7 + [now])
            added += 1

    if new_rows:
        sheet.append_rows(new_rows, value_input_option="USER_ENTERED")

    if update_data:
        for i in range(0, len(update_data), _BATCH_CHUNK):
            sheet.batch_update(update_data[i:i + _BATCH_CHUNK],
                               value_input_option="USER_ENTERED")

    print(f"Done — {added:,} added, {updated:,} updated")


def cmd_update(parcel_id: str, conn: sqlite3.Connection,
               sheet: gspread.Worksheet, **kwargs) -> None:
    fields = {k: v for k, v in kwargs.items() if v is not None}
    if not fields:
        print(
            "ERROR: specify at least one field to update.\n"
            "  Options: --filed-date, --hearing-date, --result, --savings, --notes",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"Updating {parcel_id}: {list(fields.keys())}")
    found = _update_single(sheet, parcel_id, fields)
    if not found:
        print(f"  ERROR: {parcel_id} not in sheet — run `push {parcel_id}` first.",
              file=sys.stderr)
        sys.exit(1)
    print("  OK")


def cmd_report(sheet: gspread.Worksheet) -> None:
    rows = sheet.get_all_records()
    if not rows:
        print("Sheet is empty — run `batch` to populate.")
        return

    total = len(rows)
    filed = sum(1 for r in rows if r.get("petition_filed_date"))
    hearing_set = sum(1 for r in rows if r.get("hearing_date"))
    won = sum(1 for r in rows if r.get("vab_result") == "won")
    lost = sum(1 for r in rows if r.get("vab_result") == "lost")
    settled = sum(1 for r in rows if r.get("vab_result") == "settled")
    pending = sum(1 for r in rows if r.get("vab_result") == "pending")
    total_savings = sum(
        int(r["tax_savings"]) for r in rows
        if r.get("vab_result") == "won" and r.get("tax_savings")
    )
    contingency = round(total_savings * 0.325)

    bar = "=" * 52
    print(f"\n{bar}")
    print(f"  VAB PIPELINE REPORT  —  {datetime.now().strftime('%Y-%m-%d')}")
    print(bar)
    print(f"  {'Tracked parcels:':<30} {total:>8,}")
    print(f"  {'Petition filed:':<30} {filed:>8,}")
    print(f"  {'Hearing scheduled:':<30} {hearing_set:>8,}")
    print(f"  {'Results — Won:':<30} {won:>8,}")
    print(f"  {'Results — Lost:':<30} {lost:>8,}")
    print(f"  {'Results — Settled:':<30} {settled:>8,}")
    print(f"  {'Results — Pending:':<30} {pending:>8,}")
    print(f"  {'':->40}")
    print(f"  {'Total tax savings (won):':<30} ${total_savings:>10,.0f}")
    print(f"  {'Contingency earned (32.5%):':<30} ${contingency:>10,.0f}")
    print(f"{bar}\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Outcome tracker — push parcel data to Google Sheets VAB pipeline.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python execution/track_outcomes.py push 0131250281160
  python execution/track_outcomes.py batch --min-class strong
  python execution/track_outcomes.py update 0131250281160 --result won --savings 14500
  python execution/track_outcomes.py report
        """,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # push
    p_push = sub.add_parser("push", help="Push a single parcel (upsert A–J + R)")
    p_push.add_argument("parcel_id")

    # batch
    p_batch = sub.add_parser(
        "batch", help="Push all triage candidates at or above --min-class"
    )
    p_batch.add_argument(
        "--min-class", default="moderate",
        choices=["priority", "strong", "moderate"],
        help="Minimum triage class to include (default: moderate)",
    )

    # update
    p_update = sub.add_parser(
        "update", help="Update editable fields (K–Q) on an existing row"
    )
    p_update.add_argument("parcel_id")
    p_update.add_argument("--filed-date", dest="filed_date", metavar="YYYY-MM-DD",
                          help="Petition filed date")
    p_update.add_argument("--hearing-date", dest="hearing_date", metavar="YYYY-MM-DD",
                          help="VAB hearing date")
    p_update.add_argument("--result", choices=["won", "lost", "settled", "pending"],
                          help="VAB hearing result")
    p_update.add_argument("--savings", type=int, metavar="DOLLARS",
                          help="Tax savings in dollars (contingency auto-calculated)")
    p_update.add_argument("--notes", metavar="TEXT", help="Case notes")

    # report
    sub.add_parser("report", help="Print pipeline summary to console")

    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"ERROR: database not found at {DB_PATH}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    sheet = _get_sheet()

    if args.command == "push":
        cmd_push(args.parcel_id, conn, sheet)
    elif args.command == "batch":
        cmd_batch(conn, args.min_class, sheet)
    elif args.command == "update":
        cmd_update(
            args.parcel_id, conn, sheet,
            filed_date=args.filed_date,
            hearing_date=args.hearing_date,
            result=args.result,
            savings=args.savings,
            notes=args.notes,
        )
    elif args.command == "report":
        cmd_report(sheet)

    conn.close()


if __name__ == "__main__":
    main()
