"""跨店班账：转店成约归因与一份津贴的并发安全。"""
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from domain import shift_ledger
from runtime.errors import BusinessError
from runtime.storage import transaction, connect
from domain.seed import seed

SHOP_A = "shop-jia"
SHOP_B = "shop-yi"
SHIFT = "shift-2026-12-11"
BASE = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)


def iso(stamp):
    return stamp.isoformat()


def open_two_shifts(conn):
    for shop in (SHOP_A, SHOP_B):
        shift_ledger.open_shift(
            conn,
            {"ref": SHIFT, "shop": shop, "shift_date": "2026-12-11", "capacity": 64},
            "operator",
        )


def feed_journey(conn, consult, first_shop, booking_shop, *, reserve_offset=3600, click_offset=600):
    """在首询店记看说明+点击，在接单店记预约（接单店=首询店时三笔同店）。"""
    shift_ledger.record_event(conn, {
        "event": f"{consult}-seen", "consult_no": consult, "shift_ref": SHIFT,
        "shop": first_shop, "kind": "impression", "at": iso(BASE),
    }, "operator")
    shift_ledger.record_event(conn, {
        "event": f"{consult}-click", "consult_no": consult, "shift_ref": SHIFT,
        "shop": first_shop, "kind": "click", "at": iso(BASE + timedelta(seconds=click_offset)),
    }, "operator")
    shift_ledger.record_event(conn, {
        "event": f"{consult}-book", "consult_no": consult, "shift_ref": SHIFT,
        "shop": booking_shop, "kind": "reservation",
        "at": iso(BASE + timedelta(seconds=reserve_offset)),
    }, "operator")


