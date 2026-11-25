# MVP M2 — Three consecutive monthly deteriorations

**Intent:** "Какие сегменты ухудшаются третий месяц подряд?".

**Definition:** 3 *successive worsening transitions* require at least FOUR
comparable monthly points m0..m3. All deltas must have worse direction according
to MetricSpec and exceed configured min meaningful change if requested.

## Deterministic algorithm
- Align time series by the requested meaning: for vintage metrics compare
  booking vintages at the same MOB; for snapshot metrics compare comparable
  calendar observations with consistent denominator/definition.
- Enforce maturity, min_n, missing-month, backfill and metric-version policies.
- Calculate deltas and trend predicate in code, not LLM text.
- Separate monotonic sign from significance (noise handling, CIs, optional
  minimum effect size); label uncertain trends as exploratory.
- Return a four-point table + three deltas + sample n per point.

## Acceptance
- Detects planted sequence 6.1% -> 6.7% -> 7.5% -> 8.3%.
- Rejects 6.1% -> 6.7% -> 6.6% -> 8.3%.
- Three measurements alone do NOT satisfy "three consecutive deteriorations".
- Missing/immature periods are not filled or silently counted.
- User can save segment, explain trend and create a consecutive-trend monitor.

## Гранулярность выдач

Расширение day/week/month/quarter не меняет этот monthly-контракт: требуются
четыре сопоставимые месячные точки. Четыре недельных или квартальных винтажа
не считаются тремя месячными ухудшениями. Несовместимую гранулярность нужно
явно согласовать/изменить в плане, не интерпретировать молча.
