# 业务操作路径

相机测光校准咨询触点 → 按成熟预约窗校准的维修入口安排

| 接续来源 | 操作 | 可核验结果 |
|---|---|---|
| 上游登记 | `shop` | `{"rank": 1, "score": 89}` |
| repair_shops | `camera` | `{"rank": 1, "score": 88}` |
| cameras | `calibration` | `{"rank": 1, "score": 98}` |
| calibrations | `touchpoint` | `{"rank": 1, "score": 94}` |
| touchpoints | `forecast` | `{"rank": 1, "score": 15}` |

先执行 `python3 -m app demo`。示例会在临时数据库内重放当前结果、传入脏输入、撤回源记录、重新读取下游结果。`fixtures/desk.json` 可作为真实输入格式示例。


## 录入事件

`record-consult-event` 接收 `event`、`trace`、`kind`、`at` 和 `touchpoint`。可在点击前收到预约上传，但只有预约事件时间晚于归因窗内的点击才能计入。`at` 必须含时区。

## 跨店转店客人的班账对账

客人在甲店看校准说明、点进咨询，拿同一咨询号去乙店预约时：

1. 两店各执行一次 `open-shift` 开自己的班次账本（一班默认 64 人）。
2. 触点按店分别 `record-shift-event`：甲店记 impression/click，乙店记 reservation，三笔记录共用同一 `consult_no`。事件号重传返回 `duplicate`，改字段返回 `event_conflict`。
3. `register-booking` 冻结归因事实：接单店必须与 reservation 所在店一致；看说明后 24 小时内约上标 `within_window=1`，无论在哪家约，同一咨询号只产生一笔成约。
4. `claim-subsidy` 定下领款店：原店自接自领；转店时津贴归付出师傅工时的接单店。首次认领落账后，回执丢失用同一 `Idempotency-Key` 重试只返回存底；另一店再报同一咨询号得到 `already_paid` 和同一家 `payee_shop`。底层 `shift_subsidies.consult_no` 主键保证物理上只有一份津贴。
5. 两店随时可用 `inspect-consult` 按咨询号查清谁接单、津贴给谁；店员用 `shift-details` 按班次+店铺拉本班成约明细。

并发两店同时提交时，SQLite 的 `BEGIN IMMEDIATE` 写锁加表级唯一约束裁决先提交者，败方事务回滚后回查已落账记录，全程不会重复发钱。
