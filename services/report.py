import calendar
import io
from datetime import date, timedelta

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from db.database import get_db

_PERIOD_LABELS = {
    "today": "Today",
    "daily": "Today",
    "week": "Last 7 days",
    "weekly": "Last 7 days",
    "month": "This month",
    "monthly": "This month",
    "last_week": "Last week",
    "last_month": "Last month",
}

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2,
    "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _parse_date_part(text: str, fallback_month: int | None, fallback_year: int) -> date | None:
    """Parse a date fragment like 'aug 17', '17', 'aug 17 2025' → date."""
    parts = text.strip().split()
    if not parts:
        return None

    # Pure day number: "17" → use fallback_month
    if len(parts) == 1 and parts[0].isdigit():
        if fallback_month is None:
            return None
        try:
            return date(fallback_year, fallback_month, int(parts[0]))
        except ValueError:
            return None

    # "aug 17" or "august 17" or "aug 17 2025"
    month_num = _MONTHS.get(parts[0])
    if month_num and len(parts) >= 2 and parts[1].isdigit():
        year = fallback_year
        if len(parts) == 3 and parts[2].isdigit() and len(parts[2]) == 4:
            year = int(parts[2])
        try:
            return date(year, month_num, int(parts[1]))
        except ValueError:
            return None

    # "17 aug" or "17 august"
    if parts[0].isdigit() and len(parts) >= 2:
        month_num = _MONTHS.get(parts[1])
        if month_num:
            year = fallback_year
            if len(parts) == 3 and parts[2].isdigit() and len(parts[2]) == 4:
                year = int(parts[2])
            try:
                return date(year, month_num, int(parts[0]))
            except ValueError:
                return None

    return None


def parse_report_period(text: str) -> tuple[date, date, str, str] | None:
    """Parse flexible period text → (start, end, display_label, filename_label) or None."""
    today = date.today()
    t = text.strip().lower()

    if t in ("today", "daily"):
        return today, today, "Today", today.strftime("%Y-%m-%d")

    if t in ("week", "weekly", "this week"):
        start = today - timedelta(days=6)
        return start, today, "Last 7 days", f"{start.strftime('%Y-%m-%d')}_to_{today.strftime('%Y-%m-%d')}"

    if t in ("last week", "last_week"):
        end = today - timedelta(days=7)
        start = end - timedelta(days=6)
        return start, end, "Last week", f"{start.strftime('%Y-%m-%d')}_to_{end.strftime('%Y-%m-%d')}"

    if t in ("month", "monthly", "this month"):
        start = date(today.year, today.month, 1)
        return start, today, today.strftime("%B %Y"), today.strftime("%Y-%m")

    if t in ("last month", "last_month"):
        first_this = date(today.year, today.month, 1)
        end = first_this - timedelta(days=1)
        start = date(end.year, end.month, 1)
        return start, end, end.strftime("%B %Y"), end.strftime("%Y-%m")

    # Custom range: "aug 17 to 31" / "from aug 17 to sep 5" / "aug 17 to aug 31"
    if " to " in t:
        raw = t.removeprefix("from").strip()
        halves = raw.split(" to ", 1)
        start_str, end_str = halves[0].strip(), halves[1].strip()
        start_date = _parse_date_part(start_str, None, today.year)
        if start_date:
            if start_date > today:
                start_date = date(start_date.year - 1, start_date.month, start_date.day)
            end_date = _parse_date_part(end_str, start_date.month, start_date.year)
            if end_date:
                if end_date < start_date:
                    # end day rolled over a month boundary (e.g. "aug 28 to 5" → sep 5)
                    try:
                        end_date = date(start_date.year, start_date.month + 1, end_date.day)
                    except ValueError:
                        end_date = date(start_date.year + 1, 1, end_date.day)
                end_date = min(end_date, today)
                if end_date >= start_date:
                    display = f"{start_date.strftime('%d %b')} → {end_date.strftime('%d %b %Y')}"
                    fname = f"{start_date.strftime('%Y-%m-%d')}_to_{end_date.strftime('%Y-%m-%d')}"
                    return start_date, end_date, display, fname

    # Named month: "august", "aug", "aug 2025", "august 2025"
    parts = t.split()
    month_num = _MONTHS.get(parts[0])
    if month_num:
        year = today.year
        if len(parts) == 2 and parts[1].isdigit() and len(parts[1]) == 4:
            year = int(parts[1])
        start = date(year, month_num, 1)
        if start > today:
            year -= 1
            start = date(year, month_num, 1)
        end_day = calendar.monthrange(year, month_num)[1]
        end = min(date(year, month_num, end_day), today)
        return start, end, start.strftime("%B %Y"), start.strftime("%Y-%m")

    return None


