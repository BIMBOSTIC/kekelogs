import io
import json
import logging
from datetime import date, datetime, timedelta, timezone
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from services import users as user_svc
from services import vehicles as vehicle_svc
from services.trips import undo_last_action, redo_last_action, save_trip
from services.remittance import mark_rest_day, get_owing_days, remit_days_bulk
from services.report import build_report, build_year_report, parse_report_period
from db.database import get_db
from utils.formatting import format_currency, format_log_label

_logger = logging.getLogger(__name__)

_COST_TYPE_ALIASES = {
    "fuel": "FUEL", "petrol": "FUEL", "gas": "FUEL",
    "repair": "REPAIR", "fix": "REPAIR",
    "washing": "WASHING", "wash": "WASHING", "clean": "WASHING",
    "fine": "FINE",
    "insurance": "INSURANCE",
    "tyre": "TYRE", "tire": "TYRE",
    "accessory": "ACCESSORY", "accessories": "ACCESSORY",
    "other": "OTHER",
}

_COST_TYPE_LABELS = {
    "FUEL": "Fuel", "REPAIR": "Repair", "WASHING": "Washing",
    "FINE": "Fine", "INSURANCE": "Insurance", "TYRE": "Tyre",
    "ACCESSORY": "Accessory", "OTHER": "Other",
}


