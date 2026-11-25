# Financial and business metric catalog — definitions to approve

**Important:** only candidate definitions are present here. The current materials do not prove any real loan-level financial inputs exist. Do not mark a metric `production_ready` until the source columns and reconciliation/tests are verified. `config/data_inventory.yaml` starts with `unknown` for all financial fields.

Credit-risk inputs and quality: [preparation](design/DATA_PREPARATION.md),
[vintage grouping](specs/VINTAGE_GRANULARITY.md). DPD alone does not establish
PD/LGD or financial outcomes.

## Common rules
- Always include currency, portfolio perimeter, snapshot/as-of, observation horizon, numerator/denominator, version, cohort maturity and `observed`/`estimated`/`unavailable`.
- Segment totals: monetary **amounts** sum from atomic loans/cashflows; **ratios** recompute from summed numerator/denominator or approved time-weighted exposures, never average the displayed ratios.
- Versions and horizons matter: origination economics vs stock economics vs financial-statement P&L are not interchangeable.
- For `ECL` / `EL` / write-offs, do not subtract the same credit loss twice.
- All modelled figures require calibrated PD/LGD/recovery assumptions and an approved model version.

## 1. NPV — expected lifetime NPV per origination / portfolio

**Candidate convention (economic cashflow NPV):**

`NPV = -principal_disbursed_at_t0 - origination_cost_at_t0 + Σ_t [E(principal_repaid_t + interest_paid_t + fees_received_t + recoveries_t - servicing_cost_t)] / (1+r_t)^(t/12)`.

Inputs: issuance date/amount, contract and/or projected monthly payments, collections/recovery, fee schedule, origination and servicing costs, forecast prepayments/defaults/recoveries and an approved discount curve/term structure.

**Critical:** if funding cost is already embedded in the selected discount rate, do **not** also deduct the same funding expense as a cash flow. If separately modelling funding cash flows, define and approve a different consistent discount convention before implementation.

Meaning: is lending to a cohort creating economic value today? Optimization: compare feasible approval/price/term/channel policies by **incremental expected NPV** under risk/volume constraints, using forecast model; not an unaudited agent guess.

**Readiness:** `blocked` until cashflow forecasts + discount convention + costs are available. A purely historical realized-cashflow PV is NOT lifetime forecast NPV.

## 2. Expected Loss (EL) — forecast credit loss, not automatically IFRS 9 ECL

**Simple one-horizon approximation:** `EL_H = PD_H × LGD_H × EAD_H` for an explicitly defined horizon H, assuming compatible exposure/default timing assumptions.

For lifetime: use a **period-by-period probability of first default** `q_t`, EAD at default, LGD, scenario weights and discounting: `EL_lifetime ≈ Σ_s w_s Σ_t q_(s,t) × EAD_(s,t) × LGD_(s,t) × DF_t`.

Inputs: calibrated loan- or segment-level PD by horizon, EAD projection, LGD/recoveries, default event definition, term/prepay/cure, currency, discount factors; macro scenarios if full ECL required. Never infer LGD from DPD alone.

Meaning: expected money lost to credit risk. Optimization: risk cut-offs, price/limit/term and channel mix **subject to approval and portfolio constraints**.

**Readiness:** historical write-off/recovery records can yield *realized* losses; forward EL is `blocked` without validated PD/LGD/EAD. Full IFRS 9 ECL additionally requires staging, probability-weighted macro scenarios and effective-interest-rate discounting. Label these separately.

## 3. Risk Cost / Cost of Risk (CoR)

**Chosen accounting-style v1 definition:** `CoR_annualized = annualization_factor × provision_expense_for_period / average_gross_loan_book_for_period`.

Example quarterly factor = 4 **only if** a simple annualized convention is explicitly accepted. The numerator may be negative due to release of provisions; do not floor at zero.

Inputs: period provision expense / impairment charge, average gross carrying amount (time-weighted or approved opening/closing convention), write-offs/recoveries bridge for reconciliation, as-of dates, portfolio perimeter.

Alternative `net_charge_off_rate = (gross_write_offs - recoveries) / average_gross_loan_book` is a **different metric** and must have a different ID. `EL/issuance` is also a different origination-risk KPI.

Meaning: how much credit-impairment expense consumes each unit of portfolio. Optimization: identify segments causing the rise and simulate policy scenarios; distinguish denominator growth vs provisions.

**Readiness:** `blocked` without provisions + balances; if only write-offs and recoveries exist, implement `net_charge_off_rate`, not call it Risk Cost.

## 4. Profit — two explicitly separate products

**`profit_contribution_forecast_pre_tax`**:
`expected interest income + expected fee income - expected funding expense - expected origination/servicing/collection costs - expected credit loss`.

**`profit_reported_pre_tax`**:
`recognized net interest/fee income - operating expenses - period impairment/provision expense + other specified business items`, according to an approved GL allocation policy.