def _header_row(ws, headers: list[str]) -> None:
    ws.append(headers)
    fill = PatternFill("solid", fgColor="2E75B6")
    font = Font(bold=True, color="FFFFFF")
    align = Alignment(horizontal="center")
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font
        cell.alignment = align


def _auto_width(ws) -> None:
    for col in ws.columns:
        max_len = max((len(str(cell.value or "")) for cell in col), default=8)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 45)


async def build_report(
    user_id: int, vehicle_id: int,
    start: date, end: date, display_label: str, filename_label: str,
    currency: str, cleared_at=None,
) -> tuple[bytes, str]:
    effective_start = start
    if cleared_at:
        clear_date = cleared_at.date() if hasattr(cleared_at, "date") else cleared_at
        if clear_date > start:
            effective_start = clear_date

    async with get_db() as db:
        trips = await db.fetch(
            """SELECT t.occurred_at, t.amount, t.destination,
                      p.display_name AS passenger, t.paid, t.payment_method
               FROM trips t
               LEFT JOIN passengers p ON p.id = t.passenger_id
               WHERE t.user_id = $1
                 AND t.occurred_at::date >= $2
                 AND t.occurred_at::date <= $3
                 AND ($4::timestamptz IS NULL OR t.occurred_at >= $4)
               ORDER BY t.occurred_at""",
            user_id, effective_start, end, cleared_at,
        )
        expenses = await db.fetch(
            """SELECT occurred_at, type, amount, note, litres
               FROM expenses
               WHERE user_id = $1
                 AND occurred_at::date >= $2
                 AND occurred_at::date <= $3
                 AND ($4::timestamptz IS NULL OR occurred_at >= $4)
               ORDER BY occurred_at""",
            user_id, effective_start, end, cleared_at,
        )
        remittance = await db.fetch(
            """SELECT paid_on, amount, status
               FROM remittance_log
               WHERE vehicle_id = $1 AND paid_on >= $2 AND paid_on <= $3
                 AND ($4::timestamptz IS NULL OR created_at >= $4)
               ORDER BY paid_on""",
            vehicle_id, effective_start, end, cleared_at,
        )

    wb = openpyxl.Workbook()

    # ── Sheet 1: Trips ───────────────────────────────────────────────────────
    ws_trips = wb.active
    ws_trips.title = "Trips"
    _header_row(ws_trips, ["Date", "Time", f"Amount ({currency})", "Destination", "Client", "Paid", "Method"])
    for r in trips:
        ws_trips.append([
            r["occurred_at"].strftime("%Y-%m-%d"),
            r["occurred_at"].strftime("%H:%M"),
            float(r["amount"]),
            r["destination"] or "",
            r["passenger"] or "",
            "Yes" if r["paid"] else "No",
            r["payment_method"] or "CASH",
        ])
    _auto_width(ws_trips)

    # ── Sheet 2: Expenses ────────────────────────────────────────────────────
    ws_exp = wb.create_sheet("Expenses")
    _header_row(ws_exp, ["Date", "Time", "Type", f"Amount ({currency})", "Note", "Litres"])
    for r in expenses:
        ws_exp.append([
            r["occurred_at"].strftime("%Y-%m-%d"),
            r["occurred_at"].strftime("%H:%M"),
            r["type"].title(),
            float(r["amount"]),
            r["note"] or "",
            float(r["litres"]) if r["litres"] else "",
        ])
    _auto_width(ws_exp)

    # ── Sheet 3: Remittance ──────────────────────────────────────────────────
    ws_remit = wb.create_sheet("Remittance")
    _header_row(ws_remit, ["Date", f"Amount ({currency})", "Status"])
    for r in remittance:
        ws_remit.append([
            r["paid_on"].strftime("%Y-%m-%d"),
            float(r["amount"]) if r["status"] != "REST" else 0.0,
            r["status"].title(),
        ])
    _auto_width(ws_remit)

    # ── Sheet 4: Summary / Ledger ────────────────────────────────────────────
    ws_sum = wb.create_sheet("Summary")
    ws_sum.column_dimensions["A"].width = 36
    ws_sum.column_dimensions["B"].width = 20
    ws_sum.column_dimensions["C"].width = 26

    # Aggregate values
    exp_by_type: dict[str, float] = {}
    for r in expenses:
        exp_by_type[r["type"]] = exp_by_type.get(r["type"], 0.0) + float(r["amount"])

    paid_list = [r for r in trips if r["paid"]]
    unpaid_list = [r for r in trips if not r["paid"]]
    gross = sum(float(r["amount"]) for r in paid_list)
    unpaid_total = sum(float(r["amount"]) for r in unpaid_list)
    total_expenses = sum(exp_by_type.values())
    remit_paid = sum(float(r["amount"]) for r in remittance if r["status"] == "PAID")
    remit_days = sum(1 for r in remittance if r["status"] == "PAID")
    rest_days = sum(1 for r in remittance if r["status"] == "REST")
    net = gross - total_expenses - remit_paid

    paid_count = len(paid_list)
    unpaid_count = len(unpaid_list)
    working_days = len(set(r["occurred_at"].date() for r in paid_list)) if paid_list else 0
    avg_per_day = gross / working_days if working_days else 0.0
    avg_per_trip = gross / paid_count if paid_count else 0.0
    margin = net / gross * 100 if gross > 0 else 0.0

    # Styles
    _green_hdr  = PatternFill("solid", fgColor="375623")
    _orange_hdr = PatternFill("solid", fgColor="833C00")
    _grey_hdr   = PatternFill("solid", fgColor="595959")
    _navy_hdr   = PatternFill("solid", fgColor="1F4E79")
    _sub_fill   = PatternFill("solid", fgColor="D9E1F2")
    _net_fill   = PatternFill("solid", fgColor="E2EFDA" if net >= 0 else "FFDDC1")
    _wbold      = Font(bold=True, color="FFFFFF", size=11)
    _bold       = Font(bold=True)
    _bigbold    = Font(bold=True, size=12)
    _note_font  = Font(italic=True, color="767676", size=9)
    _cur_fmt    = f'"{currency}"#,##0.00'
    _indent     = Alignment(indent=2)

    _type_labels = {
        "FUEL": "Fuel", "REPAIR": "Repair / Maintenance", "WASHING": "Washing",
        "FINE": "Fine / Penalty", "INSURANCE": "Insurance",
        "TYRE": "Tyre", "ACCESSORY": "Accessory", "OTHER": "Other",
    }

    def _sec(title, fill):
        ws_sum.append([title, "", ""])
        r = ws_sum.max_row
        ws_sum.merge_cells(f"A{r}:C{r}")
        ws_sum.cell(r, 1).fill = fill
        ws_sum.cell(r, 1).font = _wbold
        ws_sum.cell(r, 1).alignment = Alignment(horizontal="left", indent=1)

    def _row(label, value="", note="", bold=False, big=False, cur=True, rfill=None):
        ws_sum.append([label, value if value != "" else None, note or None])
        r = ws_sum.max_row
        ws_sum.cell(r, 1).alignment = _indent
        ws_sum.cell(r, 3).font = _note_font
        if cur and isinstance(value, (int, float)):
            ws_sum.cell(r, 2).number_format = _cur_fmt
        fnt = _bigbold if big else (_bold if bold else None)
        if fnt:
            ws_sum.cell(r, 1).font = fnt
            ws_sum.cell(r, 2).font = fnt
        if rfill:
            for c in range(1, 4):
                ws_sum.cell(r, c).fill = rfill

    # Title block
    ws_sum.append([f"Driver Ledger  —  {display_label}", "", ""])
    ws_sum.merge_cells("A1:C1")
    ws_sum.cell(1, 1).font = Font(bold=True, size=15)
    ws_sum.cell(1, 1).alignment = Alignment(horizontal="left")
    ws_sum.append([f"Period:  {effective_start}  →  {end}", "", ""])
    ws_sum.cell(2, 1).font = Font(italic=True, color="595959")
    ws_sum.append([""])

    # INCOME
    _sec("INCOME", _green_hdr)
    _row("Gross Earnings  (paid trips)", gross, f"{paid_count} trips")
    if unpaid_total > 0:
        _row("Owed / Unpaid", unpaid_total, f"{unpaid_count} trips · not yet collected")
    ws_sum.append([""])
    _row("Working Days", working_days, "", cur=False)
    _row("Average Earnings / Day", avg_per_day, "paid trips only")
    _row("Average Earnings / Trip", avg_per_trip, "paid trips only")
    ws_sum.append([""])

    # EXPENSES
    _sec("EXPENSES", _orange_hdr)
    for etype, amount in sorted(exp_by_type.items(), key=lambda x: -x[1]):
        _row(_type_labels.get(etype, etype.title()), amount)
    if not exp_by_type:
        _row("No expenses recorded this period", "", "")
    _row("Total Expenses", total_expenses, "", bold=True, rfill=_sub_fill)
    ws_sum.append([""])

    # REMITTANCE
    _sec("REMITTANCE", _grey_hdr)
    _row("Days Paid", remit_days, "", cur=False)
    if rest_days:
        _row("Rest Days  (no charge)", rest_days, "", cur=False)
    _row("Total Remittance Paid", remit_paid, "", bold=True, rfill=_sub_fill)
    ws_sum.append([""])

    # PROFIT SUMMARY
    _sec("PROFIT SUMMARY", _navy_hdr)
    _row("Gross Earnings", gross)
    _row("Less:  Total Expenses", total_expenses)
    _row("Less:  Remittance Paid", remit_paid)
    ws_sum.append([""])
    _row("Net Profit", net, "", bold=True, big=True, rfill=_net_fill)
    if gross > 0:
        _row("Profit Margin", f"{margin:.1f}%", "net ÷ gross earnings", bold=True, cur=False)

    # Open to Summary tab by default
    wb.active = ws_sum

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue(), f"driver_ledger_{filename_label}.xlsx"


