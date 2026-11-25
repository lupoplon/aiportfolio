# Контракты и инварианты

Ниже концептуальный целевой контракт, не буквальная схема текущего API.
Реальные DTO — src/portfolio/contracts.py, mvp_contracts.py и
analysis_tools.py, columns.py, definitions.py; расширения не переименовывают существующие публичные поля.
Статус функций — в [этапах](design/IMPLEMENTATION_STAGES.md).

- `MetricSpec(id, version, formula_ref, unit, grain, inputs, eligibility, maturity, horizon, aggregation, status, owner, valid_from, valid_to)`.
- `FeatureSpec(id, dtype, aliases, allowed_ops, null_policy, buckets)`.
- `SegmentSpec(id, version, expression)`; typed expression nodes `Eq/Lt/Gte/Between/In/And/Or/Not/Bucket`.
- `AnalysisPlan(snapshot_id, metric_refs, filters, group_by, compare_to, maturity_policy, output)`; canonical hash.
- `AnalysisResult(analysis_id, plan_hash, snapshot_id, rows, denominators, warnings, metric_versions, status, provenance)`; immutable artifact.
- `ScenarioPlan(base_plan, evaluation_mode, candidate_policies, objective_metric_ref, objective_direction, horizon, constraints, cost_response_ref?, model_refs?, assumptions, search_scope)`.
- `ScenarioResult(baseline, candidates, objective_values, metric_values, deltas, constraints_met, missing_inputs, uncertainty, evaluation_mode, availability, ranking_scope)`.
- `PortfolioSnapshot(id, portfolio_id, as_of, data_version, created_at)`.
- `MonitorSpec(id, metric_ref, segment_ref, rule, min_n, status, alert_policy)`.
- `MonitorEvaluation(monitor_id, snapshot_id, value, n, status, reason)`.
- `Alert(monitor_id, snapshot_id, type, value, threshold, created_at)`.
- `SemanticMemoryPort(search/write/invalidate)`: optional; business entities always persist elsewhere.
- UI DTOs `AnalysisView`, `ProvenanceView`, `MonitorView`, `AlertView` must reference canonical artifacts.

**Invariants:**
1. Same plan+snapshot+metric versions => same results/tolerances, regardless of UI/chat/monitor.
2. No execution of unvalidated proposal or unregistered metric.
3. Historical artifacts immutable; rerun on new snapshot yields a new artifact.
4. Metric/segment versions pinned in existing monitors.
5. Duplicate `(monitor_id,snapshot_id)` processing yields one evaluation and no duplicate alert.
6. Maturity, sample size, timeframe, availability, denominator and null rules are code-controlled.
7. No silent replacement of observed/accounting metrics with modelled proxies.
8. No claim of causal policy improvement without appropriate identification/validation.
9. No semantic-memory extraction on normal analysis turns.

## MVP operator contracts (extend, do not rename existing public API)

```text
DiscoveryPlan(base_plan, candidate_features[], max_depth=2, min_n,
              benchmark, min_effect_size, multiple_test_policy, ranking)
DiscoveryResult(snapshot_id, rows[segment_ref, metric_value, benchmark,
                delta, sample_n, comparison_n, exposure, severity,
                uncertainty, adjusted_p_or_fdr, maturity_status],
                search_space, warnings, status)
TrendPlan(base_plan, metric_ref, periods=4, comparison_mob,
          min_n, min_delta, alignment_rule, test_policy)
TrendResult(rows[segment_ref, dates[4], values[4], deltas[3],
                 n_by_period[4], is_consecutive_deterioration,
                 is_significant, warnings])
EarlyWarningPlan(base_plan, current_mob, leading_metrics[],
                 historical_reference, forecast_model_ref?)
EarlyWarningResult(rows[cohort, observed_early_metrics, same_mob_reference,
                        flags, n, forecast_if_validated, status])
PartnerDiagnosisPlan(base_plan, partner_ids[], risk_metrics[],
                    volume_metrics[], optional_economic_metrics[],
                    mix_adjustment_method?)
PartnerDiagnosisResult(rows[partner_id, applications, approvals, loans,
                            risk_metrics, volume_delta, mix_contribution,
                            within_segment_change, economic_status,
                            missing_inputs, warnings])
```

## Additional invariants

10. Existing chat API/UI/memory behavior remains backward-compatible.
11. Discovery reports its candidate/search universe, sample thresholds and
    multiple-testing policy; findings are descriptive, not causal.
12. Three consecutive deteriorations = four comparable points and three
    deterioration transitions; no auto-filling missing observations.
13. Young vintages are compared at equal observed MOB; immature mature metrics
    never become observed values via guesswork.
14. Partner profitability labels require approved data; absent data returns
    `UNAVAILABLE` with exact missing input names.
15. New operators cannot bypass the existing Metric Registry, segment validation
    or snapshot lineage.

## Common analytical tools

The implemented AnalysisToolCall in portfolio/analysis_tools.py takes Plan, a
discriminated read-only operation, optional snapshot_id and ToolBudget.
GET /api/analysis-tools publishes its actual JSON Schema;
POST /api/analysis-tools/run returns kind, plan and data (immutable artifact
with analysis_id). It requires no session and invokes no model. Budgets bound
returned rows and candidate search; conflicting snapshot pins are rejected.
Segment saving, monitor activation and arbitrary SQL are outside this interface.

