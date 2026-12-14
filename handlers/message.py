import json
import time
from datetime import date, datetime, timedelta
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from parser.nlp import parse_message
from services import users as user_svc
from services import vehicles as vehicle_svc
from db.database import get_db
from utils.formatting import format_currency
from handlers.commands import (
    cmd_undo, cmd_redo, cmd_day, cmd_today, cmd_week, cmd_month,
    cmd_clients, cmd_owed, cmd_setremit, cmd_car, cmd_rest, cmd_morning,
    cmd_fuel, cmd_help, cmd_privacy, cmd_report, cmd_edit, cmd_clear,
    cmd_summary, cmd_costs, cmd_delete, cmd_remit_all, _parse_summary_date,
)
from utils.formatting import snapshot_to_hint

_PARSE_RATE_LIMIT = 10  # max parse_message calls per user per 60 seconds

# Single-word commands — route only when text is exactly this word
_EXACT_CMDS = {
    "undo": cmd_undo,
    "redo": cmd_redo,
    "today": cmd_today,
    "week": cmd_week,
    "month": cmd_month,
    "clients": cmd_clients,
    "owed": cmd_owed,
    "car": cmd_car,
    "rest": cmd_rest,
    "remit all": cmd_remit_all,
    "help": cmd_help,
    "privacy": cmd_privacy,
    "fuel": cmd_fuel,
    "last fill": cmd_fuel,
    "since last fill": cmd_fuel,
    "edit": cmd_edit,
    "clear": cmd_clear,
}

# First-word commands — route when text starts with this word, pass remainder as args
_PREFIX_CMDS = {
    "day": cmd_day,
    "setremit": cmd_setremit,
    "morning": cmd_morning,
    "report": cmd_report,
    "summary": cmd_summary,
    "costs": cmd_costs,
    "delete": cmd_delete,
    "fills": cmd_fuel,
}


async def handle_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    text = update.message.text.strip()

    db_user = await user_svc.get_user(uid)
    if not db_user or not db_user["onboarded"]:
        await update.message.reply_text("Please set up your account first with /start")
        return

    # Partial payment: just a number, no NLP — exempt from rate limit
    if ctx.user_data.get("paying_passenger"):
        await _handle_partial_payment(update, ctx, db_user)
        return

    # Rate-limit parse_message calls (edit replies and free text both call the NLP parser)
    now = time.monotonic()
    bucket = [t for t in ctx.user_data.get("_rl_calls", []) if now - t < 60]
    if len(bucket) >= _PARSE_RATE_LIMIT:
        await update.message.reply_text("Too many requests — please wait a moment.")
        return
    ctx.user_data["_rl_calls"] = bucket + [now]

    # Editing state: user tapped an entry and must send corrected text
    if ctx.user_data.get("editing"):
        await _handle_edit_reply(update, ctx, db_user)
        return

    # Command keyword routing — no slash needed
    lower = text.lower()
    if lower in _EXACT_CMDS:
        await _EXACT_CMDS[lower](update, ctx)
        return

    words = lower.split()
    if words[0] in _PREFIX_CMDS:
        ctx.args = text.split()[1:]
        await _PREFIX_CMDS[words[0]](update, ctx)
        return

    parsed = await parse_message(text)

    if not parsed:
        await update.message.reply_text(
            "I didn't understand that. Try:\n"
            "`450` — log a trip\n"
            "`fuel 2000` — log fuel\n"
            "`day 3600` — log full day\n"
            "`help` — all commands",
            parse_mode="Markdown",
        )
        return

    currency = db_user["currency"]
    entry_type = parsed["type"]

    if entry_type == "trip":
        await _confirm_trip(update, ctx, parsed, currency, db_user["id"])
    elif entry_type == "expense":
        await _confirm_expense(update, ctx, parsed, currency, db_user["id"])
    elif entry_type == "remittance":
        await _confirm_remittance(update, ctx, parsed, currency, db_user["id"])
    else:
        await update.message.reply_text(
            "I didn't understand that. Try:\n"
            "`450` — log a trip\n"
            "`450 kyrenia mrs adama unpaid` — unpaid trip\n"
            "`fuel 2000` — log fuel\n"
            "`/help` — all commands",
            parse_mode="Markdown",
        )