class ShiftLedgerCase(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / "shift.sqlite3"
        self.conn = self.enterContext(transaction(self.path))
        seed(self.conn)
        open_two_shifts(self.conn)


class CrossShopBookingTests(ShiftLedgerCase):
    def test_transfer_guest_books_at_second_shop_with_one_consult_number(self):
        feed_journey(self.conn, "c-001", SHOP_A, SHOP_B)
        booking = shift_ledger.register_booking(self.conn, {
            "consult_no": "c-001", "shift_ref": SHIFT,
            "first_shop": SHOP_A, "booking_shop": SHOP_B,
        }, "operator")
        self.assertEqual(booking["status"], "booked")
        self.assertEqual(booking["first_shop"], SHOP_A)
        self.assertEqual(booking["booking_shop"], SHOP_B)
        self.assertEqual(booking["within_window"], 1)

        # 两店各查自己的预估：按咨询号都能查到同一笔成约与同一家接单店。
        for shop in (SHOP_A, SHOP_B):
            view = shift_ledger.inspect_consult(self.conn, {"consult_no": "c-001"}, "viewer")
            self.assertEqual(view["booking"]["booking_shop"], SHOP_B)
            self.assertIsNone(view["subsidy"])
            self.assertTrue(any(event["shop"] == shop for event in view["events"]))

    def test_booking_shop_must_match_reservation_record(self):
        feed_journey(self.conn, "c-002", SHOP_A, SHOP_B)
        # 预约证据在乙店，甲店不能宣称自己接单。
        with self.assertRaises(BusinessError) as failure:
            shift_ledger.register_booking(self.conn, {
                "consult_no": "c-002", "shift_ref": SHIFT,
                "first_shop": SHOP_A, "booking_shop": SHOP_A,
            }, "operator")
        self.assertEqual(failure.exception.code, "stale_reference")

    def test_booking_requires_full_funnel_evidence(self):
        # 只有乙店预约、缺甲店看说明/点击：不能登记成约。
        shift_ledger.record_event(self.conn, {
            "event": "c-003-book", "consult_no": "c-003", "shift_ref": SHIFT,
            "shop": SHOP_B, "kind": "reservation", "at": iso(BASE),
        }, "operator")
        with self.assertRaises(BusinessError) as failure:
            shift_ledger.register_booking(self.conn, {
                "consult_no": "c-003", "shift_ref": SHIFT,
                "first_shop": SHOP_A, "booking_shop": SHOP_B,
            }, "operator")
        self.assertEqual(failure.exception.code, "stale_reference")

    def test_same_consult_cannot_be_booked_twice_at_different_shops(self):
        feed_journey(self.conn, "c-004", SHOP_A, SHOP_B)
        shift_ledger.register_booking(self.conn, {
            "consult_no": "c-004", "shift_ref": SHIFT,
            "first_shop": SHOP_A, "booking_shop": SHOP_B,
        }, "operator")
        # 另一店拿同一咨询号再报：约束拒绝，原班账仍只有一笔成约。
        with self.assertRaises(BusinessError) as failure:
            shift_ledger.register_booking(self.conn, {
                "consult_no": "c-004", "shift_ref": SHIFT,
                "first_shop": SHOP_B, "booking_shop": SHOP_A,
            }, "operator")
        self.assertEqual(failure.exception.code, "booking_conflict")
        rows = self.conn.execute(
            "SELECT * FROM shift_bookings WHERE consult_no=?", ("c-004",)
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["booking_shop"], SHOP_B)

    def test_event_ordering_and_24h_window(self):
        # 看说明后 25 小时才约上：仍是一笔成约，但标记为窗外。
        feed_journey(self.conn, "c-005", SHOP_A, SHOP_A, reserve_offset=25 * 3600)
        booking = shift_ledger.register_booking(self.conn, {
            "consult_no": "c-005", "shift_ref": SHIFT,
            "first_shop": SHOP_A, "booking_shop": SHOP_A,
        }, "operator")
        self.assertEqual(booking["within_window"], 0)

        # 点击早于看说明：拒绝。
        shift_ledger.record_event(self.conn, {
            "event": "c-006-seen", "consult_no": "c-006", "shift_ref": SHIFT,
            "shop": SHOP_A, "kind": "impression", "at": iso(BASE),
        }, "operator")
        shift_ledger.record_event(self.conn, {
            "event": "c-006-click", "consult_no": "c-006", "shift_ref": SHIFT,
            "shop": SHOP_A, "kind": "click", "at": iso(BASE - timedelta(seconds=10)),
        }, "operator")
        shift_ledger.record_event(self.conn, {
            "event": "c-006-book", "consult_no": "c-006", "shift_ref": SHIFT,
            "shop": SHOP_A, "kind": "reservation", "at": iso(BASE + timedelta(seconds=100)),
        }, "operator")
        with self.assertRaises(BusinessError) as failure:
            shift_ledger.register_booking(self.conn, {
                "consult_no": "c-006", "shift_ref": SHIFT,
                "first_shop": SHOP_A, "booking_shop": SHOP_A,
            }, "operator")
        self.assertEqual(failure.exception.code, "domain_rejection")

    def test_event_upload_is_idempotent_and_immutable(self):
        payload = {
            "event": "c-007-seen", "consult_no": "c-007", "shift_ref": SHIFT,
            "shop": SHOP_A, "kind": "impression", "at": iso(BASE),
        }
        self.assertEqual(shift_ledger.record_event(self.conn, payload, "operator")["status"], "recorded")
        self.assertEqual(shift_ledger.record_event(self.conn, payload, "operator")["status"], "duplicate")
        with self.assertRaises(BusinessError) as failure:
            shift_ledger.record_event(self.conn, {**payload, "kind": "click"}, "operator")
        self.assertEqual(failure.exception.code, "event_conflict")


class SubsidyTests(ShiftLedgerCase):
    def _booked(self, consult, first_shop, booking_shop):
        feed_journey(self.conn, consult, first_shop, booking_shop)
        shift_ledger.register_booking(self.conn, {
            "consult_no": consult, "shift_ref": SHIFT,
            "first_shop": first_shop, "booking_shop": booking_shop,
        }, "operator")

    def test_original_shop_keeps_subsidy_when_it_books_itself(self):
        self._booked("c-101", SHOP_A, SHOP_A)
        paid = shift_ledger.claim_subsidy(self.conn, {
            "consult_no": "c-101", "shift_ref": SHIFT, "claimant_shop": SHOP_A,
        }, "operator")
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["payee_shop"], SHOP_A)

    def test_transfer_booking_pays_booking_shop_once(self):
        self._booked("c-102", SHOP_A, SHOP_B)
        # 接单店乙店认领并落账（师傅工时所在店领津贴）。
        first = shift_ledger.claim_subsidy(self.conn, {
            "consult_no": "c-102", "shift_ref": SHIFT, "claimant_shop": SHOP_B,
        }, "operator")
        self.assertEqual(first["status"], "paid")
        self.assertEqual(first["payee_shop"], SHOP_B)
        self.assertEqual(first["accepted"], 1)
        # 回执丢了重试：乙店再报同一咨询号，只查到存底那一份，不重复发钱。
        retry = shift_ledger.claim_subsidy(self.conn, {
            "consult_no": "c-102", "shift_ref": SHIFT, "claimant_shop": SHOP_B,
        }, "operator")
        self.assertEqual(retry["status"], "already_paid")
        self.assertEqual(retry["payee_shop"], SHOP_B)
        # 甲店随后拿同一咨询号来报：同样只查到乙店那一份，自己拿不到钱。
        rival = shift_ledger.claim_subsidy(self.conn, {
            "consult_no": "c-102", "shift_ref": SHIFT, "claimant_shop": SHOP_A,
        }, "operator")
        self.assertEqual(rival["status"], "already_paid")
        self.assertEqual(rival["payee_shop"], SHOP_B)
        self.assertEqual(rival["accepted"], 0)
        # 回原班账：只有一份津贴、同一家领款店。
        view = shift_ledger.inspect_consult(self.conn, {"consult_no": "c-102"}, "viewer")
        self.assertEqual(view["subsidy"]["payee_shop"], SHOP_B)
        count = self.conn.execute(
            "SELECT COUNT(*) AS n FROM shift_subsidies WHERE consult_no=?", ("c-102",)
        ).fetchone()["n"]
        self.assertEqual(count, 1)

    def test_claim_without_booking_is_rejected(self):
        with self.assertRaises(BusinessError) as failure:
            shift_ledger.claim_subsidy(self.conn, {
                "consult_no": "ghost", "shift_ref": SHIFT, "claimant_shop": SHOP_A,
            }, "operator")
        self.assertEqual(failure.exception.code, "not_found")

    def test_concurrent_claims_from_both_shops_pay_exactly_once(self):
        # 独立库：准备阶段提交关闭后，两线程各自开连接并发认领。
        path = self._prepared_booking("c-103", SHOP_A, SHOP_B)

        def claim(shop):
            with transaction(path) as conn:
                return shift_ledger.claim_subsidy(conn, {
                    "consult_no": "c-103", "shift_ref": SHIFT, "claimant_shop": shop,
                }, "operator")

        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(claim, (SHOP_A, SHOP_B)))
        statuses = sorted(item["status"] for item in outcomes)
        self.assertEqual(statuses, ["already_paid", "paid"])
        self.assertTrue(all(item["payee_shop"] == SHOP_B for item in outcomes))
        with transaction(path, write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM shift_subsidies WHERE consult_no=?", ("c-103",)
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payee_shop"], SHOP_B)

    def test_concurrent_booking_attempts_leave_one_booking(self):
        # 独立库：只铺触点，两线程并发登记同一咨询号的成约。
        path = self._prepared_events("c-104", SHOP_A, SHOP_B)

        def register():
            with transaction(path) as conn:
                try:
                    return shift_ledger.register_booking(conn, {
                        "consult_no": "c-104", "shift_ref": SHIFT,
                        "first_shop": SHOP_A, "booking_shop": SHOP_B,
                    }, "operator")
                except BusinessError as error:
                    return error.payload()

        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: register(), range(2)))
        self.assertEqual(len([o for o in outcomes if o.get("status") == "booked"]), 1)
        with transaction(path, write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM shift_bookings WHERE consult_no=?", ("c-104",)
            ).fetchall()
        self.assertEqual(len(rows), 1)

    def _fresh_database(self):
        path = Path(self.directory) / f"concurrency-{id(self)}.sqlite3"
        with transaction(path) as conn:
            seed(conn)
            open_two_shifts(conn)
        return path

    def _prepared_events(self, consult, first_shop, booking_shop):
        path = self._fresh_database()
        with transaction(path) as conn:
            feed_journey(conn, consult, first_shop, booking_shop)
        return path

    def _prepared_booking(self, consult, first_shop, booking_shop):
        path = self._fresh_database()
        with transaction(path) as conn:
            feed_journey(conn, consult, first_shop, booking_shop)
            shift_ledger.register_booking(conn, {
                "consult_no": consult, "shift_ref": SHIFT,
                "first_shop": first_shop, "booking_shop": booking_shop,
            }, "operator")
        return path