async def build_year_report(
    user_id: int, vehicle_id: int,
    year: int, currency: str, cleared_at=None,
) -> tuple[bytes, str]:
    today = date.today()
    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31) if year < today.year else today

    effective_start = year_start
    if cleared_at:
        clear_date = cleared_at.date() if hasattr(cleared_at, "date") else cleared_at
        if clear_date > year_start:
            effective_start = clear_date

    start_month = effective_start.month if effective_start.year == year else 1
    end_month = year_end.month

    async with get_db() as db:
        trip_rows = await db.fetch(
            """SELECT
                EXTRACT(MONTH FROM occurred_at)::int AS month,
                COALESCE(SUM(CASE WHEN paid = 1 THEN amount ELSE 0 END), 0) AS gross,
                COALESCE(SUM(CASE WHEN paid = 0 THEN amount ELSE 0 END), 0) AS owed,
                COUNT(CASE WHEN paid = 1 THEN 1 ELSE NULL END) AS paid_trips,
                COUNT(DISTINCT CASE WHEN paid = 1 THEN occurred_at::date ELSE NULL END) AS working_days
               FROM trips
               WHERE user_id = $1
                 AND occurred_at::date >= $2
                 AND occurred_at::date <= $3
               GROUP BY EXTRACT(MONTH FROM occurred_at)
               ORDER BY month""",
            user_id, effective_start, year_end,
        )
        exp_rows = await db.fetch(
            """SELECT
                EXTRACT(MONTH FROM occurred_at)::int AS month,
                type,
                COALESCE(SUM(amount), 0) AS total
               FROM expenses
               WHERE user_id = $1
                 AND occurred_at::date >= $2
                 AND occurred_at::date <= $3
               GROUP BY EXTRACT(MONTH FROM occurred_at), type
               ORDER BY month, type""",
            user_id, effective_start, year_end,
        )
        remit_rows = await db.fetch(
            """SELECT
                EXTRACT(MONTH FROM paid_on)::int AS month,
                COALESCE(SUM(CASE WHEN status = 'PAID' THEN amount ELSE 0 END), 0) AS total,
                COUNT(CASE WHEN status = 'PAID' THEN 1 ELSE NULL END)::int AS days_paid,
                COUNT(CASE WHEN status = 'REST' THEN 1 ELSE NULL END)::int AS rest_days
               FROM remittance_log
               WHERE vehicle_id = $1
                 AND paid_on >= $2
                 AND paid_on <= $3
               GROUP BY EXTRACT(MONTH FROM paid_on)
               ORDER BY month""",
            vehicle_id, effective_start, year_end,
        )
        trips_detail = await db.fetch(
            """SELECT t.occurred_at, t.amount, t.destination,
                      p.display_name AS passenger, t.paid, t.payment_method
               FROM trips t
               LEFT JOIN passengers p ON p.id = t.passenger_id
               WHERE t.user_id = $1
                 AND t.occurred_at::date >= $2
                 AND t.occurred_at::date <= $3
               ORDER BY t.occurred_at""",
            user_id, effective_start, year_end,
        )
        expenses_detail = await db.fetch(
            """SELECT occurred_at, type, amount, note, litres
               FROM expenses
               WHERE user_id = $1
                 AND occurred_at::date >= $2
                 AND occurred_at::date <= $3
               ORDER BY occurred_at""",
            user_id, effective_start, year_end,
        )
        remit_detail = await db.fetch(
            """SELECT paid_on, amount, status
               FROM remittance_log
               WHERE vehicle_id = $1
                 AND paid_on >= $2
                 AND paid_on <= $3
               ORDER BY paid_on""",
            vehicle_id, effective_start, year_end,
        )

    # Build per-month aggregation
    def _empty_month():
        return {"gross": 0.0, "owed": 0.0, "trips": 0, "days": 0,
                "expenses": 0.0, "exp_by_type": {},
                "remit": 0.0, "remit_days": 0, "rest_days": 0}

    months: dict[int, dict] = {}

    for r in trip_rows:
        m = r["month"]
        if m not in months:
            months[m] = _empty_month()
        months[m]["gross"] = float(r["gross"])
        months[m]["owed"] = float(r["owed"])
        months[m]["trips"] = int(r["paid_trips"])
        months[m]["days"] = int(r["working_days"])

    for r in exp_rows:
        m = r["month"]
        if m not in months:
            months[m] = _empty_month()
        months[m]["expenses"] += float(r["total"])
        months[m]["exp_by_type"][r["type"]] = months[m]["exp_by_type"].get(r["type"], 0.0) + float(r["total"])

    for r in remit_rows:
        m = r["month"]
        if m not in months:
            months[m] = _empty_month()
        months[m]["remit"] = float(r["total"])
        months[m]["remit_days"] = int(r["days_paid"])
        months[m]["rest_days"] = int(r["rest_days"])

    for m in range(start_month, end_month + 1):
        if m not in months:
            months[m] = _empty_month()

    ordered_months = sorted(m for m in months if start_month <= m <= end_month)

    # Year totals
    total_gross    = sum(months[m]["gross"]      for m in ordered_months)
    total_owed     = sum(months[m]["owed"]       for m in ordered_months)
    total_trips    = sum(months[m]["trips"]      for m in ordered_months)
    total_days     = sum(months[m]["days"]       for m in ordered_months)
    total_expenses = sum(months[m]["expenses"]   for m in ordered_months)
    total_remit    = sum(months[m]["remit"]      for m in ordered_months)
    total_remit_days = sum(months[m]["remit_days"] for m in ordered_months)
    total_rest_days  = sum(months[m]["rest_days"]  for m in ordered_months)
    total_net = total_gross - total_expenses - total_remit

    all_exp_by_type: dict[str, float] = {}
    for m in ordered_months:
        for etype, amount in months[m]["exp_by_type"].items():
            all_exp_by_type[etype] = all_exp_by_type.get(etype, 0.0) + amount

    active = [m for m in ordered_months if months[m]["gross"] > 0]
    best_month = max(active, key=lambda m: months[m]["gross"] - months[m]["expenses"] - months[m]["remit"]) if len(active) > 1 else None
    worst_month = min(active, key=lambda m: months[m]["gross"] - months[m]["expenses"] - months[m]["remit"]) if len(active) > 1 else None

    # Shared styles
    _green_hdr  = PatternFill("solid", fgColor="375623")
    _orange_hdr = PatternFill("solid", fgColor="833C00")
    _grey_hdr   = PatternFill("solid", fgColor="595959")
    _navy_hdr   = PatternFill("solid", fgColor="1F4E79")
    _blue_hdr   = PatternFill("solid", fgColor="4472C4")
    _sub_fill   = PatternFill("solid", fgColor="D9E1F2")
    _net_fill   = PatternFill("solid", fgColor="E2EFDA" if total_net >= 0 else "FFDDC1")
    _wbold      = Font(bold=True, color="FFFFFF", size=11)
    _bold       = Font(bold=True)
    _bigbold    = Font(bold=True, size=12)
    _note_font  = Font(italic=True, color="767676", size=9)
    _cur_fmt    = f'"{currency}"#,##0.00'
    _indent     = Alignment(indent=2)

    _type_labels = {
        "FUEL": "Fuel", "REPAIR": "Repair / Maintenance", "WASHING": "Washing",
        "FINE": "Fine / Penalty", "INSURANCE": "Insurance",
        "TYRE": "Tyre", "ACCESSORY": "Accessory", "OTHER": "Other",
    }

    def _sec(ws, title, fill):
        ws.append([title, "", ""])
        r = ws.max_row
        ws.merge_cells(f"A{r}:C{r}")
        ws.cell(r, 1).fill = fill
        ws.cell(r, 1).font = _wbold
        ws.cell(r, 1).alignment = Alignment(horizontal="left", indent=1)

    def _row(ws, label, value="", note="", bold=False, big=False, cur=True, rfill=None):
        ws.append([label, value if value != "" else None, note or None])
        r = ws.max_row
        ws.cell(r, 1).alignment = _indent
        ws.cell(r, 3).font = _note_font
        if cur and isinstance(value, (int, float)):
            ws.cell(r, 2).number_format = _cur_fmt
        fnt = _bigbold if big else (_bold if bold else None)
        if fnt:
            ws.cell(r, 1).font = fnt
            ws.cell(r, 2).font = fnt
        if rfill:
            for c in range(1, 4):
                ws.cell(r, c).fill = rfill

    wb = openpyxl.Workbook()

    # ── Sheet 1: Monthly Overview ────────────────────────────────────────────
    ws_ov = wb.active
    ws_ov.title = "Monthly Overview"

    ws_ov.append([f"Driver Ledger — {year} Annual Report", "", "", "", "", "", "", ""])
    ws_ov.merge_cells("A1:H1")
    ws_ov.cell(1, 1).font = Font(bold=True, size=15)
    ws_ov.append([f"Period:  {effective_start}  →  {year_end}", "", "", "", "", "", "", ""])
    ws_ov.cell(2, 1).font = Font(italic=True, color="595959")
    ws_ov.append([""])

    hdr = ["Month", "Days", "Trips", f"Earnings ({currency})",
           f"Expenses ({currency})", f"Remittance ({currency})",
           f"Net Profit ({currency})", "Margin %"]
    ws_ov.append(hdr)
    hrow = ws_ov.max_row
    _hfill = PatternFill("solid", fgColor="2E75B6")
    _hfont = Font(bold=True, color="FFFFFF")
    _hcenter = Alignment(horizontal="center")
    for cell in ws_ov[hrow]:
        cell.fill = _hfill
        cell.font = _hfont
        cell.alignment = _hcenter

    for m in ordered_months:
        d = months[m]
        gross = d["gross"]
        exp   = d["expenses"]
        remit = d["remit"]
        net   = gross - exp - remit
        margin = net / gross * 100 if gross > 0 else 0.0
        ws_ov.append([_MONTH_ABBR[m - 1], d["days"], d["trips"],
                      gross, exp, remit, net, margin])
        r = ws_ov.max_row
        ws_ov.cell(r, 4).number_format = _cur_fmt
        ws_ov.cell(r, 5).number_format = _cur_fmt
        ws_ov.cell(r, 6).number_format = _cur_fmt
        ws_ov.cell(r, 7).number_format = _cur_fmt
        ws_ov.cell(r, 8).number_format = '0.0"%"'
        if gross > 0:
            ws_ov.cell(r, 7).fill = PatternFill("solid", fgColor="E2EFDA" if net >= 0 else "FFD9C1")

    ws_ov.append([""])
    total_margin = total_net / total_gross * 100 if total_gross > 0 else 0.0
    ws_ov.append(["TOTAL", total_days, total_trips,
                  total_gross, total_expenses, total_remit, total_net, total_margin])
    tr = ws_ov.max_row
    for c in range(1, 9):
        ws_ov.cell(tr, c).font = Font(bold=True)
        ws_ov.cell(tr, c).fill = _sub_fill
    ws_ov.cell(tr, 4).number_format = _cur_fmt
    ws_ov.cell(tr, 5).number_format = _cur_fmt
    ws_ov.cell(tr, 6).number_format = _cur_fmt
    ws_ov.cell(tr, 7).number_format = _cur_fmt
    ws_ov.cell(tr, 7).fill = PatternFill("solid", fgColor="E2EFDA" if total_net >= 0 else "FFDDC1")
    ws_ov.cell(tr, 8).number_format = '0.0"%"'

    for col_letter, w in zip("ABCDEFGH", [12, 10, 8, 20, 20, 20, 20, 12]):
        ws_ov.column_dimensions[col_letter].width = w

    # ── Sheet 2: Year Summary ────────────────────────────────────────────────
    ws_sum = wb.create_sheet("Year Summary")
    ws_sum.column_dimensions["A"].width = 36
    ws_sum.column_dimensions["B"].width = 20
    ws_sum.column_dimensions["C"].width = 26

    ws_sum.append([f"Driver Ledger — {year} Annual Summary", "", ""])
    ws_sum.merge_cells("A1:C1")
    ws_sum.cell(1, 1).font = Font(bold=True, size=15)
    ws_sum.cell(1, 1).alignment = Alignment(horizontal="left")
    ws_sum.append([f"Period:  {effective_start}  →  {year_end}", "", ""])
    ws_sum.cell(2, 1).font = Font(italic=True, color="595959")
    ws_sum.append([""])

    avg_per_day  = total_gross / total_days  if total_days  else 0.0
    avg_per_trip = total_gross / total_trips if total_trips else 0.0
    margin = total_net / total_gross * 100 if total_gross > 0 else 0.0

    _sec(ws_sum, "INCOME", _green_hdr)
    _row(ws_sum, "Gross Earnings  (paid trips)", total_gross, f"{total_trips} trips")
    if total_owed > 0:
        _row(ws_sum, "Owed / Unpaid", total_owed, "not yet collected")
    ws_sum.append([""])
    _row(ws_sum, "Working Days", total_days, "", cur=False)
    _row(ws_sum, "Average Earnings / Day", avg_per_day, "paid trips only")
    _row(ws_sum, "Average Earnings / Trip", avg_per_trip, "paid trips only")
    ws_sum.append([""])

    _sec(ws_sum, "EXPENSES", _orange_hdr)
    for etype, amount in sorted(all_exp_by_type.items(), key=lambda x: -x[1]):
        _row(ws_sum, _type_labels.get(etype, etype.title()), amount)
    if not all_exp_by_type:
        _row(ws_sum, "No expenses recorded this period", "", "")
    _row(ws_sum, "Total Expenses", total_expenses, "", bold=True, rfill=_sub_fill)
    ws_sum.append([""])

    _sec(ws_sum, "REMITTANCE", _grey_hdr)
    _row(ws_sum, "Days Paid", total_remit_days, "", cur=False)
    if total_rest_days:
        _row(ws_sum, "Rest Days  (no charge)", total_rest_days, "", cur=False)
    _row(ws_sum, "Total Remittance Paid", total_remit, "", bold=True, rfill=_sub_fill)
    ws_sum.append([""])

    _sec(ws_sum, "PROFIT SUMMARY", _navy_hdr)
    _row(ws_sum, "Gross Earnings", total_gross)
    _row(ws_sum, "Less:  Total Expenses", total_expenses)
    _row(ws_sum, "Less:  Remittance Paid", total_remit)
    ws_sum.append([""])
    _row(ws_sum, "Net Profit", total_net, "", bold=True, big=True, rfill=_net_fill)
    if total_gross > 0:
        _row(ws_sum, "Profit Margin", f"{margin:.1f}%", "net ÷ gross earnings", bold=True, cur=False)

    if best_month and worst_month:
        ws_sum.append([""])
        _sec(ws_sum, "HIGHLIGHTS", _blue_hdr)
        best_net  = months[best_month]["gross"]  - months[best_month]["expenses"]  - months[best_month]["remit"]
        worst_net = months[worst_month]["gross"] - months[worst_month]["expenses"] - months[worst_month]["remit"]
        _row(ws_sum, f"Best month — {_MONTH_ABBR[best_month - 1]}", best_net, "net profit", bold=True)
        _row(ws_sum, f"Worst month — {_MONTH_ABBR[worst_month - 1]}", worst_net, "net profit")

    # ── Sheet 3: Trips ───────────────────────────────────────────────────────
    ws_trips = wb.create_sheet("Trips")
    _header_row(ws_trips, ["Date", "Time", f"Amount ({currency})", "Destination", "Client", "Paid", "Method"])
    for r in trips_detail:
        ws_trips.append([
            r["occurred_at"].strftime("%Y-%m-%d"),
            r["occurred_at"].strftime("%H:%M"),
            float(r["amount"]),
            r["destination"] or "",
            r["passenger"] or "",
            "Yes" if r["paid"] else "No",
            r["payment_method"] or "CASH",
        ])
    _auto_width(ws_trips)

    # ── Sheet 4: Expenses ────────────────────────────────────────────────────
    ws_exp = wb.create_sheet("Expenses")
    _header_row(ws_exp, ["Date", "Time", "Type", f"Amount ({currency})", "Note", "Litres"])
    for r in expenses_detail:
        ws_exp.append([
            r["occurred_at"].strftime("%Y-%m-%d"),
            r["occurred_at"].strftime("%H:%M"),
            r["type"].title(),
            float(r["amount"]),
            r["note"] or "",
            float(r["litres"]) if r["litres"] else "",
        ])
    _auto_width(ws_exp)

    # ── Sheet 5: Remittance ──────────────────────────────────────────────────
    ws_remit = wb.create_sheet("Remittance")
    _header_row(ws_remit, ["Date", f"Amount ({currency})", "Status"])
    for r in remit_detail:
        ws_remit.append([
            r["paid_on"].strftime("%Y-%m-%d"),
            float(r["amount"]) if r["status"] != "REST" else 0.0,
            r["status"].title(),
        ])
    _auto_width(ws_remit)

    wb.active = ws_ov

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue(), f"driver_ledger_{year}.xlsx"
