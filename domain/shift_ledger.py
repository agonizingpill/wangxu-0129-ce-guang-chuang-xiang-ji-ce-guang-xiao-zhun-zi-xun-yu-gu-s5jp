"""班账 · 跨店转店测光客人的成约明细与津贴归属。

业务背景：
客人在甲店看过校准说明、点进咨询，拿同一个咨询号去乙店预约。两家店各开
自己的班次账本，按咨询号记录触点（看说明 / 点击 / 预约）与成约。

归因口径（看说明后 24 小时内约上即算一人，无论在哪家约）：
* 成约只认咨询号，同一咨询号全班只有一笔成约；
* 接单店必须与该咨询号的预约（reservation）记录所在店对得上；
* 每位成约客人只有一份津贴。原店自接自领；转店时由接单店（付出师傅工时
  的店）领取，先提交的有效认领落账，另一店再报同一咨询号只会查到同一结果。

并发安全由 SQLite 表级 UNIQUE/PRIMARY KEY 约束在写入事务中裁决，
HTTP 重试再叠加 request_key 幂等回执，两层都不会重复发钱。
"""
from domain.contract import require_int, require_text
from runtime.errors import BusinessError

EVENT_TYPES = ("impression", "click", "reservation")
WINDOW_SECONDS = 24 * 3600
DEFAULT_AMOUNT = 1


def instant(raw):
    """Parse an ISO-8601 timestamp that carries an explicit timezone."""
    from datetime import datetime
    try:
        stamp = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None
    if stamp.utcoffset() is None:
        return None
    try:
        return int(stamp.timestamp())
    except (ValueError, OSError, OverflowError):
        return None


def _shift(conn, shift_ref, shop):
    return conn.execute(
        "SELECT * FROM shift_ledger WHERE ref=? AND shop=?",
        (shift_ref, shop),
    ).fetchone()


def _require_shift(conn, shift_ref, shop):
    row = _shift(conn, shift_ref, shop)
    if row is None:
        raise BusinessError("Shift ledger is not open for this shop", 404, code="not_found")
    return row


def open_shift(conn, body, role):
    """Open (idempotently) one shop's ledger for a shift."""
    shift_ref = require_text(body, "ref", limit=80)
    shop = require_text(body, "shop", limit=80)
    shift_date = require_text(body, "shift_date", limit=10)
    if len(shift_date) != 10 or shift_date[4] != "-" or shift_date[7] != "-":
        raise BusinessError("shift_date expects YYYY-MM-DD", 400, code="invalid_field")
    year, month, day = (int(part) for part in shift_date.split("-"))
    if not (1 <= month <= 12 and 1 <= day <= 31 and 1970 <= year <= 9999):
        raise BusinessError("shift_date expects a calendar date", 400, code="invalid_field")
    capacity = require_int(body, "capacity", 1, 10000, default=64)
    conn.execute(
        "INSERT OR IGNORE INTO shift_ledger(ref, shop, shift_date, capacity) VALUES(?,?,?,?)",
        (shift_ref, shop, shift_date, capacity),
    )
    row = _shift(conn, shift_ref, shop)
    result = dict(row)
    result["status"] = "open"
    return result


def record_event(conn, body, role):
    """Append one touchpoint event for a consult number at this shop's shift.

    Re-uploading the same event number is a harmless duplicate; reusing the same
    event number with different fields is rejected so evidence cannot be rewritten.
    """
    event = require_text(body, "event", limit=80)
    consult_no = require_text(body, "consult_no", limit=80)
    shift_ref = require_text(body, "shift_ref", limit=80)
    shop = require_text(body, "shop", limit=80)
    kind = require_text(body, "kind", limit=30)
    event_time = instant(require_text(body, "at", limit=30))
    if kind not in EVENT_TYPES or event_time is None:
        raise BusinessError("Event type and explicit timezone timestamp are required", 400, code="invalid_event")
    _require_shift(conn, shift_ref, shop)
    item = (event, consult_no, shift_ref, shop, kind, event_time)
    prior = conn.execute("SELECT * FROM consult_journey_events WHERE event=?", (event,)).fetchone()
    if prior and tuple(prior) != item:
        raise BusinessError("Event key cannot be reassigned", code="event_conflict")
    if prior:
        return {"event": event, "consult_no": consult_no, "shift_ref": shift_ref,
                "shop": shop, "kind": kind, "at": event_time, "status": "duplicate"}
    clash = conn.execute(
        "SELECT 1 FROM consult_journey_events WHERE shift_ref=? AND shop=? AND consult_no=? AND kind=?",
        (shift_ref, shop, consult_no, kind),
    ).fetchone()
    conn.execute(
        "INSERT OR IGNORE INTO consult_journey_events"
        "(event, consult_no, shift_ref, shop, kind, at) VALUES(?,?,?,?,?,?)",
        item,
    )
    status = "duplicate" if clash else "recorded"
    return {"event": event, "consult_no": consult_no, "shift_ref": shift_ref,
            "shop": shop, "kind": kind, "at": event_time, "status": status}


