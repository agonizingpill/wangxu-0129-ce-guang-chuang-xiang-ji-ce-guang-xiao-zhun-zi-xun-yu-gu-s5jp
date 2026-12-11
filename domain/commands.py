"""CLI and HTTP command table for 测光窗 · 相机测光校准咨询预估."""
from domain import repair_shops, cameras, calibrations, touchpoints, forecasts, shift_ledger

ALL = ("viewer", "operator", "admin")
TEAM = ("operator", "admin")
ADMIN = ("admin",)

OPERATIONS = {
    'shop': (repair_shops.apply, TEAM),
    'inspect-shop': (repair_shops.inspect, ALL),
    'history-shop': (repair_shops.history, TEAM),
    'withdraw-shop': (repair_shops.withdraw, ADMIN),
    'list-shop': (repair_shops.available, ALL),
    'camera': (cameras.apply, TEAM),
    'inspect-camera': (cameras.inspect, ALL),
    'history-camera': (cameras.history, TEAM),
    'withdraw-camera': (cameras.withdraw, ADMIN),
    'list-camera': (cameras.available, ALL),
    'calibration': (calibrations.apply, TEAM),
    'inspect-calibration': (calibrations.inspect, ALL),
    'history-calibration': (calibrations.history, TEAM),
    'withdraw-calibration': (calibrations.withdraw, ADMIN),
    'list-calibration': (calibrations.available, ALL),
    'touchpoint': (touchpoints.apply, TEAM),
    'inspect-touchpoint': (touchpoints.inspect, ALL),
    'history-touchpoint': (touchpoints.history, TEAM),
    'withdraw-touchpoint': (touchpoints.withdraw, ADMIN),
    'list-touchpoint': (touchpoints.available, ALL),
    'forecast': (forecasts.apply, TEAM),
    'inspect-forecast': (forecasts.inspect, ALL),
    'history-forecast': (forecasts.history, TEAM),
    'withdraw-forecast': (forecasts.withdraw, ADMIN),
    'list-forecast': (forecasts.available, ALL),
}

# Reads and policy-sensitive outcomes observe the newest upstream versions.
NO_REPLAY = frozenset({
    'inspect-shop',
    'history-shop',
    'withdraw-shop',
    'list-shop',
    'camera',
    'inspect-camera',
    'history-camera',
    'withdraw-camera',
    'list-camera',
    'calibration',
    'inspect-calibration',
    'history-calibration',
    'withdraw-calibration',
    'list-calibration',
    'touchpoint',
    'inspect-touchpoint',
    'history-touchpoint',
    'withdraw-touchpoint',
    'list-touchpoint',
    'forecast',
    'inspect-forecast',
    'history-forecast',
    'withdraw-forecast',
    'list-forecast',
})


from domain import meter_funnel
OPERATIONS['estimate-meter-consults'] = (meter_funnel.estimate, ('viewer', 'operator', 'admin'))
NO_REPLAY = NO_REPLAY | {'estimate-meter-consults'}


OPERATIONS['record-consult-event'] = (meter_funnel.intake, TEAM)


# 跨店班账：班次登记、触点取证、成约明细、津贴认领与对账查询。
# 写命令（open/event/booking/claim）保留 request_key 回放层：HTTP 回执丢失后
# 用同一幂等键重试直接返回存底结果；领域表的 UNIQUE/PRIMARY KEY 约束再兜一层，
# 两店并发报同一咨询号也只落一份成约、一份津贴。
SHIFT_READS = frozenset({
    'inspect-consult',
    'shift-details',
    'list-shifts',
})
SHIFT_OPERATIONS = {
    'open-shift': (shift_ledger.open_shift, TEAM),
    'record-shift-event': (shift_ledger.record_event, TEAM),
    'register-booking': (shift_ledger.register_booking, TEAM),
    'claim-subsidy': (shift_ledger.claim_subsidy, TEAM),
    'inspect-consult': (shift_ledger.inspect_consult, ALL),
    'shift-details': (shift_ledger.shift_details, ALL),
    'list-shifts': (shift_ledger.list_shifts, ALL),
}
OPERATIONS.update(SHIFT_OPERATIONS)
NO_REPLAY = NO_REPLAY | SHIFT_READS
