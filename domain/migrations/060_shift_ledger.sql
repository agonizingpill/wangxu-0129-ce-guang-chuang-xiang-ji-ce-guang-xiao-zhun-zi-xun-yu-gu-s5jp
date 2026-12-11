-- 班账：两家修理店按班次登记转店测光客人的触点、成约与津贴归属。
-- 同一咨询号（consult_no）在全班只有一份成约、一份津贴，约束由数据库主键/唯一索引兜底。
CREATE TABLE shift_ledger (
    ref TEXT NOT NULL CHECK(length(ref) BETWEEN 1 AND 80),
    shop TEXT NOT NULL CHECK(length(shop) BETWEEN 1 AND 80),
    shift_date TEXT NOT NULL CHECK(length(shift_date) = 10),
    capacity INTEGER NOT NULL CHECK(capacity BETWEEN 1 AND 10000),
    opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ref, shop)
);
CREATE INDEX shift_ledger_by_date ON shift_ledger(shift_date, ref);

-- 每个客人三笔触点：看说明(impression)、点击(click)、预约(reservation)。
-- 事件号全局幂等；同一咨询号在同一店同一班次下同类型只记一笔。
CREATE TABLE consult_journey_events (
    event TEXT PRIMARY KEY CHECK(length(event) BETWEEN 1 AND 80),
    consult_no TEXT NOT NULL CHECK(length(consult_no) BETWEEN 1 AND 80),
    shift_ref TEXT NOT NULL,
    shop TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('impression', 'click', 'reservation')),
    at INTEGER NOT NULL,
    UNIQUE (shift_ref, shop, consult_no, kind),
    FOREIGN KEY (shift_ref, shop) REFERENCES shift_ledger(ref, shop)
);
-- 班账明细按班次+店铺顺序扫描，覆盖咨询号与时间列。
CREATE INDEX consult_journey_scan ON consult_journey_events(shift_ref, shop, consult_no, at);

-- 成约：咨询号全局唯一。无论在哪家店约，一个咨询号只有一笔成约。
-- 接单店必须与预约记录（reservation 事件）所在店一致，由领域层校验。
CREATE TABLE shift_bookings (
    consult_no TEXT PRIMARY KEY CHECK(length(consult_no) BETWEEN 1 AND 80),
    shift_ref TEXT NOT NULL,
    first_shop TEXT NOT NULL,
    booking_shop TEXT NOT NULL,
    impression_at INTEGER NOT NULL,
    click_at INTEGER NOT NULL,
    reserved_at INTEGER NOT NULL,
    within_window INTEGER NOT NULL CHECK(within_window IN (0, 1)),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (shift_ref, booking_shop) REFERENCES shift_ledger(ref, shop)
);
CREATE INDEX shift_bookings_by_shift_shop ON shift_bookings(shift_ref, booking_shop);
CREATE INDEX shift_bookings_by_first_shop ON shift_bookings(shift_ref, first_shop);

-- 津贴：咨询号全局唯一，保证一笔成约最多一份津贴、同一家领款店。
-- 两店并发认领时由 UNIQUE 主键裁决，先提交者赢（first-commit-wins）。
CREATE TABLE shift_subsidies (
    consult_no TEXT PRIMARY KEY CHECK(length(consult_no) BETWEEN 1 AND 80),
    shift_ref TEXT NOT NULL,
    payee_shop TEXT NOT NULL,
    claimant_shop TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK(amount > 0),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (consult_no) REFERENCES shift_bookings(consult_no),
    FOREIGN KEY (shift_ref, payee_shop) REFERENCES shift_ledger(ref, shop)
);
CREATE INDEX shift_subsidies_by_shift_payee ON shift_subsidies(shift_ref, payee_shop);