Inputs: interest/fee flows, cost-of-funds curve or funds transfer pricing (FTP), costs, and either forecast EL or recognized impairment expenses; tax rate only for an explicitly after-tax version.

Meaning: real/expected net economic contribution by segment, not just volume or delinquency. Optimization: price/channel/product/limits/cut-offs balancing growth and risk.

**Readiness:** modelled contribution `blocked` until funding and operating costs + forecast EL; reported profit `blocked` until accounting/GL attribution. If incomplete, offer `gross_revenue` or `net_interest_margin` only under their own explicit IDs.

## 5. RAROC — risk-adjusted return on allocated capital

**Candidate policy:** `RAROC_annualized = annualized(risk_adjusted_pre_tax_profit) / average_allocated_economic_capital`.

For this catalog `risk_adjusted_pre_tax_profit` is forecast revenue - FTP/funding - operating costs - **forecast EL** (and taxes only if numerator explicitly after-tax). Never subtract credit losses twice. Capital allocation must be on a comparable time horizon and approved allocation/model version.

Inputs: all profit/EL inputs **plus** economic capital at risk allocated to segment/loan and average capital over period, hurdle rate.

Meaning: whether risk-adjusted return justifies scarce economic capital. Optimization: rank feasible portfolio allocations/policies by expected RAROC **while respecting absolute profit, volume, loss and capital constraints**.

**Readiness:** `blocked` until approved economic capital allocation. A fixed percentage of EAD is a proxy, NOT bank RAROC.

## 6. RORWA — return on risk-weighted assets

**Candidate policy:** `RORWA_annualized = annualized(pre_tax_profit) / average_RWA`; after-tax version must have a distinct metric ID.

Inputs: consistent profit data **plus** allocated loan/segment RWA from approved regulatory approach and period average RWA, with product and jurisdiction scope. RWA must not be guessed from DPD/score.

Meaning: earnings per unit of regulatory risk-weighted asset. Optimization: choose economically attractive portfolio mix under RWA/capital budget while preserving credit quality.

**Readiness:** `blocked` without RWA. A generic score-weighted balance is NOT RWA.

## Relationship and avoiding double counts

- `EL` is a forward risk estimate; realized losses/provisions are different observed or accounting measures.
- `Profit` must use either the appropriate forecast EL OR accounting impairment in a given convention, not both.
- `NPV` uses expected net cashflows and discounting: if defaults reduce those cashflows, do not also subtract EL again.
- `RAROC` uses economic capital (not RWA); `RORWA` uses RWA (not economic capital). Neither can be inferred from a normal vintage table.
- Scenario ranking must include explicit feasibility constraints. Maximizing a ratio alone can reward tiny segments and destroy absolute value.

## Suggested sequencing

1. Core observed: volumes, approvals, delinquencies, contribution/mix, `net_charge_off_rate` if ledger exists.
2. Early economics: `EL_12m_model`, `profit_contribution_forecast_pre_tax`, `NPV_lifetime_model` after validated PD/LGD/EAD and cost/cashflow sources.
3. Accounting/advanced: `CoR_provisions_annualized`, `profit_reported_pre_tax` once GL and balances reconcile.
4. Capital optimization: `RAROC`, `RORWA` after economic capital and RWA allocation are approved.

## Agent actions

`explain` (required data/semantics), `decompose` (drivers), `compare`, `attribute mix` (descriptive, not causal), `run_what_if` (approved predictive models), `optimize_constrained` (deterministic solver), `create_monitor` (event-driven rules).

For missing dependencies answer: `UNAVAILABLE`, list missing inputs, offer a valid alternative under its own name. Never silently fill missing inputs.


## Product boundary and economic decisions

Reporting, investigation and strategy comparison may target any registered
metric. Delinquency reports and risk/volume comparisons are complete valid
workflows without financial inputs. Check dependencies of the chosen metric;
financial readiness gates economic claims only, not the entire analytical cycle.

An economic comparison requires an explicitly chosen monetary objective and
horizon, total baseline/candidate value, approved methodology and feasible
risk/volume/capital constraints. Mean profit per loan or a lower NPL ratio is
insufficient. Historical replay of observed loans and forecasts of future policy
outcomes are separate modes; neither fabricates outcomes for rejected applicants.

Cost allocation and cost response to a policy change are different assumptions.
Excluding loans must not automatically remove fixed costs; preserve unavoidable
costs and explicitly model only validated variable/capacity effects. Pin this
methodology and the accounting/forecast convention with the scenario.

Missing Profit/NPV inputs return UNAVAILABLE and missing dependencies. Risk/volume
diagnosis continues, but no economic ranking, improvement or optimality is claimed.
RAROC/RORWA and accounting measures are additional objectives only when their
specific dependencies are approved; no need to block basic tools on all of them.
