# MVP M1 — Find abnormally bad segments

**Intent example:** "Найди аномально плохие сочетания channel, score, product и
new/repeat; исключи маленькие сегменты и покажи вклад в потери".

## Inputs
Snapshot, registered metric + maturity, benchmark, allowed feature list,
allowed operator/bucket specs, max conjunction depth, min observations/exposure,
effect-size threshold, optional loss/exposure field.

## Deterministic algorithm
1. Construct bounded candidate segments from approved Feature Registry
   (start depth <= 2; do not include IDs/proxy-leaky features).
2. Calculate metric and sample/denominator on SAME snapshot with maturity guards.
3. Compare each candidate to an agreed comparator (same product/MOB/cohort),
   using a declared method and confidence intervals when supported.
4. If claiming statistical significance, control multiple testing (e.g. BH/FDR);
   otherwise label findings exploratory. No arbitrary threshold PSI/NPL claims.
5. Rank by economic exposure/excess bad count/loss if available; otherwise by
   excess metric x sample with explicit descriptive status.
6. Store canonical DiscoveryPlan + search universe + result artifact.

## Acceptance
- Finds planted partner + low-score bad group in fixture.
- Reports the exact predicate, n, denominator, benchmark, effect and maturity.
- Suppresses tiny groups in the general statistical search and immature outcomes;
  a separate configured POS-partner control may flag a small eligible partner.
- Changes in candidate search universe/multiple-test correction are recorded.
- Never claims causal effect merely from an association.
- Result can be drilled down, saved as a segment and monitored.

## Целевое дополнение: малые POS-партнёры

Общий поиск сочетаний использует свои min_n, рейтинг по вкладу и политику
множественных проверок. Параллельно — отдельный контроль зарегистрированных
POS-партнёров, включая малых: entity=partner_id (не произвольный ID кредита),
метрика/версия, окно, min_eligible_n, min_bad_count, порог и граничные равенства.
Партнёрское поле должно быть проверено; sales_point не подменяет partner_id.

Контроль может допускать n=10 по явной политике банка и не наследует min_n=200
общего сканера. Малые партнёры не получают искусственно большой вклад в
портфель: результат содержит отдельную причину «нарушение правила партнёра»,
пометку малой выборки, оценку неопределённости и точные counts/суммы.
Бизнес-порог не объявляется значимостью; при статистическом сравнении множества
партнёров сохраняется соответствующая поправка. Зрелость/качество обязательны.

Новая приёмка на первичных строках: партнёр с 10 пригодными кредитами и
несколькими просроченными виден при нарушении заданного тестового правила,
даже когда исключён общим сканером. Проверить точные границы n/числа плохих/
порога, недостаточную зрелость и ранний контроль, отсутствие ложной значимости
и автоматического отключения. Конкретные банковские лимиты ещё не заданы.
Это требование следующей реализации, не изменение текущего runtime/goldens.