async def _confirm_trip(update, ctx, parsed, currency, user_db_id):
    amount = parsed["amount"]
    destination = parsed.get("destination")
    passenger = parsed.get("passenger")
    paid = parsed.get("paid", True)
    method = parsed.get("payment_method", "CASH")
    date_str = parsed.get("date_str")

    occurred_at_iso = None
    date_label = None
    if date_str:
        resolved = _parse_summary_date(date_str.split())
        if resolved and resolved != date.today():
            occurred_at_iso = datetime(resolved.year, resolved.month, resolved.day, 12, 0).isoformat()
            date_label = resolved.strftime("%d %b %Y")

    lines = [f"*{format_currency(currency, amount)}*"]
    if date_label:
        lines.append(f"Date: {date_label}")
    if destination:
        lines.append(f"To: {destination}")
    if passenger:
        lines.append(f"Client: {passenger}")
    paid_str = ("Cash" if method == "CASH" else method.title()) + " ✅" if paid else "Unpaid ❌ (→ /owed)"
    lines.append(f"Paid: {paid_str}")

    ctx.user_data["pending"] = json.dumps({
        "type": "trip", "amount": amount,
        "destination": destination, "passenger": passenger,
        "paid": paid, "payment_method": method,
        "user_db_id": user_db_id,
        "occurred_at": occurred_at_iso,
    })

    await update.message.reply_text(
        "💰 *New trip*\n" + "\n".join(lines),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✓ Save", callback_data="ct:trip"),
            InlineKeyboardButton("✗ Cancel", callback_data="cn:trip"),
        ]]),
        parse_mode="Markdown",
    )


async def _confirm_expense(update, ctx, parsed, currency, user_db_id):
    etype = parsed["expense_type"]
    amount = parsed["amount"]
    note = parsed.get("note")
    litres = parsed.get("litres")
    date_str = parsed.get("date_str")

    occurred_at_iso = None
    date_label = None
    if date_str:
        resolved = _parse_summary_date(date_str.split())
        if resolved and resolved != date.today():
            occurred_at_iso = datetime(resolved.year, resolved.month, resolved.day, 12, 0).isoformat()
            date_label = resolved.strftime("%d %b %Y")

    icons = {"FUEL": "⛽", "REPAIR": "🔧", "WASHING": "🚿", "FINE": "📋",
             "INSURANCE": "🛡️", "TYRE": "🔄", "ACCESSORY": "🔩", "OTHER": "📎"}
    icon = icons.get(etype, "💸")

    lines = [f"*{format_currency(currency, amount)}*", f"Type: {etype.title()}"]
    if date_label:
        lines.append(f"Date: {date_label}")
    if note:
        lines.append(f"Note: {note}")
    if litres:
        lines.append(f"Litres: {litres}L — cost/L: {format_currency(currency, amount / litres)}")

    ctx.user_data["pending"] = json.dumps({
        "type": "expense", "expense_type": etype,
        "amount": amount, "note": note,
        "litres": litres, "odometer": parsed.get("odometer"),
        "user_db_id": user_db_id,
        "occurred_at": occurred_at_iso,
    })

    await update.message.reply_text(
        f"{icon} *{etype.title()} expense*\n" + "\n".join(lines),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✓ Save", callback_data="ct:expense"),
            InlineKeyboardButton("✗ Cancel", callback_data="cn:expense"),
        ]]),
        parse_mode="Markdown",
    )


async def _confirm_remittance(update, ctx, parsed, currency, user_db_id):
    amount = parsed["amount"]
    date_str = parsed.get("date_str")

    if date_str and " to " in date_str.lower():
        await _confirm_remittance_range(update, ctx, amount, date_str, currency, user_db_id)
        return

    target_date = date.today()
    date_label = None
    if date_str:
        resolved = _parse_summary_date(date_str.split())
        if not resolved:
            await update.message.reply_text(
                f"Couldn't understand the date `{date_str}`.\n"
                "Try: `remit 1050 yesterday`, `remit 1050 aug 8`, or `remit 1050 aug 5 to aug 10`",
                parse_mode="Markdown",
            )
            return
        target_date = resolved
        if target_date != date.today():
            date_label = target_date.strftime("%d %b %Y")

    ctx.user_data["pending"] = json.dumps({
        "type": "remittance", "amount": amount,
        "paid_on": str(target_date), "user_db_id": user_db_id,
    })

    text = f"🏦 *Remittance paid*\n*{format_currency(currency, amount)}*"
    if date_label:
        text += f"\nDate: {date_label}"

    await update.message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✓ Save", callback_data="ct:remittance"),
            InlineKeyboardButton("✗ Cancel", callback_data="cn:remittance"),
        ]]),
        parse_mode="Markdown",
    )