def _events_by_consult(conn, shift_ref, shop, consult_no):
    rows = conn.execute(
        "SELECT kind, at FROM consult_journey_events WHERE shift_ref=? AND shop=? AND consult_no=? ORDER BY at",
        (shift_ref, shop, consult_no),
    ).fetchall()
    grouped = {kind: [] for kind in EVENT_TYPES}
    for row in rows:
        grouped[row["kind"]].append(row["at"])
    return grouped


def _earliest(times):
    return min(times) if times else None


def register_booking(conn, body, role):
    """Close one consult number as a booking and freeze its attribution facts.

    The booking shop must match the shop that holds the reservation event.
    The first shop (where the explanation was read) is derived from the
    impression evidence and stored alongside for transparent reconciliation.
    """
    consult_no = require_text(body, "consult_no", limit=80)
    shift_ref = require_text(body, "shift_ref", limit=80)
    booking_shop = require_text(body, "booking_shop", limit=80)
    first_shop = require_text(body, "first_shop", limit=80)
    _require_shift(conn, shift_ref, booking_shop)
    _require_shift(conn, shift_ref, first_shop)

    existing = conn.execute(
        "SELECT * FROM shift_bookings WHERE consult_no=?", (consult_no,)
    ).fetchone()
    if existing is not None:
        # Same consult, same facts: idempotent replay. Different facts: conflict.
        if existing["booking_shop"] == booking_shop and existing["shift_ref"] == shift_ref:
            result = dict(existing)
            result["status"] = "duplicate"
            return result
        raise BusinessError(
            "Consult number is already booked at another shop", code="booking_conflict"
        )

    reservation = conn.execute(
        "SELECT at FROM consult_journey_events "
        "WHERE shift_ref=? AND shop=? AND consult_no=? AND kind='reservation' "
        "ORDER BY at LIMIT 1",
        (shift_ref, booking_shop, consult_no),
    ).fetchone()
    if reservation is None:
        raise BusinessError(
            "Booking shop has no reservation record for this consult number",
            code="stale_reference",
        )
    first_journey = _events_by_consult(conn, shift_ref, first_shop, consult_no)
    impression_at = _earliest(first_journey["impression"])
    click_at = _earliest(first_journey["click"])
    if impression_at is None or click_at is None:
        raise BusinessError(
            "First-consult shop must hold the impression and click evidence",
            code="stale_reference",
        )
    if click_at < impression_at:
        raise BusinessError("Click cannot precede the explanation view", code="domain_rejection")
    reserved_at = reservation["at"]
    if reserved_at < click_at:
        raise BusinessError("Reservation cannot precede the consult click", code="domain_rejection")
    within_window = 1 if reserved_at - impression_at <= WINDOW_SECONDS else 0

    try:
        conn.execute(
            "INSERT INTO shift_bookings"
            "(consult_no, shift_ref, first_shop, booking_shop, "
            "impression_at, click_at, reserved_at, within_window) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (consult_no, shift_ref, first_shop, booking_shop,
             impression_at, click_at, reserved_at, within_window),
        )
    except Exception as error:
        # Concurrent insert for the same consult number loses deterministically.
        raise BusinessError(
            "Consult number is already booked at another shop", code="booking_conflict"
        ) from error
    row = conn.execute("SELECT * FROM shift_bookings WHERE consult_no=?", (consult_no,)).fetchone()
    result = dict(row)
    result["status"] = "booked"
    return result


