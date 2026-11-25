# MVP M3 — Early warnings for immature vintages

**Intent:** "Свежие выдачи ещё не доросли до NPL30@4MOB — где тревожные
признаки уже видны?".

## Inputs
Loan booking date, monthly DPD/performance, observed MOB, early indicators
(e.g. FPD, 1-30 DPD, 0->1-30 roll rate), age-matched historical references,
minimum sample and maturity rules. Optional approved early-warning predictor.

## Rules
- Only calculate observed metrics whose observation window has elapsed.
- Compare cohort to older cohorts at the same observed MOB and with comparable
  segment policy; no data leakage from future.
- Do NOT compute/claim observed NPL30@4MOB for cohort at MOB1 or MOB2.
- If no approved forecasting model: report observed early indicators and
  `forecast_status: unavailable`, not an invented future default percentage.
- If model approved: forecast labelled `estimated` with model version, horizon,
  calibration domain and uncertainty; never overwrite observed metric.

## Acceptance
- Finds planted early deterioration in young partner cohort using MOB1 indicators.
- Displays `IMMATURE_COHORT` for NPL30@4MOB and an observed FPD/early metric.
- Comparisons align MOB and enforce minimum sample.
- Without model, future NPL forecast is explicitly unavailable.
- Early-monitor rule fires only from eligible observed indicators, not guessed NPL.