async def _confirm_remittance_range(update, ctx, amount: float, date_str: str, currency: str, user_db_id: int):
    parts = date_str.lower().split(" to ", 1)
    start_date = _parse_summary_date(parts[0].strip().split())
    end_date = _parse_summary_date(parts[1].strip().split()) if len(parts) > 1 else None

    if not start_date or not end_date:
        await update.message.reply_text(
            f"Couldn't parse the date range `{date_str}`.\n"
            "Try: `remit 1050 aug 5 to aug 10`",
            parse_mode="Markdown",
        )
        return

    if end_date < start_date:
        await update.message.reply_text("End date can't be before start date.")
        return

    today = date.today()
    if end_date > today:
        end_date = today

    days = []
    d = start_date
    while d <= end_date:
        days.append(d)
        d += timedelta(days=1)

    count = len(days)
    total = count * amount
    date_range = f"{start_date.strftime('%d %b')} → {end_date.strftime('%d %b %Y')}"

    ctx.user_data["pending"] = json.dumps({
        "type": "remittance_bulk",
        "amount_per_day": amount,
        "days": [str(d) for d in days],
    })

    await update.message.reply_text(
        f"🏦 *Remittance — date range*\n\n"
        f"Period: {date_range}\n"
        f"Days: *{count}*  ·  Rate: *{format_currency(currency, amount)}/day*\n"
        f"Total: *{format_currency(currency, total)}*",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✓ Save", callback_data="ct:remittance_bulk"),
            InlineKeyboardButton("✗ Cancel", callback_data="cn:remittance"),
        ]]),
        parse_mode="Markdown",
    )


async def _handle_edit_reply(update, ctx, db_user: dict) -> None:
    text = update.message.text.strip()
    editing = ctx.user_data["editing"]

    if text.lower() in ("cancel", "/cancel"):
        ctx.user_data.pop("editing", None)
        ctx.user_data.pop("pending_edit", None)
        await update.message.reply_text("Edit cancelled.")
        return

    parsed = await parse_message(text)
    if not parsed:
        await update.message.reply_text(
            "Couldn't parse that. Try again or type `cancel` to exit.",
            parse_mode="Markdown",
        )
        return

    atype = editing["action_type"]
    if parsed["type"] != atype:
        hints = {
            "trip": "a trip amount e.g. `500 kyrenia`",
            "expense": "an expense e.g. `fuel 2000`",
            "remittance": "a remittance e.g. `remit 1050`",
        }
        await update.message.reply_text(
            f"This entry is a *{atype}* — send {hints.get(atype, 'the correct type')}.\n"
            "Type `cancel` to exit.",
            parse_mode="Markdown",
        )
        return

    currency = db_user["currency"]
    ctx.user_data["pending_edit"] = {**editing, "new_parsed": parsed}

    if atype == "trip":
        lines = [f"*{format_currency(currency, parsed['amount'])}*"]
        if parsed.get("destination"):
            lines.append(f"To: {parsed['destination']}")
        if parsed.get("passenger"):
            lines.append(f"Client: {parsed['passenger']}")
        lines.append("Paid: Yes" if parsed.get("paid", True) else "Paid: No (unpaid)")
        old = snapshot_to_hint(atype, editing["old_snapshot"])
        content = f"Old: `{old}`\nNew:\n" + "\n".join(lines)
    elif atype == "expense":
        old = snapshot_to_hint(atype, editing["old_snapshot"])
        content = (
            f"Old: `{old}`\n"
            f"New: *{parsed['expense_type'].title()}* — {format_currency(currency, parsed['amount'])}"
        )
        if parsed.get("litres"):
            content += f"  ({parsed['litres']}L)"
    else:
        old = snapshot_to_hint(atype, editing["old_snapshot"])
        content = f"Old: `{old}`\nNew: Remit *{format_currency(currency, parsed['amount'])}*"

    await update.message.reply_text(
        f"✏️ *Save edit?*\n\n{content}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✓ Save", callback_data="edit_ok"),
            InlineKeyboardButton("✗ Cancel", callback_data="edit_no"),
        ]]),
        parse_mode="Markdown",
    )