def claim_subsidy(conn, body, role):
    """Award the single subsidy for one booked consult number.

    First valid claim wins and is durable; every later claim for the same
    consult number (including a competing shop's concurrent retry) returns the
    stored payee instead of creating a second payout.
    """
    consult_no = require_text(body, "consult_no", limit=80)
    shift_ref = require_text(body, "shift_ref", limit=80)
    claimant_shop = require_text(body, "claimant_shop", limit=80)
    amount = require_int(body, "amount", 1, 1_000_000, default=DEFAULT_AMOUNT)
    _require_shift(conn, shift_ref, claimant_shop)

    booking = conn.execute(
        "SELECT * FROM shift_bookings WHERE consult_no=?", (consult_no,)
    ).fetchone()
    if booking is None:
        raise BusinessError("No booking exists for this consult number", 404, code="not_found")
    if booking["shift_ref"] != shift_ref:
        raise BusinessError("Consult number belongs to another shift", code="stale_reference")

    existing = conn.execute(
        "SELECT * FROM shift_subsidies WHERE consult_no=?", (consult_no,)
    ).fetchone()
    if existing is not None:
        result = dict(existing)
        result["status"] = "already_paid"
        result["accepted"] = int(existing["payee_shop"] == claimant_shop)
        return result

    # 规则：津贴归接单店（师傅工时所在）；原店自接时首询店即接单店。
    payee_shop = booking["booking_shop"]
    try:
        conn.execute(
            "INSERT INTO shift_subsidies"
            "(consult_no, shift_ref, payee_shop, claimant_shop, amount) "
            "VALUES(?,?,?,?,?)",
            (consult_no, shift_ref, payee_shop, claimant_shop, amount),
        )
    except Exception as error:
        # 并发认领：唯一约束裁决，回查已落账的那一份，绝不重复发钱。
        stored = conn.execute(
            "SELECT * FROM shift_subsidies WHERE consult_no=?", (consult_no,)
        ).fetchone()
        if stored is None:
            raise
        result = dict(stored)
        result["status"] = "already_paid"
        result["accepted"] = int(stored["payee_shop"] == claimant_shop)
        return result
    row = conn.execute("SELECT * FROM shift_subsidies WHERE consult_no=?", (consult_no,)).fetchone()
    result = dict(row)
    result["status"] = "paid"
    result["accepted"] = 1
    return result


def inspect_consult(conn, body, role):
    """Look up one consult number across the whole shift: evidence, booking, subsidy."""
    consult_no = require_text(body, "consult_no", limit=80)
    events = conn.execute(
        "SELECT shop, kind, at FROM consult_journey_events WHERE consult_no=? ORDER BY at, shop",
        (consult_no,),
    ).fetchall()
    if not events:
        raise BusinessError("Consult number has no touchpoint records", 404, code="not_found")
    booking = conn.execute(
        "SELECT * FROM shift_bookings WHERE consult_no=?", (consult_no,)
    ).fetchone()
    subsidy = conn.execute(
        "SELECT * FROM shift_subsidies WHERE consult_no=?", (consult_no,)
    ).fetchone()
    return {
        "consult_no": consult_no,
        "events": [dict(row) for row in events],
        "booking": dict(booking) if booking else None,
        "subsidy": dict(subsidy) if subsidy else None,
    }


def shift_details(conn, body, role):
    """List a shop's shift: summary plus every booking and subsidy in one pass."""
    shift_ref = require_text(body, "shift_ref", limit=80)
    shop = require_text(body, "shop", limit=80)
    shift = _require_shift(conn, shift_ref, shop)
    bookings = conn.execute(
        "SELECT * FROM shift_bookings WHERE shift_ref=? AND booking_shop=? ORDER BY consult_no",
        (shift_ref, shop),
    ).fetchall()
    subsidies = conn.execute(
        "SELECT * FROM shift_subsidies WHERE shift_ref=? AND payee_shop=? ORDER BY consult_no",
        (shift_ref, shop),
    ).fetchall()
    events = conn.execute(
        "SELECT kind, COUNT(*) AS total FROM consult_journey_events "
        "WHERE shift_ref=? AND shop=? GROUP BY kind",
        (shift_ref, shop),
    ).fetchall()
    event_counts = {row["kind"]: row["total"] for row in events}
    guests = conn.execute(
        "SELECT COUNT(DISTINCT consult_no) AS guests FROM consult_journey_events "
        "WHERE shift_ref=? AND shop=?",
        (shift_ref, shop),
    ).fetchone()["guests"]
    return {
        "shift_ref": shift_ref,
        "shop": shop,
        "shift_date": shift["shift_date"],
        "capacity": shift["capacity"],
        "guests": guests,
        "event_counts": event_counts,
        "bookings": [dict(row) for row in bookings],
        "subsidies": [dict(row) for row in subsidies],
        "booking_count": len(bookings),
        "subsidy_total": sum(row["amount"] for row in subsidies),
    }


def list_shifts(conn, body, role):
    """Page through open shift ledgers (all shops)."""
    cursor = require_text(body, "after", limit=161, default="", allow_empty=True)
    maximum = require_int(body, "limit", 1, 100, default=25)
    rows = conn.execute(
        "SELECT * FROM shift_ledger WHERE ref > ? OR (ref = ? AND shop > '') "
        "ORDER BY ref, shop LIMIT ?",
        (cursor, cursor, maximum),
    ).fetchall()
    entries = [dict(row) for row in rows]
    after = entries[-1]["ref"] if len(entries) == maximum else None
    return {"entries": entries, "after": after}