async def cmd_undo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    result = await undo_last_action(db_user["id"])
    if not result:
        await update.message.reply_text("Nothing to undo.")
        return

    s = result["snapshot"]
    currency = db_user["currency"]
    atype = result["action_type"]

    if atype == "trip":
        detail = format_currency(currency, s["amount"])
        if s.get("destination"):
            detail += f" → {s['destination']}"
        if s.get("passenger_name"):
            detail += f" ({s['passenger_name']})"
        await update.message.reply_text(f"↩️ Removed trip: {detail}")
    elif atype == "expense":
        await update.message.reply_text(
            f"↩️ Removed {s.get('expense_type', 'expense').title()}: {format_currency(currency, s['amount'])}"
        )
    elif atype == "remittance":
        if s.get("status") == "REST":
            await update.message.reply_text("↩️ Rest day removed.")
        else:
            await update.message.reply_text(
                f"↩️ Removed remittance: {format_currency(currency, s['amount'])}"
            )
    elif atype == "mark_paid":
        name = s.get("name", "Client")
        cnt = s.get("trip_count", 0)
        paid_total = s.get("paid_total", 0.0)
        await update.message.reply_text(
            f"↩️ Payment reversed: *{name}* — {cnt} trip(s) marked unpaid\n"
            f"({format_currency(currency, paid_total)} unconfirmed)",
            parse_mode="Markdown",
        )
    elif atype == "remittance_bulk":
        days_count = len(s.get("days", []))
        total = s.get("total", 0.0)
        await update.message.reply_text(
            f"↩️ Bulk remittance removed: *{days_count}* day(s) — {format_currency(currency, total)}",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text("↩️ Last entry removed.")


async def cmd_redo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await update.message.reply_text("No vehicle found. Run /start to set up.")
        return

    result = await redo_last_action(db_user["id"], vehicle["id"])
    if not result:
        await update.message.reply_text("Nothing to redo.")
        return

    s = result["snapshot"]
    currency = db_user["currency"]
    atype = result["action_type"]

    if atype == "trip":
        detail = format_currency(currency, s["amount"])
        if s.get("destination"):
            detail += f" → {s['destination']}"
        if s.get("passenger_name"):
            detail += f" ({s['passenger_name']})"
        await update.message.reply_text(f"↪️ Redone trip: {detail}")
    elif atype == "expense":
        await update.message.reply_text(
            f"↪️ Redone {s.get('expense_type', 'expense').title()}: {format_currency(currency, s['amount'])}"
        )
    elif atype == "remittance":
        if s.get("status") == "REST":
            await update.message.reply_text("↪️ Rest day restored.")
        else:
            await update.message.reply_text(
                f"↪️ Redone remittance: {format_currency(currency, s['amount'])}"
            )
    elif atype == "mark_paid":
        name = s.get("name", "Client")
        cnt = s.get("trip_count", 0)
        paid_total = s.get("paid_total", 0.0)
        await update.message.reply_text(
            f"↪️ Payment restored: *{name}* — {cnt} trip(s) marked paid\n"
            f"({format_currency(currency, paid_total)} settled)",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text("↪️ Last entry restored.")


async def cmd_day(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    args = ctx.args
    if not args:
        await update.message.reply_text(
            "Usage: `/day 3600` — logs your full day's earnings as one entry.",
            parse_mode="Markdown",
        )
        return

    try:
        amount = float(args[0].replace(",", ""))
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Enter a valid amount, e.g. `/day 3600`", parse_mode="Markdown")
        return

    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await update.message.reply_text("No vehicle found. Run /start to set up.")
        return

    await save_trip(user_id=db_user["id"], vehicle_id=vehicle["id"], amount=amount)
    currency = db_user["currency"]
    await update.message.reply_text(
        f"✅ Day total logged — *{format_currency(currency, amount)}*\n"
        "Use /today to see your profit breakdown.",
        parse_mode="Markdown",
    )


async def cmd_today(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    today = date.today()
    currency = db_user["currency"]
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    cleared = db_user.get("log_cleared_at")

    try:
        async with get_db() as db:
            remit_rate = 0.0
            remit_info = {"status": "na", "amount": 0.0}
            owing_balance = 0.0

            if vehicle:
                rate_row = await db.fetchrow(
                    """SELECT amount FROM remittance_rules
                       WHERE vehicle_id = $1 AND effective_to IS NULL
                       ORDER BY effective_from DESC LIMIT 1""",
                    vehicle["id"],
                )
                remit_rate = rate_row["amount"] if rate_row else 0.0

                if remit_rate > 0:
                    remit_row = await db.fetchrow(
                        """SELECT status, amount FROM remittance_log
                           WHERE vehicle_id = $1 AND paid_on = $2
                             AND ($3::timestamptz IS NULL OR created_at >= $3)""",
                        vehicle["id"], today, cleared,
                    )
                    if remit_row:
                        remit_info = {"status": remit_row["status"].lower(), "amount": remit_row["amount"]}
                    else:
                        remit_info = {"status": "owing", "amount": remit_rate}

                    v_start = vehicle["created_at"].date()
                    clear_date = cleared.date() if cleared else None
                    ow_start = max(v_start, clear_date) if clear_date else v_start
                    if ow_start < today:
                        ow_count = await db.fetchval(
                            """SELECT COUNT(*)
                               FROM generate_series($1::date, ($2::date - INTERVAL '1 day')::date, '1 day') AS d(day)
                               LEFT JOIN remittance_log rl
                                 ON rl.vehicle_id = $3 AND rl.paid_on = d.day
                                 AND rl.status IN ('PAID', 'REST')
                                 AND ($4::timestamptz IS NULL OR rl.created_at >= $4)
                               WHERE rl.id IS NULL""",
                            ow_start, today, vehicle["id"], cleared,
                        )
                        owing_balance = float(ow_count or 0) * remit_rate

            tr = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS gross, COUNT(*) AS cnt
                   FROM trips
                   WHERE user_id = $1 AND DATE(occurred_at) = $2 AND paid = 1
                     AND occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)""",
                db_user["id"], today, cleared,
            )
            un = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS gross, COUNT(*) AS cnt
                   FROM trips
                   WHERE user_id = $1 AND DATE(occurred_at) = $2 AND paid = 0
                     AND occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)""",
                db_user["id"], today, cleared,
            )
            ex = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS total
                   FROM expenses
                   WHERE user_id = $1 AND DATE(occurred_at) = $2
                     AND occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)""",
                db_user["id"], today, cleared,
            )
    except Exception:
        _logger.error("cmd_today DB error for user %s", uid, exc_info=True)
        await update.message.reply_text("Couldn't load today's data — please try again in a moment.")
        return

    gross = tr["gross"]
    paid_count = tr["cnt"]
    owed_today = un["gross"]
    owed_count = un["cnt"]
    costs = ex["total"]
    remit_due = remit_info["amount"] if remit_info["status"] not in ("na", "rest") else 0.0
    profit = gross - costs - remit_due

    day_str = datetime.now().strftime("%A %d %b").replace(" 0", " ")
    lines = [f"📊 *Today — {day_str}*\n"]

    trip_note = f"{paid_count} paid"
    if owed_count:
        trip_note += f", {owed_count} owed"
    lines.append(f"Trips: *{format_currency(currency, gross)}* ({trip_note})")

    if owed_today > 0:
        lines.append(f"❌ Owed today: *{format_currency(currency, owed_today)}*")
    if costs > 0:
        lines.append(f"Costs: *−{format_currency(currency, costs)}*")

    if remit_info["status"] == "paid":
        lines.append(f"Remittance: ✅ *{format_currency(currency, remit_info['amount'])}* paid")
    elif remit_info["status"] == "rest":
        lines.append("Remittance: 🏖️ rest day")
    elif remit_due > 0:
        lines.append(f"Remittance: ⚠️ *{format_currency(currency, remit_due)}* not paid yet")

    lines.append("──────────────────")
    sign = "+" if profit >= 0 else ""
    lines.append(f"Net profit: *{sign}{format_currency(currency, profit)}*")

    breakeven = costs + remit_due
    if breakeven > 0:
        if gross < breakeven:
            still_need = breakeven - gross
            lines.append(f"\nBreak-even: {format_currency(currency, breakeven)}")
            lines.append(f"You need *{format_currency(currency, still_need)}* more ↑")
        else:
            lines.append(f"\n✅ Break-even beaten by *{format_currency(currency, profit)}*")

    if owing_balance > 0:
        lines.append(f"\n📛 Previous days owing: *{format_currency(currency, owing_balance)}*")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_week(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    currency = db_user["currency"]
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    remit_rate = await vehicle_svc.get_remittance_rate(vehicle["id"]) if vehicle else 0.0

    today = date.today()
    week_start = today - timedelta(days=6)
    cleared = db_user.get("log_cleared_at")
    effective_start = max(week_start, cleared.date()) if cleared and cleared.date() > week_start else week_start

    async with get_db() as db:
        trip_rows = await db.fetch(
            """SELECT DATE(occurred_at) AS day,
                      COALESCE(SUM(CASE WHEN paid = 1 THEN amount ELSE 0 END), 0) AS gross,
                      COALESCE(SUM(CASE WHEN paid = 0 THEN amount ELSE 0 END), 0) AS owed,
                      COUNT(*) AS cnt
               FROM trips WHERE user_id = $1 AND DATE(occurred_at) >= $2
                 AND ($3::timestamptz IS NULL OR occurred_at >= $3)
               GROUP BY DATE(occurred_at)""",
            db_user["id"], effective_start, cleared,
        )
        expense_rows = await db.fetch(
            """SELECT DATE(occurred_at) AS day, type, COALESCE(SUM(amount), 0) AS amount
               FROM expenses WHERE user_id = $1 AND DATE(occurred_at) >= $2
                 AND ($3::timestamptz IS NULL OR occurred_at >= $3)
               GROUP BY DATE(occurred_at), type
               ORDER BY amount DESC""",
            db_user["id"], effective_start, cleared,
        )
        remit_rows = await db.fetch(
            "SELECT paid_on AS day, status FROM remittance_log WHERE vehicle_id = $1 AND paid_on >= $2",
            vehicle["id"] if vehicle else 0, effective_start,
        ) if vehicle else []

    trips_by_day = {r["day"]: r for r in trip_rows}
    costs_by_day: dict = {}
    cost_detail_by_day: dict = {}
    for r in expense_rows:
        day = r["day"]
        amt = float(r["amount"])
        costs_by_day[day] = costs_by_day.get(day, 0.0) + amt
        cost_detail_by_day.setdefault(day, []).append((r["type"], amt))
    remit_by_day = {r["day"]: r["status"] for r in remit_rows}

    days = []
    d = effective_start
    while d <= today:
        tr = trips_by_day.get(d)
        gross = float(tr["gross"]) if tr else 0.0
        owed = float(tr["owed"]) if tr else 0.0
        costs = costs_by_day.get(d, 0.0)
        remit = 0.0 if remit_by_day.get(d) == "REST" else remit_rate
        profit = gross - costs - remit
        days.append({"date": d, "gross": gross, "owed": owed, "costs": costs, "remit": remit, "profit": profit})
        d += timedelta(days=1)

    if not days:
        await update.message.reply_text("No data yet since your last clear.")
        return

    profits = [d["profit"] for d in days]
    best = max(days, key=lambda d: d["profit"])
    worst = min(days, key=lambda d: d["profit"])
    bar_max = max((abs(p) for p in profits), default=1) or 1

    week_gross = sum(d["gross"] for d in days)
    week_owed = sum(d["owed"] for d in days)
    week_costs = sum(d["costs"] for d in days)
    week_remit = sum(d["remit"] for d in days)
    week_profit = sum(d["profit"] for d in days)

    _WEEK_ICONS = {
        "FUEL": "⛽", "REPAIR": "🔧", "WASHING": "🚿", "FINE": "📋",
        "INSURANCE": "🛡️", "TYRE": "🔄", "ACCESSORY": "🔩", "OTHER": "💸",
    }
    header = "📅 *Since clear*\n" if cleared and cleared.date() > week_start else "📅 *Last 7 days*\n"
    lines = [header]
    for d in days:
        profit = d["profit"]
        bar_len = min(8, round(abs(profit) / bar_max * 8))
        bar = ("█" if profit >= 0 else "▒") * bar_len + "░" * (8 - bar_len)
        star = " ⭐" if d["date"] == best["date"] and profit > 0 else ""
        sign = "+" if profit >= 0 else ""
        day_label = d["date"].strftime("%a") + " " + str(d["date"].day)
        owed_note = f" (+{format_currency(currency, d['owed'])} owed)" if d["owed"] > 0 else ""
        lines.append(f"`{day_label:<7}` {bar}  {sign}{format_currency(currency, profit)}{owed_note}{star}")
        day_costs = cost_detail_by_day.get(d["date"], [])
        if day_costs:
            cost_str = "  ".join(f"{_WEEK_ICONS.get(t, '💸')}{format_currency(currency, a)}" for t, a in day_costs)
            lines.append(f"  {cost_str}")

    lines.append("\n──────────────────")
    lines.append(f"Earnings: *{format_currency(currency, week_gross)}*")
    if week_owed > 0:
        lines.append(f"Owed:     *+{format_currency(currency, week_owed)}*")
    if week_costs > 0:
        lines.append(f"Costs:    *−{format_currency(currency, week_costs)}*")
    if week_remit > 0:
        lines.append(f"Remit:    *−{format_currency(currency, week_remit)}*")
    sign = "+" if week_profit >= 0 else ""
    lines.append(f"Profit:   *{sign}{format_currency(currency, week_profit)}*")
    if best["profit"] != worst["profit"]:
        lines.append(f"\n⭐ Best: {best['date'].strftime('%a')} {format_currency(currency, best['profit'])}")
        lines.append(f"📉 Worst: {worst['date'].strftime('%a')} {format_currency(currency, worst['profit'])}")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_month(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    currency = db_user["currency"]
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    now = datetime.now()
    month_start = date(now.year, now.month, 1)
    month_name = now.strftime("%B %Y")
    cleared = db_user.get("log_cleared_at")
    effective_start = max(month_start, cleared.date()) if cleared and cleared.date() > month_start else month_start

    async with get_db() as db:
        tr = await db.fetchrow(
            """SELECT COALESCE(SUM(amount), 0) AS gross, COUNT(*) AS trips,
                      COUNT(DISTINCT DATE(occurred_at)) AS days
               FROM trips WHERE user_id = $1 AND DATE(occurred_at) >= $2 AND paid = 1
                 AND ($3::timestamptz IS NULL OR occurred_at >= $3)""",
            db_user["id"], effective_start, cleared,
        )
        owed_row = await db.fetchrow(
            """SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt
               FROM trips WHERE user_id = $1 AND DATE(occurred_at) >= $2 AND paid = 0
                 AND ($3::timestamptz IS NULL OR occurred_at >= $3)""",
            db_user["id"], effective_start, cleared,
        )
        ex_rows = await db.fetch(
            """SELECT type, COALESCE(SUM(amount), 0) AS total
               FROM expenses WHERE user_id = $1 AND DATE(occurred_at) >= $2
                 AND ($3::timestamptz IS NULL OR occurred_at >= $3)
               GROUP BY type ORDER BY total DESC""",
            db_user["id"], effective_start, cleared,
        )
        remit = await db.fetchrow(
            """SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS days_paid
               FROM remittance_log WHERE vehicle_id = $1 AND paid_on >= $2 AND status = 'PAID'""",
            vehicle["id"] if vehicle else 0, effective_start,
        ) if vehicle else None

    gross = tr["gross"]
    trip_count = tr["trips"]
    days_worked = tr["days"]
    month_owed = float(owed_row["total"]) if owed_row else 0.0
    owed_cnt = int(owed_row["cnt"]) if owed_row else 0
    total_expenses = sum(r["total"] for r in ex_rows)
    remit_total = remit["total"] if remit else 0.0
    remit_days = remit["days_paid"] if remit else 0
    net = gross - total_expenses - remit_total

    type_labels = {
        "FUEL": "Fuel", "REPAIR": "Repairs", "WASHING": "Washing",
        "ACCESSORY": "Accessories", "FINE": "Fines",
        "INSURANCE": "Insurance", "TYRE": "Tyres", "OTHER": "Other",
    }

    lines = [f"📆 *{month_name}*\n"]
    lines.append(f"Earnings: *{format_currency(currency, gross)}*  ({trip_count} trips, {days_worked} days)")
    if month_owed > 0:
        lines.append(f"Owed:     *+{format_currency(currency, month_owed)}*  ({owed_cnt} unpaid)")
    lines.append("──────────────────")

    for r in ex_rows:
        label = type_labels.get(r["type"], r["type"].title())
        lines.append(f"{label}: *−{format_currency(currency, r['total'])}*")

    if remit_total > 0:
        lines.append(f"Remittance: *−{format_currency(currency, remit_total)}*  ({remit_days} days paid)")

    lines.append("──────────────────")
    sign = "+" if net >= 0 else ""
    lines.append(f"Net profit: *{sign}{format_currency(currency, net)}*")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_clients(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    currency = db_user["currency"]
    cleared = db_user.get("log_cleared_at")

    async with get_db() as db:
        rows = await db.fetch(
            """SELECT p.id, p.display_name,
                      COALESCE(SUM(t.amount), 0) AS lifetime_revenue,
                      COUNT(t.id) AS trip_count
               FROM passengers p
               JOIN trips t ON t.passenger_id = p.id AND t.paid = 1
                 AND ($2::timestamptz IS NULL OR t.occurred_at >= $2)
               WHERE p.user_id = $1
               GROUP BY p.id, p.display_name
               HAVING COUNT(t.id) > 0
               ORDER BY lifetime_revenue DESC LIMIT 10""",
            db_user["id"], cleared,
        )
        unpaid_rows = await db.fetch(
            """SELECT p.display_name, COUNT(*) AS cnt, SUM(t.amount) AS total
               FROM trips t JOIN passengers p ON p.id = t.passenger_id
               WHERE t.user_id = $1 AND t.paid = 0
                 AND ($2::timestamptz IS NULL OR t.occurred_at >= $2)
               GROUP BY p.display_name""",
            db_user["id"], cleared,
        )

    if not rows:
        await update.message.reply_text(
            "No named clients yet.\nAdd a name to a trip: `450 kyrenia mrs adama`",
            parse_mode="Markdown",
        )
        return

    unpaid_map = {r["display_name"].lower(): r for r in unpaid_rows}
    total_revenue = sum(r["lifetime_revenue"] for r in rows) or 1

    lines = ["👥 *Top clients*\n"]
    for i, r in enumerate(rows, 1):
        name = r["display_name"]
        revenue = r["lifetime_revenue"]
        trips = r["trip_count"]
        pct = round(revenue / total_revenue * 100)
        avg = revenue / trips if trips else 0

        lines.append(
            f"*{i}. {name}* — {format_currency(currency, revenue)}  ({trips} trips · {pct}% · avg {format_currency(currency, avg)})"
        )
        unpaid = unpaid_map.get(name.lower())
        if unpaid:
            lines.append(f"   ⚠️ owes {format_currency(currency, unpaid['total'])} ({unpaid['cnt']} unpaid)")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_clientreport(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    currency = db_user["currency"]
    cleared = db_user.get("log_cleared_at")
    args = ctx.args or []

    start_date = end_date = None
    period_label = "All time"

    if args:
        text = " ".join(args).lower().strip()
        year = _parse_year(text)
        if year is not None:
            start_date = date(year, 1, 1)
            end_date = date(year, 12, 31)
            period_label = str(year)
        elif text in ("month", "this month"):
            today = date.today()
            start_date = date(today.year, today.month, 1)
            period_label = today.strftime("%B %Y")
        elif text in ("week", "this week"):
            start_date = date.today() - timedelta(days=6)
            period_label = "Last 7 days"
        else:
            parts = text.split()
            month_num = _MONTHS.get(parts[0])
            if month_num:
                yr = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() and len(parts[1]) == 4 else date.today().year
                start_date = date(yr, month_num, 1)
                end_date = date(yr, month_num + 1, 1) - timedelta(days=1) if month_num < 12 else date(yr, 12, 31)
                period_label = date(yr, month_num, 1).strftime("%B %Y")
            else:
                await update.message.reply_text(
                    "Usage: `clientreport` · `clientreport month` · `clientreport year`\n"
                    "`clientreport aug` · `clientreport aug 2025` · `clientreport 2025`",
                    parse_mode="Markdown",
                )
                return

    async with get_db() as db:
        rows = await db.fetch(
            """SELECT p.display_name,
                      COALESCE(SUM(CASE WHEN t.paid = 1 THEN t.amount ELSE 0 END), 0) AS paid_revenue,
                      COALESCE(SUM(CASE WHEN t.paid = 0 THEN t.amount ELSE 0 END), 0) AS owed_revenue,
                      COUNT(CASE WHEN t.paid = 1 THEN 1 END) AS paid_trips,
                      COUNT(CASE WHEN t.paid = 0 THEN 1 END) AS owed_trips
               FROM passengers p
               JOIN trips t ON t.passenger_id = p.id
                 AND ($2::timestamptz IS NULL OR t.occurred_at >= $2)
                 AND ($3::date IS NULL OR DATE(t.occurred_at) >= $3)
                 AND ($4::date IS NULL OR DATE(t.occurred_at) <= $4)
               WHERE p.user_id = $1
               GROUP BY p.id, p.display_name
               HAVING COUNT(t.id) > 0
               ORDER BY paid_revenue DESC""",
            db_user["id"], cleared, start_date, end_date,
        )

    if not rows:
        await update.message.reply_text(
            f"No named clients found for {period_label}.\n"
            "Add a name to a trip: `450 kyrenia mrs adama`",
            parse_mode="Markdown",
        )
        return

    total_revenue = sum(r["paid_revenue"] for r in rows)
    total_owed = sum(r["owed_revenue"] for r in rows)
    total_paid_trips = sum(r["paid_trips"] for r in rows)
    total_owed_trips = sum(r["owed_trips"] for r in rows)
    total_clients = len(rows)

    display_rows = rows[:25]

    lines = [f"👥 *Clients — {period_label}*  ({total_clients} clients)\n"]
    for i, r in enumerate(display_rows, 1):
        name = r["display_name"]
        paid_rev = float(r["paid_revenue"])
        owed_rev = float(r["owed_revenue"])
        paid_trips = int(r["paid_trips"])
        avg = paid_rev / paid_trips if paid_trips else 0.0
        line = f"*{i}. {name}* — {format_currency(currency, paid_rev)}  ({paid_trips} trips · avg {format_currency(currency, avg)})"
        lines.append(line)
        if owed_rev > 0:
            lines.append(f"   ⚠️ owes {format_currency(currency, owed_rev)} ({int(r['owed_trips'])} unpaid)")

    if total_clients > 25:
        lines.append(f"\n_...and {total_clients - 25} more. Use /report for full Excel export._")

    lines.append("\n──────────────────")
    lines.append(f"Total revenue: *{format_currency(currency, total_revenue)}*")
    lines.append(f"Total trips:   *{total_paid_trips}*")
    if total_owed > 0:
        lines.append(f"Total owed:    *+{format_currency(currency, total_owed)}*  ({total_owed_trips} unpaid)")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_owed(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    currency = db_user["currency"]
    cleared = db_user.get("log_cleared_at")
    async with get_db() as db:
        named = await db.fetch(
            """SELECT p.id, p.display_name, COUNT(*) AS cnt, SUM(t.amount) AS total
               FROM trips t JOIN passengers p ON p.id = t.passenger_id
               WHERE t.user_id = $1 AND t.paid = 0
                 AND ($2::timestamptz IS NULL OR t.occurred_at >= $2)
               GROUP BY p.id, p.display_name
               ORDER BY total DESC""",
            db_user["id"], cleared,
        )
        unnamed = await db.fetchrow(
            """SELECT COUNT(*) AS cnt, COALESCE(SUM(amount), 0) AS total
               FROM trips WHERE user_id = $1 AND paid = 0 AND passenger_id IS NULL
                 AND ($2::timestamptz IS NULL OR occurred_at >= $2)""",
            db_user["id"], cleared,
        )

    total_owed = sum(r["total"] for r in named) + unnamed["total"]
    if total_owed == 0:
        await update.message.reply_text("No unpaid trips. All clear! ✅")
        return

    lines = [f"💸 *Unpaid — {format_currency(currency, total_owed)} total*\n"]
    keyboard = []
    for r in named:
        lines.append(f"*{r['display_name']}* · {r['cnt']} trip(s) · {format_currency(currency, r['total'])}")
        keyboard.append([InlineKeyboardButton(
            f"💳 {r['display_name']} — {format_currency(currency, r['total'])}",
            callback_data=f"paid:{r['id']}",
        )])

    if unnamed["cnt"] > 0:
        lines.append(f"Unnamed · {unnamed['cnt']} trip(s) · {format_currency(currency, unnamed['total'])}")

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None,
        parse_mode="Markdown",
    )


async def cmd_car(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await update.message.reply_text("No vehicle found. Run /start to add your car.")
        return

    currency = db_user["currency"]
    remit_rate = await vehicle_svc.get_remittance_rate(vehicle["id"])

    labels = {"OWNED": "Owned", "RENTED": "Renting", "HIRE_PURCHASE": "Hire Purchase"}
    ownership = labels.get(vehicle["ownership"], vehicle["ownership"])

    lines = [f"🚗 *{vehicle['plate_or_nickname']}*\n", f"Ownership: {ownership}"]
    if remit_rate > 0:
        lines.append(f"Daily remittance: *{format_currency(currency, remit_rate)}*")
    lines.append(f"\nCurrency: {currency} · Timezone: {db_user['timezone']}")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_setremit(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    currency = db_user["currency"]
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await update.message.reply_text("No vehicle found. Run /start to set up.")
        return

    args = ctx.args
    if not args:
        current = await vehicle_svc.get_remittance_rate(vehicle["id"])
        await update.message.reply_text(
            f"Current remittance: *{format_currency(currency, current)}/day*\n\n"
            "To update: `/setremit 1200`",
            parse_mode="Markdown",
        )
        return

    try:
        amount = float(args[0].replace(",", ""))
        if amount < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Enter a valid amount, e.g. `/setremit 1200`", parse_mode="Markdown")
        return

    await vehicle_svc.update_remittance_rate(vehicle["id"], amount)
    await update.message.reply_text(
        f"✅ Remittance updated to *{format_currency(currency, amount)}/day* from today.\n"
        "Past days are unchanged — the old rate still applies to historical profit.",
        parse_mode="Markdown",
    )


async def cmd_morning(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    args = ctx.args
    if not args:
        status = "on ✅" if db_user.get("morning_push") else "off"
        push_time = db_user.get("morning_push_time", "07:00")
        await update.message.reply_text(
            f"Morning push is *{status}*\n"
            f"Time: *{push_time}* ({db_user['timezone']})\n\n"
            f"Turn on: `/morning on` or `/morning on 06:30`\n"
            f"Turn off: `/morning off`",
            parse_mode="Markdown",
        )
        return

    action = args[0].lower()

    if action == "off":
        await user_svc.update_user(uid, morning_push=0)
        for job in ctx.job_queue.get_jobs_by_name(f"morning_{uid}"):
            job.schedule_removal()
        await update.message.reply_text("Morning push turned off.")
        return

    if action == "on":
        time_str = args[1] if len(args) > 1 else "07:00"
        try:
            parts = time_str.split(":")
            h, m = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
            if not (0 <= h <= 23 and 0 <= m <= 59):
                raise ValueError
            time_str = f"{h:02d}:{m:02d}"
        except (ValueError, IndexError):
            await update.message.reply_text(
                "Invalid time. Use format: `/morning on 07:00`", parse_mode="Markdown"
            )
            return

        await user_svc.update_user(uid, morning_push=1, morning_push_time=time_str)

        vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
        if vehicle:
            from services.morning import schedule_push
            schedule_push(
                ctx.application,
                telegram_id=uid,
                user_db_id=db_user["id"],
                vehicle_id=vehicle["id"],
                currency=db_user["currency"],
                timezone=db_user["timezone"],
                push_time_str=time_str,
            )

        await update.message.reply_text(
            f"✅ Morning push set for *{time_str}* ({db_user['timezone']})\n"
            "I'll send your break-even every morning before your shift.",
            parse_mode="Markdown",
        )
        return

    await update.message.reply_text(
        "Usage: `/morning on [HH:MM]` or `/morning off`", parse_mode="Markdown"
    )


async def cmd_rest(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await update.message.reply_text("No vehicle found. Run /start to set up.")
        return

    success = await mark_rest_day(vehicle["id"], db_user["id"])
    if success:
        await update.message.reply_text(
            "🏖️ *Rest day logged.*\nNo remittance due today.\nUse /undo to remove if logged by mistake.",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text(
            "Today already has a remittance entry. Use /undo first if you need to change it."
        )


async def cmd_remit_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await update.message.reply_text("No vehicle found. Run /start to set up.")
        return

    owing_days, rate = await get_owing_days(vehicle["id"], db_user.get("log_cleared_at"))

    if not owing_days:
        await update.message.reply_text("No owing days — you're all caught up! ✅")
        return

    currency = db_user["currency"]
    count = len(owing_days)
    total = count * rate

    if count == 1:
        date_range = owing_days[0].strftime("%d %b %Y")
    else:
        date_range = f"{owing_days[0].strftime('%d %b')} → {owing_days[-1].strftime('%d %b %Y')}"

    ctx.user_data["pending"] = json.dumps({
        "type": "remittance_bulk",
        "amount_per_day": rate,
        "days": [str(d) for d in owing_days],
    })

    await update.message.reply_text(
        f"🏦 *Remit all owing days*\n\n"
        f"Period: {date_range}\n"
        f"Days owing: *{count}*  ·  Rate: *{format_currency(currency, rate)}/day*\n"
        f"Total: *{format_currency(currency, total)}*",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✓ Save all", callback_data="ct:remittance_bulk"),
            InlineKeyboardButton("✗ Cancel", callback_data="cn:trip"),
        ]]),
        parse_mode="Markdown",
    )


async def cmd_fuel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    currency = db_user["currency"]
    cleared = db_user.get("log_cleared_at")
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])

    args = ctx.args or []
    n_fills = 1
    if args and len(args) == 1 and args[0].isdigit():
        n_fills = max(1, min(10, int(args[0])))

    if n_fills > 1:
        async with get_db() as db:
            fill_rows = await db.fetch(
                """SELECT id, amount, litres, occurred_at
                   FROM expenses
                   WHERE user_id = $1 AND type = 'FUEL'
                     AND ($2::timestamptz IS NULL OR occurred_at >= $2)
                   ORDER BY occurred_at DESC
                   LIMIT $3""",
                db_user["id"], cleared, n_fills,
            )
            if not fill_rows:
                await update.message.reply_text(
                    "No fuel entries yet.\nLog fuel: `fuel 2000` or `fuel 2000 32l`",
                    parse_mode="Markdown",
                )
                return

            actual_n = len(fill_rows)
            periods = []
            for i, fill in enumerate(fill_rows):
                period_start = fill["occurred_at"]
                period_end = fill_rows[i - 1]["occurred_at"] if i > 0 else datetime.now(timezone.utc)

                trip_stats = await db.fetchrow(
                    """SELECT COALESCE(SUM(CASE WHEN paid=1 THEN amount ELSE 0 END),0) AS gross,
                              COUNT(CASE WHEN paid=1 THEN 1 END) AS paid_cnt
                       FROM trips WHERE user_id=$1
                       AND occurred_at >= $2 AND occurred_at < $3""",
                    db_user["id"], period_start, period_end,
                )
                remit_stats = None
                if vehicle:
                    remit_stats = await db.fetchrow(
                        """SELECT COALESCE(SUM(amount),0) AS total, COUNT(*) AS days_paid
                           FROM remittance_log WHERE vehicle_id=$1 AND status='PAID'
                           AND paid_on >= $2::date AND paid_on < $3::date""",
                        vehicle["id"], period_start, period_end,
                    )
                periods.append({
                    "fill": dict(fill),
                    "gross": float(trip_stats["gross"]) if trip_stats else 0.0,
                    "paid_cnt": int(trip_stats["paid_cnt"]) if trip_stats else 0,
                    "remit_total": float(remit_stats["total"]) if remit_stats else 0.0,
                    "remit_days": int(remit_stats["days_paid"]) if remit_stats else 0,
                })

        lines = [f"⛽ *Last {actual_n} fill{'s' if actual_n > 1 else ''}*\n"]
        total_fuel = total_net = 0.0

        for i, p in enumerate(periods):
            fill = p["fill"]
            fuel_cost = float(fill["amount"])
            gross = p["gross"]
            remit_total = p["remit_total"]
            net = gross - fuel_cost - remit_total
            total_fuel += fuel_cost
            total_net += net

            fill_date = fill["occurred_at"].date()
            if i == 0:
                days_ago = (date.today() - fill_date).days
                period_str = "today" if days_ago == 0 else f"{fill_date.strftime('%d %b')} → now  ({days_ago}d)"
            else:
                end_date = periods[i - 1]["fill"]["occurred_at"].date() - timedelta(days=1)
                period_len = (end_date - fill_date).days + 1
                period_str = f"{fill_date.strftime('%d %b')} → {end_date.strftime('%d %b')}  ({period_len}d)"

            fuel_str = format_currency(currency, fuel_cost)
            if fill["litres"]:
                fuel_str += f" · {fill['litres']:.0f}L"

            fill_num = actual_n - i
            lines.append(f"*Fill {fill_num}* — {period_str}")
            lines.append(f"  Fuel:    −{fuel_str}")
            lines.append(f"  Earned:  *{format_currency(currency, gross)}*  ({p['paid_cnt']} trips)")
            if remit_total > 0:
                lines.append(f"  Remit:   −*{format_currency(currency, remit_total)}*  ({p['remit_days']}d)")
            sign = "+" if net >= 0 else ""
            lines.append(f"  Net:     *{sign}{format_currency(currency, net)}*\n")

        lines.append("──────────────────")
        lines.append(f"Total fuel:  *−{format_currency(currency, total_fuel)}*")
        sign = "+" if total_net >= 0 else ""
        lines.append(f"Combined net: *{sign}{format_currency(currency, total_net)}*")
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")
        return

    async with get_db() as db:
        last_fill = await db.fetchrow(
            """SELECT occurred_at, amount FROM expenses
               WHERE user_id = $1 AND type = 'FUEL'
                 AND ($2::timestamptz IS NULL OR occurred_at >= $2)
               ORDER BY occurred_at DESC LIMIT 1""",
            db_user["id"], cleared,
        )
        since_paid = since_owed = since_remit = None
        if last_fill:
            fill_ts = last_fill["occurred_at"]
            fill_date = fill_ts.date()
            since_paid = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS gross, COUNT(*) AS cnt
                   FROM trips WHERE user_id = $1 AND paid = 1
                     AND occurred_at >= $2""",
                db_user["id"], fill_ts,
            )
            since_owed = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS gross, COUNT(*) AS cnt
                   FROM trips WHERE user_id = $1 AND paid = 0
                     AND occurred_at >= $2""",
                db_user["id"], fill_ts,
            )
            if vehicle:
                since_remit = await db.fetchrow(
                    """SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS days
                       FROM remittance_log WHERE vehicle_id = $1 AND status = 'PAID'
                         AND paid_on >= $2""",
                    vehicle["id"], fill_date,
                )
        rows = await db.fetch(
            """SELECT DATE_TRUNC('month', occurred_at) AS month,
                      SUM(amount) AS total, SUM(litres) AS total_litres, COUNT(*) AS fills
               FROM expenses
               WHERE user_id = $1 AND type = 'FUEL'
                 AND ($2::timestamptz IS NULL OR occurred_at >= $2)
               GROUP BY DATE_TRUNC('month', occurred_at)
               ORDER BY month DESC LIMIT 6""",
            db_user["id"], cleared,
        )

    if not rows:
        await update.message.reply_text(
            "No fuel entries yet.\nLog fuel: `fuel 2000` or `fuel 2000 32l` to track cost per litre.",
            parse_mode="Markdown",
        )
        return

    lines = ["⛽ *Fuel — last 6 months*\n"]

    if last_fill:
        fill_date = last_fill["occurred_at"].date()
        days_ago = (date.today() - fill_date).days
        fill_label = "today" if days_ago == 0 else f"{days_ago}d ago"
        fill_day_str = fill_date.strftime("%b %d").replace(" 0", " ")

        gross = float(since_paid["gross"]) if since_paid else 0.0
        paid_cnt = int(since_paid["cnt"]) if since_paid else 0
        owed = float(since_owed["gross"]) if since_owed else 0.0
        owed_cnt = int(since_owed["cnt"]) if since_owed else 0
        fuel_cost = float(last_fill["amount"])
        remit_total = float(since_remit["total"]) if since_remit else 0.0
        remit_days = int(since_remit["days"]) if since_remit else 0
        net = gross - fuel_cost - remit_total

        lines.append(f"*Since last fill* ({fill_label} — {fill_day_str}):")
        lines.append(f"Earned:  *{format_currency(currency, gross)}*  ({paid_cnt} trips)")
        if owed > 0:
            lines.append(f"Owed:   +*{format_currency(currency, owed)}*  ({owed_cnt} unpaid)")
        lines.append("─────")
        lines.append(f"Fuel:   −*{format_currency(currency, fuel_cost)}*")
        if remit_total > 0:
            lines.append(f"Remit:  −*{format_currency(currency, remit_total)}*  ({remit_days}d paid)")
        sign = "+" if net >= 0 else ""
        lines.append(f"Net:    *{sign}{format_currency(currency, net)}*")
        lines.append("──────────────────")

    for r in rows:
        month_str = r["month"].strftime("%b %Y")
        total = r["total"]
        fills = r["fills"]
        litres = r["total_litres"]
        line = f"*{month_str}* — {format_currency(currency, total)}  ({fills} fills)"
        if litres:
            cpl = total / litres
            line += f"\n  {litres:.0f} L · {format_currency(currency, cpl)}/L"
        lines.append(line)

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_costs(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    args = list(ctx.args or [])
    currency = db_user["currency"]
    cleared = db_user.get("log_cleared_at")

    # Optional type filter (first arg)
    type_filter = None
    if args and args[0].lower() in _COST_TYPE_ALIASES:
        type_filter = _COST_TYPE_ALIASES[args.pop(0).lower()]

    # Optional period / date (remaining args)
    start_date = end_date = None
    limit = 15
    period_label = "last 15"

    if args:
        kw = args[0].lower()
        if kw == "week":
            start_date = date.today() - timedelta(days=6)
            period_label = "last 7 days"
            limit = 100
        elif kw == "month":
            today = date.today()
            start_date = date(today.year, today.month, 1)
            period_label = today.strftime("%B")
            limit = 100
        else:
            resolved = _parse_summary_date(args)
            if resolved is None:
                await update.message.reply_text(
                    "Usage: `costs [type] [week|month|date]`\n"
                    "E.g. `costs fuel week`, `costs aug 15`, `costs repair month`",
                    parse_mode="Markdown",
                )
                return
            start_date = end_date = resolved
            period_label = resolved.strftime("%d %b")
            limit = 100

    icon_map = {
        "FUEL": "⛽", "REPAIR": "🔧", "WASHING": "🚿", "FINE": "📋",
        "INSURANCE": "🛡️", "TYRE": "🔄", "ACCESSORY": "🔩", "OTHER": "📎",
    }

    async with get_db() as db:
        rows = await db.fetch(
            """SELECT type, amount, note, litres, occurred_at
               FROM expenses
               WHERE user_id = $1
                 AND ($2::text IS NULL OR type = $2)
                 AND ($3::date IS NULL OR DATE(occurred_at) >= $3)
                 AND ($4::date IS NULL OR DATE(occurred_at) <= $4)
                 AND ($5::timestamptz IS NULL OR occurred_at >= $5)
               ORDER BY occurred_at DESC
               LIMIT $6""",
            db_user["id"], type_filter, start_date, end_date, cleared, limit,
        )

    if not rows:
        label = _COST_TYPE_LABELS.get(type_filter, "expense").lower() if type_filter else "expense"
        await update.message.reply_text(f"No {label} expenses found for that period.")
        return

    type_label = _COST_TYPE_LABELS.get(type_filter, "All") if type_filter else "All"
    lines = [f"💸 *{type_label} costs — {period_label}*\n"]

    by_type: dict[str, float] = {}
    grand_total = 0.0
    for r in rows:
        etype = r["type"]
        amt = float(r["amount"])
        grand_total += amt
        by_type[etype] = by_type.get(etype, 0.0) + amt

        day_str = r["occurred_at"].strftime("%d %b")
        icon = icon_map.get(etype, "💸")
        type_str = f" {_COST_TYPE_LABELS.get(etype, etype.title())}" if not type_filter else ""
        line = f"{icon} `{day_str}` — *{format_currency(currency, amt)}*{type_str}"
        if r["note"]:
            line += f" · {r['note']}"
        if r["litres"]:
            cpl = amt / r["litres"]
            line += f" · {r['litres']:.0f}L ({format_currency(currency, cpl)}/L)"
        lines.append(line)

    lines.append("──────────────────")
    if not type_filter and len(by_type) > 1:
        for etype, total in sorted(by_type.items(), key=lambda x: -x[1]):
            lbl = _COST_TYPE_LABELS.get(etype, etype.title())
            lines.append(f"{lbl}: {format_currency(currency, total)}")
    lines.append(f"*Total: {format_currency(currency, grand_total)}*")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    args = ctx.args or []
    period_text = " ".join(args).strip() if args else None

    if not period_text:
        await update.message.reply_text(
            "📊 *Export report*\n\nChoose a period:",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("Today", callback_data="report:today"),
                    InlineKeyboardButton("This week", callback_data="report:week"),
                    InlineKeyboardButton("Last week", callback_data="report:last_week"),
                ],
                [
                    InlineKeyboardButton("This month", callback_data="report:month"),
                    InlineKeyboardButton("Last month", callback_data="report:last_month"),
                ],
                [
                    InlineKeyboardButton("This year", callback_data="report:year"),
                    InlineKeyboardButton("Last year", callback_data="report:last_year"),
                ],
            ]),
            parse_mode="Markdown",
        )
        return

    year = _parse_year(period_text)
    if year is not None:
        await _send_year_report(update.message, db_user, year)
        return

    parsed = parse_report_period(period_text)
    if not parsed:
        await update.message.reply_text(
            "Couldn't understand that period. Try:\n"
            "`report today` · `report week` · `report last week`\n"
            "`report month` · `report last month`\n"
            "`report year` · `report last year` · `report 2025`\n"
            "`report august` · `report aug 2025`\n"
            "`report aug 17 to 31` · `report from aug 17 to sep 5`",
            parse_mode="Markdown",
        )
        return

    await _send_report(update.message, db_user, *parsed)


async def _send_year_report(message, db_user: dict, year: int) -> None:
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await message.reply_text("No vehicle found. Run /start to set up.")
        return

    wait_msg = await message.reply_text(f"⏳ Building {year} annual report…")
    excel_bytes, filename = await build_year_report(
        db_user["id"], vehicle["id"], year,
        db_user["currency"], cleared_at=db_user.get("log_cleared_at"),
    )
    doc = io.BytesIO(excel_bytes)
    doc.name = filename
    await message.reply_document(
        doc,
        caption=f"📊 *{year} Annual Report*",
        parse_mode="Markdown",
        filename=filename,
    )
    await wait_msg.delete()


async def _send_report(message, db_user: dict, start, end, display_label: str, filename_label: str) -> None:
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    if not vehicle:
        await message.reply_text("No vehicle found. Run /start to set up.")
        return

    wait_msg = await message.reply_text(f"⏳ Building {display_label} report…")

    excel_bytes, filename = await build_report(
        db_user["id"], vehicle["id"], start, end, display_label, filename_label,
        db_user["currency"], cleared_at=db_user.get("log_cleared_at"),
    )

    doc = io.BytesIO(excel_bytes)
    doc.name = filename
    await message.reply_document(
        doc,
        caption=f"📊 *{display_label} report*",
        parse_mode="Markdown",
        filename=filename,
    )
    await wait_msg.delete()


async def cmd_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    async with get_db() as db:
        logs = await db.fetch(
            "SELECT id, action_type, snapshot FROM action_log WHERE user_id = $1 ORDER BY created_at DESC LIMIT 3",
            db_user["id"],
        )

    if not logs:
        await update.message.reply_text("No recent entries to edit.")
        return

    currency = db_user["currency"]
    buttons = []
    for log in logs:
        snap = json.loads(log["snapshot"])
        label = format_log_label(log["action_type"], snap, currency)
        buttons.append([InlineKeyboardButton(f"✏️ {label}", callback_data=f"edit_sel:{log['id']}")])

    await update.message.reply_text(
        "✏️ *Edit an entry*\n\nSelect which one to edit:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown",
    )


async def cmd_delete(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    args = ctx.args or []
    target = _parse_summary_date(args)
    if target is None:
        await update.message.reply_text(
            "Couldn't understand the date. Try:\n"
            "`delete` — today's entries\n"
            "`delete yesterday`\n"
            "`delete aug 8`",
            parse_mode="Markdown",
        )
        return

    currency = db_user["currency"]

    async with get_db() as db:
        logs = await db.fetch(
            """SELECT id, action_type, snapshot FROM action_log
               WHERE user_id = $1 AND DATE(created_at) = $2
               ORDER BY created_at DESC""",
            db_user["id"], target,
        )

    if not logs:
        day_label = "today" if target == date.today() else target.strftime("%d %b %Y")
        await update.message.reply_text(f"No entries logged on {day_label}.")
        return

    day_label = "today" if target == date.today() else target.strftime("%d %b %Y")
    buttons = []
    for log in logs:
        snap = json.loads(log["snapshot"])
        label = format_log_label(log["action_type"], snap, currency)
        buttons.append([InlineKeyboardButton(f"🗑 {label}", callback_data=f"del_sel:{log['id']}")])

    await update.message.reply_text(
        f"🗑 *Delete an entry — {day_label}*\n\nTap the entry you want to remove:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown",
    )


async def cmd_clear(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    await update.message.reply_text(
        "⚠️ *Clear your logs?*\n\n"
        "All views (today, week, month, fuel, clients) will start fresh from now.\n"
        "Your data is never deleted — export your full history anytime with `report`.\n\n"
        "_Undo and redo history will also be cleared._",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✓ Clear now", callback_data="logclear:confirm"),
            InlineKeyboardButton("✗ Cancel", callback_data="logclear:cancel"),
        ]]),
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    currency = (db_user or {}).get("currency", "₺")

    await update.message.reply_text(
        f"*Driver Ledger — Commands*\n\n"
        f"*Logging (just type):*\n"
        f"`450` — trip for {currency}450\n"
        f"`450 kyrenia` — trip with destination\n"
        f"`450 kyrenia mrs adama` — trip + client\n"
        f"`450 kyrenia mrs adama unpaid` — unpaid trip\n"
        f"`450 kyrenia on aug 13` — log trip for a past day\n"
        f"`fuel 2000` — fuel expense\n"
        f"`fuel 2000 32l` — fuel with litres\n"
        f"`fuel 2000 32l on aug 15` — fuel for a past day\n"
        f"`repair 600 bumper` — repair\n"
        f"`washing 120` — car wash\n"
        f"`remit 1050` — remittance paid today\n"
        f"`remit 1050 aug 5 to aug 10` — remit a date range\n"
        f"`remit all` — remit all owing days at current rate\n\n"
        f"*Commands (type with or without `/`):*\n"
        f"`day 3600` — log full day earnings\n"
        f"`undo` — remove last entry\n"
        f"`redo` — restore last undone entry\n"
        f"`edit` — edit one of the last 3 entries\n"
        f"`delete` — delete any entry from today\n"
        f"`delete yesterday` — delete any entry from a past day\n"
        f"`clear` — start fresh (data kept, views reset)\n"
        f"`today` — today's profit & break-even\n"
        f"`summary yesterday` — full detail for any day\n"
        f"`summary last 3` — last 3 days profit chart\n"
        f"`rest` — mark today as a rest day (no remittance)\n"
        f"`morning on 07:00` — daily break-even push before your shift\n"
        f"`week` — weekly summary\n"
        f"`month` — monthly summary\n"
        f"`fuel` — fuel cost history & P&L since last fill\n"
        f"`fills 2` — compare last N fill cycles (or `/fuel 2`)\n"
        f"`costs` — expense history (last 15)\n"
        f"`costs fuel week` — fuel expenses this week\n"
        f"`costs aug 15` — expenses on a specific date\n"
        f"`owed` — unpaid trips by client\n"
        f"`clients` — top 10 clients\n"
        f"`clientreport` — all clients with totals & trips\n"
        f"`clientreport month` · `clientreport year` · `clientreport aug`\n"
        f"`setremit 1200` — update daily remittance rate\n"
        f"`car` — vehicle & remittance settings\n"
        f"`report` — export Excel report\n"
        f"`report august` · `report last month` · `report last week`\n"
        f"`report year` · `report last year` · `report 2025`\n"
        f"`privacy` — privacy info\n"
        f"`/deleteme` — delete your account\n",
        parse_mode="Markdown",
    )


async def cmd_privacy(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "*Privacy*\n\n"
        "Driver Ledger stores the data you type to track your earnings.\n\n"
        "If you log passenger names: we store only the name you type — no phone numbers "
        "or addresses. Please don't enter more than a first name or nickname. Passenger "
        "names are personal data of third parties who haven't consented; handle carefully.\n\n"
        "Your data is never shared with other accounts.\n\n"
        "To delete everything: /deleteme",
        parse_mode="Markdown",
    )


async def cmd_deleteme(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "⚠️ *What would you like to delete?*\n\n"
        "Passenger names are personal data of third parties — you can remove them without losing your earnings history.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑 Passenger names only", callback_data="delete:passengers")],
            [InlineKeyboardButton("💥 Delete everything", callback_data="delete:confirm")],
            [InlineKeyboardButton("Cancel", callback_data="delete:cancel")],
        ]),
        parse_mode="Markdown",
    )


_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2,
    "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def _parse_summary_date(args: list) -> date | None:
    today = date.today()
    if not args:
        return today
    text = " ".join(args).lower().strip()
    if text in ("today", ""):
        return today
    if text == "yesterday":
        return today - timedelta(days=1)
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    parts = text.split()
    if len(parts) == 2:
        a, b = parts
        if a in _MONTHS and b.isdigit():
            month, day = _MONTHS[a], int(b)
        elif b in _MONTHS and a.isdigit():
            month, day = _MONTHS[b], int(a)
        else:
            return None
        year = today.year
        try:
            d = date(year, month, day)
            return date(year - 1, month, day) if d > today else d
        except ValueError:
            return None
    if len(parts) == 1 and parts[0].isdigit():
        try:
            return date(today.year, today.month, int(parts[0]))
        except ValueError:
            return None
    return None


def _parse_year(text: str) -> int | None:
    t = text.strip().lower()
    today = date.today()
    if t in ("year", "this year"):
        return today.year
    if t == "last year":
        return today.year - 1
    if t.isdigit() and len(t) == 4:
        y = int(t)
        if 2000 <= y <= today.year:
            return y
    return None


async def _cmd_summary_range(update, ctx, db_user: dict, n: int) -> None:
    currency = db_user["currency"]
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    remit_rate = await vehicle_svc.get_remittance_rate(vehicle["id"]) if vehicle else 0.0
    today = date.today()
    start = today - timedelta(days=n - 1)
    cleared = db_user.get("log_cleared_at")
    effective_start = max(start, cleared.date()) if cleared and cleared.date() > start else start

    async with get_db() as db:
        trip_rows = await db.fetch(
            """SELECT DATE(occurred_at) AS day,
                      COALESCE(SUM(CASE WHEN paid = 1 THEN amount ELSE 0 END), 0) AS gross,
                      COALESCE(SUM(CASE WHEN paid = 0 THEN amount ELSE 0 END), 0) AS owed
               FROM trips WHERE user_id = $1 AND DATE(occurred_at) >= $2
                 AND ($3::timestamptz IS NULL OR occurred_at >= $3)
               GROUP BY DATE(occurred_at)""",
            db_user["id"], effective_start, cleared,
        )
        expense_rows = await db.fetch(
            """SELECT DATE(occurred_at) AS day, COALESCE(SUM(amount), 0) AS costs
               FROM expenses WHERE user_id = $1 AND DATE(occurred_at) >= $2
                 AND ($3::timestamptz IS NULL OR occurred_at >= $3)
               GROUP BY DATE(occurred_at)""",
            db_user["id"], effective_start, cleared,
        )
        remit_rows = await db.fetch(
            "SELECT paid_on AS day, status, amount FROM remittance_log WHERE vehicle_id = $1 AND paid_on >= $2",
            vehicle["id"] if vehicle else 0, effective_start,
        ) if vehicle else []

    trips_by_day = {r["day"]: r for r in trip_rows}
    costs_by_day = {r["day"]: float(r["costs"]) for r in expense_rows}
    remit_by_day = {r["day"]: r for r in remit_rows}

    days = []
    d = effective_start
    while d <= today:
        tr = trips_by_day.get(d)
        gross = float(tr["gross"]) if tr else 0.0
        owed = float(tr["owed"]) if tr else 0.0
        costs = costs_by_day.get(d, 0.0)
        remit_r = remit_by_day.get(d)
        if remit_r and remit_r["status"] in ("REST",):
            remit = 0.0
        elif remit_r and remit_r["status"] == "PAID":
            remit = float(remit_r["amount"])
        else:
            remit = remit_rate
        profit = gross - costs - remit
        days.append({"date": d, "gross": gross, "owed": owed, "costs": costs, "profit": profit})
        d += timedelta(days=1)

    if not days:
        await update.message.reply_text("No data for that period.")
        return

    profits = [d["profit"] for d in days]
    bar_max = max((abs(p) for p in profits), default=1) or 1

    total_gross = sum(d["gross"] for d in days)
    total_owed = sum(d["owed"] for d in days)
    total_costs = sum(d["costs"] for d in days)
    total_profit = sum(d["profit"] for d in days)

    label = f"Last {n} days" if effective_start == start else f"Last {n} days (since clear)"
    lines = [f"📋 *{label}*\n"]

    for d in days:
        profit = d["profit"]
        bar_len = min(8, round(abs(profit) / bar_max * 8))
        bar = ("█" if profit >= 0 else "▒") * bar_len + "░" * (8 - bar_len)
        sign = "+" if profit >= 0 else ""
        day_label = d["date"].strftime("%a") + " " + str(d["date"].day)
        owed_note = f" (+{format_currency(currency, d['owed'])} owed)" if d["owed"] > 0 else ""
        lines.append(f"`{day_label:<7}` {bar}  {sign}{format_currency(currency, profit)}{owed_note}")

    lines.append("\n──────────────────")
    lines.append(f"Earned:  *{format_currency(currency, total_gross)}*")
    if total_owed > 0:
        lines.append(f"Owed:    *+{format_currency(currency, total_owed)}*")
    if total_costs > 0:
        lines.append(f"Costs:   *−{format_currency(currency, total_costs)}*")
    sign = "+" if total_profit >= 0 else ""
    lines.append(f"Profit:  *{sign}{format_currency(currency, total_profit)}*")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_summary(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please run /start first.")
        return

    args = ctx.args or []

    if args and args[0].lower() == "last":
        try:
            n = int(args[1])
            if not (1 <= n <= 90):
                raise ValueError
        except (IndexError, ValueError):
            await update.message.reply_text(
                "Usage: `summary last 3` or `summary last 7 days`",
                parse_mode="Markdown",
            )
            return
        await _cmd_summary_range(update, ctx, db_user, n)
        return

    target = _parse_summary_date(args)
    if target is None:
        await update.message.reply_text(
            "Couldn't understand the date. Try:\n"
            "`summary yesterday`\n"
            "`summary last 3`\n"
            "`summary aug 8`\n"
            "`summary 2026-08-08`",
            parse_mode="Markdown",
        )
        return

    currency = db_user["currency"]
    vehicle = await vehicle_svc.get_active_vehicle(db_user["id"])
    cleared = db_user.get("log_cleared_at")

    # For an explicit historical date query, don't apply the clear filter if the
    # target day predates the clear — the user wants to see that day's actual data.
    if cleared and target < cleared.date():
        effective_cleared = None
    else:
        effective_cleared = cleared

    try:
        async with get_db() as db:
            paid = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS gross, COUNT(*) AS cnt
                   FROM trips WHERE user_id = $1 AND DATE(occurred_at) = $2 AND paid = 1
                     AND occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)""",
                db_user["id"], target, effective_cleared,
            )
            unpaid = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS gross, COUNT(*) AS cnt
                   FROM trips WHERE user_id = $1 AND DATE(occurred_at) = $2 AND paid = 0
                     AND occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)""",
                db_user["id"], target, effective_cleared,
            )
            trip_rows = await db.fetch(
                """SELECT t.amount, t.destination, t.paid, t.occurred_at,
                          p.display_name AS passenger
                   FROM trips t LEFT JOIN passengers p ON p.id = t.passenger_id
                   WHERE t.user_id = $1 AND DATE(t.occurred_at) = $2
                     AND t.occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)
                   ORDER BY t.occurred_at""",
                db_user["id"], target, effective_cleared,
            )
            fuel = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS total, COALESCE(SUM(litres), 0) AS litres
                   FROM expenses WHERE user_id = $1 AND type = 'FUEL' AND DATE(occurred_at) = $2
                     AND occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)""",
                db_user["id"], target, effective_cleared,
            )
            other_exp = await db.fetchrow(
                """SELECT COALESCE(SUM(amount), 0) AS total
                   FROM expenses WHERE user_id = $1 AND type != 'FUEL' AND DATE(occurred_at) = $2
                     AND occurred_at >= COALESCE($3, '2000-01-01'::timestamptz)""",
                db_user["id"], target, effective_cleared,
            )
            remit_row = await db.fetchrow(
                """SELECT amount, status FROM remittance_log
                   WHERE vehicle_id = $1 AND paid_on = $2""",
                vehicle["id"] if vehicle else 0, target,
            ) if vehicle else None
    except Exception:
        _logger.error("cmd_summary DB error for user %s target %s", uid, target, exc_info=True)
        await update.message.reply_text("Couldn't load summary — please try again in a moment.")
        return

    day_str = target.strftime("%A, %d %b %Y")
    lines = [f"📋 *{day_str}*\n"]

    total_trips = paid["cnt"] + unpaid["cnt"]
    if total_trips == 0:
        lines.append("No trips recorded this day.")
    else:
        lines.append(f"🚗 *Trips* ({total_trips})")
        if paid["cnt"] > 0:
            lines.append(f"  ✅ Paid: {paid['cnt']} — {format_currency(currency, paid['gross'])}")
        if unpaid["cnt"] > 0:
            lines.append(f"  ❌ Owed: {unpaid['cnt']} — {format_currency(currency, unpaid['gross'])}")
        for t in trip_rows[:20]:
            icon = "✅" if t["paid"] else "❌"
            parts = [f"  {icon} {format_currency(currency, t['amount'])}"]
            if t["destination"]:
                parts.append(t["destination"])
            if t["passenger"]:
                parts.append(f"({t['passenger']})")
            parts.append(t["occurred_at"].strftime("%H:%M"))
            lines.append(" · ".join(parts))
        if len(trip_rows) > 20:
            lines.append(f"  _...and {len(trip_rows) - 20} more_")

    if fuel["total"] > 0:
        fuel_line = f"\n⛽ Fuel: {format_currency(currency, fuel['total'])}"
        if fuel["litres"] > 0:
            fuel_line += f" ({fuel['litres']:.0f}L)"
        lines.append(fuel_line)
    if other_exp["total"] > 0:
        lines.append(f"🔧 Other costs: {format_currency(currency, other_exp['total'])}")

    if remit_row:
        status = remit_row["status"].lower()
        if status == "paid":
            lines.append(f"\n🏦 Remittance: ✅ {format_currency(currency, remit_row['amount'])} paid")
        elif status == "rest":
            lines.append("\n🏦 Remittance: 🏖️ rest day")
    elif vehicle:
        rate = await vehicle_svc.get_remittance_rate(vehicle["id"])
        if rate > 0:
            lines.append(f"\n🏦 Remittance: ⚠️ {format_currency(currency, rate)} not logged")

    total_costs = fuel["total"] + other_exp["total"]
    remit_paid = remit_row["amount"] if remit_row and remit_row["status"] == "PAID" else 0.0
    net = paid["gross"] - total_costs - remit_paid

    lines.append("\n──────────────────")
    sign = "+" if net >= 0 else ""
    lines.append(f"Net profit (paid): *{sign}{format_currency(currency, net)}*")
    if unpaid["gross"] > 0:
        incl = net + unpaid["gross"]
        sign2 = "+" if incl >= 0 else ""
        lines.append(f"Incl. owed: *{sign2}{format_currency(currency, incl)}*")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")