async def _handle_partial_payment(update, ctx, db_user: dict) -> None:
    text = update.message.text.strip()
    paying = ctx.user_data["paying_passenger"]
    currency = db_user["currency"]

    if text.lower() in ("cancel", "/cancel"):
        ctx.user_data.pop("paying_passenger", None)
        await update.message.reply_text("Payment cancelled.")
        return

    try:
        amount = float(text.replace(",", ""))
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "Send a valid amount, or type `cancel` to exit.",
            parse_mode="Markdown",
        )
        return

    total = paying["total"]
    trips = paying["trips"]
    passenger_id = paying["passenger_id"]
    name = paying["name"]

    if amount >= total:
        to_pay_ids = [t["id"] for t in trips]
        paid_total = total
        still_owed = 0.0
        split_info = None
    else:
        # Cover complete trips smallest-first, then split the next trip for any remainder
        remaining = amount
        to_pay_ids = []
        paid_total = 0.0
        for trip in sorted(trips, key=lambda t: t["amount"]):
            if remaining >= trip["amount"]:
                to_pay_ids.append(trip["id"])
                paid_total += trip["amount"]
                remaining -= trip["amount"]
            else:
                break

        split_info = None
        if remaining > 0:
            covered = {t_id for t_id in to_pay_ids}
            next_trip = next(t for t in sorted(trips, key=lambda t: t["amount"]) if t["id"] not in covered)
            split_info = {
                "id": next_trip["id"],
                "paid_portion": remaining,
                "owed_portion": next_trip["amount"] - remaining,
            }
            paid_total += remaining

        still_owed = total - paid_total

    async with get_db() as db:
        if to_pay_ids:
            await db.execute(
                "UPDATE trips SET paid = 1 WHERE id = ANY($1::int[]) AND user_id = $2",
                to_pay_ids, db_user["id"],
            )

        new_trip_id = None
        if split_info:
            orig = await db.fetchrow(
                "SELECT vehicle_id, destination, passenger_id, payment_method, occurred_at FROM trips WHERE id = $1",
                split_info["id"],
            )
            # Reduce original trip to the remaining owed amount
            await db.execute(
                "UPDATE trips SET amount = $1 WHERE id = $2 AND user_id = $3",
                split_info["owed_portion"], split_info["id"], db_user["id"],
            )
            # Insert a paid record for the portion received
            row = await db.fetchrow(
                """INSERT INTO trips (user_id, vehicle_id, amount, destination, passenger_id, paid, payment_method, occurred_at)
                   VALUES ($1, $2, $3, $4, $5, 1, $6, $7) RETURNING id""",
                db_user["id"], orig["vehicle_id"], split_info["paid_portion"],
                orig["destination"], orig["passenger_id"], orig["payment_method"], orig["occurred_at"],
            )
            new_trip_id = row["id"]

        await db.execute(
            """UPDATE passengers
               SET lifetime_revenue = lifetime_revenue + $1,
                   trip_count = trip_count + $2
               WHERE id = $3 AND user_id = $4""",
            paid_total, len(to_pay_ids) + (1 if split_info else 0), passenger_id, db_user["id"],
        )
        snapshot = json.dumps({
            "passenger_id": passenger_id, "name": name,
            "trip_ids": to_pay_ids, "paid_total": paid_total, "trip_count": len(to_pay_ids),
            "split_trip_id": split_info["id"] if split_info else None,
            "split_new_trip_id": new_trip_id,
            "split_owed_portion": split_info["owed_portion"] if split_info else None,
            "split_paid_portion": split_info["paid_portion"] if split_info else None,
        })
        await db.execute(
            """INSERT INTO action_log (user_id, action_type, table_name, record_id, snapshot)
               VALUES ($1, 'mark_paid', 'trips', 0, $2)""",
            db_user["id"], snapshot,
        )
        await db.execute("DELETE FROM redo_log WHERE user_id = $1", db_user["id"])

    ctx.user_data.pop("paying_passenger", None)

    if still_owed > 0:
        await update.message.reply_text(
            f"✅ *{name}* — {format_currency(currency, paid_total)} received\n"
            f"Still owed: *{format_currency(currency, still_owed)}*",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text(
            f"✅ *{name}* fully paid — {format_currency(currency, paid_total)} settled.",
            parse_mode="Markdown",
        )