class ShiftDetailsAndPerformanceTests(ShiftLedgerCase):
    def _full_shift(self, guests=64):
        for index in range(guests):
            consult = f"c-{index:03d}"
            # 一半转店客人，一半原店成约。
            booking_shop = SHOP_B if index % 2 else SHOP_A
            feed_journey(self.conn, consult, SHOP_A, booking_shop)
            shift_ledger.register_booking(self.conn, {
                "consult_no": consult, "shift_ref": SHIFT,
                "first_shop": SHOP_A, "booking_shop": booking_shop,
            }, "operator")
            shift_ledger.claim_subsidy(self.conn, {
                "consult_no": consult, "shift_ref": SHIFT, "claimant_shop": booking_shop,
            }, "operator")

    def test_shift_details_lists_bookings_and_subsidies_per_shop(self):
        self._full_shift(64)
        # 看说明/点击都在首询店甲店：甲店有全部 64 位客人的触点；
        # 预约按接单店平分，两店各 32 笔成约与 32 份津贴。
        details_a = shift_ledger.shift_details(
            self.conn, {"shift_ref": SHIFT, "shop": SHOP_A}, "viewer"
        )
        self.assertEqual(details_a["capacity"], 64)
        self.assertEqual(details_a["guests"], 64)
        self.assertEqual(details_a["event_counts"]["impression"], 64)
        self.assertEqual(details_a["event_counts"]["click"], 64)
        self.assertEqual(details_a["event_counts"]["reservation"], 32)
        self.assertEqual(details_a["booking_count"], 32)
        self.assertEqual(details_a["subsidy_total"], 32)
        details_b = shift_ledger.shift_details(
            self.conn, {"shift_ref": SHIFT, "shop": SHOP_B}, "viewer"
        )
        self.assertEqual(details_b["guests"], 32)
        self.assertEqual(details_b["event_counts"]["reservation"], 32)
        self.assertEqual(details_b["booking_count"], 32)
        self.assertEqual(details_b["subsidy_total"], 32)
        for details, shop in ((details_a, SHOP_A), (details_b, SHOP_B)):
            self.assertTrue(all(b["booking_shop"] == shop for b in details["bookings"]))
            self.assertTrue(all(s["payee_shop"] == shop for s in details["subsidies"]))

    def test_full_shift_scan_meets_3ms_budget_in_95_of_100_runs(self):
        self._full_shift(64)
        # 预热：让查询计划与页缓存进入稳态。
        for _ in range(5):
            shift_ledger.shift_details(self.conn, {"shift_ref": SHIFT, "shop": SHOP_B}, "viewer")
        durations = []
        for _ in range(100):
            start = time.perf_counter()
            details = shift_ledger.shift_details(
                self.conn, {"shift_ref": SHIFT, "shop": SHOP_B}, "viewer"
            )
            durations.append((time.perf_counter() - start) * 1000)
        self.assertEqual(details["booking_count"], 32)
        ordered = sorted(durations)
        p95 = ordered[94]
        worst = ordered[-1]
        self.assertLess(
            p95, 3.0, f"p95={p95:.3f}ms worst={worst:.3f}ms 超过 3 毫秒班账预算"
        )

    def test_list_shifts_pages_both_shops(self):
        page = shift_ledger.list_shifts(self.conn, {"limit": 1}, "viewer")
        self.assertEqual(len(page["entries"]), 1)
        rest = shift_ledger.list_shifts(
            self.conn, {"after": page["after"], "limit": 10}, "viewer"
        )
        refs = {(row["ref"], row["shop"]) for row in rest["entries"]}
        self.assertIn((SHIFT, SHOP_B), refs)

    def test_open_shift_is_idempotent(self):
        again = shift_ledger.open_shift(self.conn, {
            "ref": SHIFT, "shop": SHOP_A, "shift_date": "2026-12-11", "capacity": 64,
        }, "operator")
        self.assertEqual(again["status"], "open")
        rows = self.conn.execute(
            "SELECT COUNT(*) AS n FROM shift_ledger WHERE ref=? AND shop=?", (SHIFT, SHOP_A)
        ).fetchone()["n"]
        self.assertEqual(rows, 1)


