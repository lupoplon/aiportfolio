# SPEC — Monitoring and data refresh

**Pipeline:** commit new `PortfolioSnapshot` -> publish `PortfolioSnapshotPublished` -> evaluate active pinned monitor specs with `AnalysisEngine` -> rule state transition -> alert persistence -> UI alert center. No LLM in evaluation.

**MonitorSpec:** metric ID/version, segment ID/version or inline typed DSL, threshold/delta/trend rule, minimum n, maturity policy, notification policy.

**States:** `OK`, `BREACHED`, `INSUFFICIENT_DATA`; alert on `OK -> BREACHED`, optional recovery `BREACHED -> OK`; no duplicate initial alert on consecutive breached snapshots.

**Invariants:** one evaluation per monitor/snapshot; idempotent redelivery; stale snapshot does not become latest; pinned versions; no alert for immature outcomes or samples below the pinned policy minimum; audit trail/lineage to exact result.

**Mandatory E2E:** snapshot D metric 7.2% -> create monitor `>8%` -> no alert -> publish D+1 metric 9.1% -> exactly one breach alert -> redeliver D+1 -> exactly one evaluation+alert -> D+2 recovered -> recovery event if enabled. Must test visible UI alert state too.

## Расширение для полного аналитического цикла

Целевые проверки из [сценариев 04–10](../ANALYST_SCENARIOS_10.md) используют
раздельные версии аналитики и политики сигнала, включая скачок, отклонение
от ожидания и доступные денежные цели. UNKNOWN/неприменимость/недоступность
не являются OK и не снимают прошлое нарушение. Смена модели/состава/качества
не считается восстановлением без проверки сопоставимости. Денежный монитор
без методики/входов недоступен; LLM не участвует в оценке.

Сравнение «было/стало» относится к двум разным сопоставимым наблюдениям;
повтор одной даты/снимка не выдаётся за изменение. Результат реализации
стратегии наблюдается, но обычное до/после не доказывает причинный эффект.
Общий конструктор и новые закреплённые виды проверок ещё требуют реализации.

Для контроля малых POS-партнёров минимум закрепляется собственной политикой,
а не глобальным минимумом сканера. Версия правила с порогами n/числа плохих/
метрики фиксируется монитором. Допустим сигнал при 10 пригодных кредитах,
если это разрешено правилом; он сохраняет пометку малой выборки и не означает
автоматическое отключение. Повторные снимки не дублируют уведомление.