The self-contained [system design](design/SYSTEM_DESIGN.md) specifies the target
analytics/signal separation and future strategy reuse. Snapshot-specific schema,
missingness and cardinality requirements are in the
[data resilience contract](design/DATA_RESILIENCE.md); independent-operation availability under schema changes remains an implementation stage.

## Target preparation and column contracts

These are target DTOs; they do not claim current Pydantic/runtime support.
- SourceVersion(id, kind, content_hash, schema_ref, row_count).
- ColumnConfig(id, version, source_field, role, dtype, unit, present_status,
  allowed_ops, analytical_enabled, discovery_enabled, availability_time).
- DataBuild(id, source_refs, schema_ref, mapping_ref, column_config_ref,
  cleaning_policy_ref, dpd_method_ref, output_refs, quality_report_ref).
- DataIssue(build_id, source_ref, row_ref, business_key, field, reason,
  action, affected_entities, policy_version).
- DPDComponents(loan_id, observation_date, dpd_monthly?, dpd_overdue?,
  dpd_final?, source, availability_reason, method_ref).

Метод DPD, правила дублей, неизвестных таргетов и состава публикации
определены в [подготовке](design/DATA_PREPARATION.md) и
[устойчивости](design/DATA_RESILIENCE.md). Все версии входят в DataBuild;
отсутствующее поле не восстанавливается значением из предыдущего снимка.

## Target vintage granularity

AnalysisPlan gains vintage_granularity: day | week | month | quarter (default
month), persisted in canonical plans/results/saved definitions. This changes
booking-cohort grouping, not monthly MOB or observed snapshot frequency.
Group ratios aggregate underlying components. Week starts Monday with ISO-year
labels; quarter starts in January/April/July/October. Date filtering precedes
grouping. See [vintage specification](specs/VINTAGE_GRANULARITY.md).
The four-point monthly deterioration contract remains monthly.

## Целевой ручной цикл и конфигуратор

ScenarioPlan явно различает historical_replay наблюдаемых выдач и forecast
будущих исходов. Цель — любая зарегистрированная метрика с направлением,
единицами, горизонтом и версией методики. Денежные входы нужны только зависимым
экономическим расчётам; отчётность не требует цели оптимизации.
Результат показывает исходный и изменённый портфель, выбранную метрику, объём,
риск и каждое ограничение. Для экономического сравнения показывает полные деньги.
Реакция затрат закреплена отдельно от распределения затрат: 
постоянные издержки не исчезают при отборе кредитов. Нет пригодных входов —
денежный результат/экономическое ранжирование UNAVAILABLE; сравнение по
доступной неденежной цели сохраняется.
Неизвестные исходы отказников не достраиваются как наблюдаемые факты.
Лучший допустимый кандидат относится только к записанному набору поиска,
не получает без доказательства статус глобального оптимума.

DefinitionDraft/DefinitionVersion относятся к полям, метрикам, разбиениям,
сегментам, аналитикам и SignalPolicy. Предпросмотр/валидация предшествуют явной
публикации; изменение создаёт версию, не переписывает старые результаты.
Конструктор метрик ограничен разрешёнными компонентами; новый метод требует
зарегистрированного кода и независимых тестов. Реализованный цикл черновика,
предпросмотра и явного применения описан в [Определениях](DEFINITIONS.md);
он использует проверенные шаблоны и существующие typed операторы. Общие
цветные SignalPolicy остаются целевым расширением.

AnalyticDefinition фиксирует входные определения, базу и параметры;
AnalyticResult — факты и применимость/качество. SignalPolicy задаёт критичность;
SignalEvaluation ссылается на точный результат и версию правила. Неопределённость
не зелёный сигнал. Уведомление — отдельный переход состояния.

Дубли monthly выбираются целой строкой по максимальному исходному monthly DPD
до max с overdue. Равный максимум с конфликтом требует явного приоритета, иначе
исключение. Точная политика и маски состава — в
[DATA_RESILIENCE](design/DATA_RESILIENCE.md).

## Целевой контроль малых POS-партнёров

PartnerControlPolicy(id, version, partner_field_ref, metric_ref, window,
min_eligible_n, min_bad_count, threshold, boundary_rule, maturity_policy).
Оценка хранит policy_ref, partner_id, snapshot, issued_n/eligible_n/bad_n,
значение/единицы, суммы, качество/неопределённость и причину сигнала.
Минимум независим от общего DiscoveryPlan: допустим явный min_eligible_n=10.
Это бизнес-правило, не отмена проверок качества/зрелости и не утверждение
статистической значимости. Определение не активирует отключение партнёра.

Единый applications.csv имеет ключ application_id и максимум один nullable
кредит. Заявочные и кредитные показатели совместимы в одном плане на общей
оси: каждый сохраняет собственные дату события, выборку и знаменатель. Top N
пересчитывает компоненты и доли объединённой группы. Формат — [загрузка](UPLOAD_FORMAT.md).