class DispatchIdempotencyTests(unittest.TestCase):
    """端到端：CLI 分发层的 request_key 回执 + 领域唯一约束双重防重。"""

    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / "dispatch.sqlite3"

    def test_retry_with_same_request_key_returns_stored_receipt(self):
        from runtime import dispatch
        with transaction(self.path) as conn:
            seed(conn)
        open_body = {"ref": SHIFT, "shop": SHOP_A, "shift_date": "2026-12-11", "capacity": 64}
        first = dispatch.invoke("open-shift", open_body, "operator", self.path, "key-open-1")
        second = dispatch.invoke("open-shift", open_body, "operator", self.path, "key-open-1")
        self.assertEqual(first, second)
        with transaction(self.path, write=False) as conn:
            replies = conn.execute("SELECT COUNT(*) AS n FROM service_replies").fetchone()["n"]
            shifts = conn.execute("SELECT COUNT(*) AS n FROM shift_ledger").fetchone()["n"]
        self.assertEqual(replies, 1)
        self.assertEqual(shifts, 1)

    def test_same_key_different_body_is_rejected(self):
        from runtime import dispatch
        dispatch.invoke(
            "open-shift",
            {"ref": SHIFT, "shop": SHOP_A, "shift_date": "2026-12-11", "capacity": 64},
            "operator", self.path, "key-open-2",
        )
        with self.assertRaises(BusinessError) as failure:
            dispatch.invoke(
                "open-shift",
                {"ref": SHIFT, "shop": SHOP_B, "shift_date": "2026-12-11", "capacity": 64},
                "operator", self.path, "key-open-2",
            )
        self.assertEqual(failure.exception.code, "business_rule")


if __name__ == "__main__":
    unittest.main()
