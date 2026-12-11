# 请求字段和参照关系

- `shop` 读取 city, slots，关联 无外部记录。示例请求 `{"ref": "shop-17", "city": "云津", "slots": 8}`。
- `camera` 读取 shop_key, mount, age，关联 repair_shops。示例请求 `{"ref": "cam-7", "shop_key": "shop-17", "mount": "M42", "age": 12, "repair_shops": "shop-17"}`。
- `calibration` 读取 camera_key, meter, target，关联 cameras。示例请求 `{"ref": "cal-7", "camera_key": "cam-7", "meter": 98, "target": 100, "cameras": "cam-7"}`。
- `touchpoint` 读取 calibration_key, channel, enabled，关联 calibrations。示例请求 `{"ref": "touch-7", "calibration_key": "cal-7", "channel": "web", "enabled": true, "calibrations": "cal-7"}`。
- `forecast` 读取 touchpoint_key, observations, conversions，关联 touchpoints。示例请求 `{"ref": "forecast-7", "touchpoint_key": "touch-7", "observations": 120, "conversions": 18, "touchpoints": "touch-7"}`。

## 跨店班账（转店测光客人对账）

- `open-shift` 读取 ref, shop, shift_date, capacity（默认 64）。同一 (ref, shop) 重复开班幂等。示例请求 `{"ref": "shift-1", "shop": "shop-jia", "shift_date": "2026-12-11", "capacity": 64}`。
- `record-shift-event` 读取 event, consult_no, shift_ref, shop, kind（impression/click/reservation）, at（必须含时区）。事件号全局幂等、不可改写；同店同班同咨询号同类型只记一笔。
- `register-booking` 读取 consult_no, shift_ref, first_shop（首询店）, booking_shop（接单店）。接单店必须持有该咨询号的 reservation 记录，首询店必须持有 impression 与 click；`within_window=1` 表示预约距首次看说明不超过 24 小时。同一咨询号全班只有一笔成约，重复或跨店再报返回 `booking_conflict`。
- `claim-subsidy` 读取 consult_no, shift_ref, claimant_shop, amount（默认 1）。津贴归接单店（原店自接时即首询店）；同一咨询号只有一份津贴，首次有效认领落账，其后任何店再报都返回 `already_paid` 与同一家 payee_shop，不重复发钱。
- `inspect-consult` 读取 consult_no，跨店汇总三笔触点、成约店与津贴领款店，供两店按咨询号对账。
- `shift-details` 读取 shift_ref, shop，返回该店本班客人数、各触点笔数、成约明细与津贴合计。
- `list-shifts` 分页读取已开班次（after + limit）。
