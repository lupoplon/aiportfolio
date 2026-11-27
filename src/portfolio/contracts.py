"""Closed schemas for model proposals; no function executes unvalidated arguments."""

from __future__ import annotations

import re
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

Value = Union[str, float, int, None]
ISODate = Annotated[
    str,
    Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Полная ISO-дата YYYY-MM-DD; месяц YYYY-MM недопустим",
    ),
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Condition(Strict):
    field: str
    op: Literal["eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "is_null", "not_null", "outside_bands"]
    value: Union[Value, list[Value]] = None

    @model_validator(mode="after")
    def validate_outside_bands(self):
        if self.op == "outside_bands":
            bounds = self.value
            if not isinstance(bounds, list) or not 2 <= len(bounds) <= 40 or len(bounds) % 2:
                raise ValueError("Нужны пары границ интервалов")
            Group(field=self.field, kind="bands", bands=[
                Band(label=str(i), lower=bounds[i], upper=bounds[i + 1])
                for i in range(0, len(bounds), 2)
            ])
        return self


class Band(Strict):
    label: str = Field(default="", max_length=80)
    lower: Value = None
    upper: Value = None

    @model_validator(mode="before")
    @classmethod
    def automatic_label(cls, value):
        if not isinstance(value, dict):
            return value
        label = value.get("label")
        if label is not None and (not isinstance(label, str) or label.strip()):
            return value
        lower, upper = value.get("lower"), value.get("upper")
        def display(bound, missing):
            if bound is None:
                return missing
            if isinstance(bound, float) and bound.is_integer():
                return str(int(bound))
            if isinstance(bound, str) and re.fullmatch(r"\d{4}-\d{2}-01", bound):
                return bound[:7]
            return str(bound)
        separator = " - " if isinstance(lower, str) or isinstance(upper, str) else "-"
        generated = ("[" if lower is not None else "(") + display(lower, "-∞") + separator + display(upper, "+∞") + ")"
        return value | {"label": generated}


class Group(Strict):
    field: str
    kind: Literal["category", "bucket", "bands"] = "category"
    width: float | None = Field(default=None, gt=0)
    origin: float = 0
    bands: list[Band] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid(self):
        if self.kind != "bands" and self.bands:
            raise ValueError("Для пользовательских границ нужен kind=bands")
        if self.kind != "bucket" and self.width is not None:
            raise ValueError("Ширина width допустима только для kind=bucket")
        if self.kind == "bucket" and self.width is None:
            raise ValueError("Нужна ширина интервала")
        if self.kind == "bands" and not self.bands:
            raise ValueError("Нужны границы групп")
        if len({b.label for b in self.bands}) != len(self.bands):
            raise ValueError("Имена групп повторяются")
        boundary_types = {
            "text" if isinstance(value, str) else "number"
            for band in self.bands for value in (band.lower, band.upper) if value is not None
        }
        if len(boundary_types) > 1:
            raise ValueError("Границы одного разбиения должны иметь совместимые типы")
        ordered = sorted(self.bands, key=lambda b: (b.lower is not None, b.lower if b.lower is not None else 0))
        for i, band in enumerate(ordered):
            if band.lower is not None and band.upper is not None and band.lower >= band.upper:
                raise ValueError("Пустой или обратный интервал")
            if i and (
                ordered[i - 1].upper is None
                or band.lower is None
                or ordered[i - 1].upper > band.lower
            ):
                raise ValueError("Группы пересекаются")
        return self


class Statistic(Strict):
    field: str
    op: Literal[
        "count",
        "count_distinct",
        "missing_count",
        "sum",
        "mean",
        "min",
        "max",
        "median",
        "quantile",
        "stddev",
    ]
    q: float = Field(default=0.5, ge=0, le=1)


class Plan(Strict):
    snapshot_id: str | None = None
    forecast_model_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    view: Literal["calendar", "vintage", "segments"] = "vintage"
    metrics: list[str] = Field(default_factory=list, max_length=50)
    statistics: list[Statistic] = Field(default_factory=list, max_length=12)
    filters: list[Condition] = Field(default_factory=list, max_length=30)
    groups: list[Group] = Field(default_factory=list, max_length=4)
    period_from: ISODate | None = None
    period_to: ISODate | None = None
    contribution: bool = False
    top_n: int | None = Field(default=None, ge=1, le=100)
    rank_metric: str | None = None
    rank_date: ISODate | None = None
    min_sample: int = Field(default=0, ge=0)
    mature_only: bool = False
    horizon: int = Field(default=4, ge=1, le=60)

    @model_validator(mode="after")
    def default_segment_metric(self):
        if self.view == "segments" and self.rank_metric is None and len(self.metrics) == 1:
            self.rank_metric = self.metrics[0]
        return self


class ViewAction(Strict):
    type: Literal["view"]
    view: Literal["calendar", "vintage", "segments"]


class MetricsAction(Strict):
    type: Literal["metrics"]
    mode: Literal["replace", "add", "remove"]
    ids: list[str]


class FilterAction(Strict):
    type: Literal["filter"]
    mode: Literal["set", "remove"]
    field: str
    conditions: list[Condition] = Field(default_factory=list)


class GroupAction(Strict):
    type: Literal["group"]
    mode: Literal["replace", "add", "remove"]
    fields: list[str] = Field(default_factory=list)
    groups: list[Group] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_operation(self):
        if self.mode in {"replace", "add"} and (not self.groups or self.fields):
            raise ValueError("Для добавления или замены укажите groups, а fields оставьте пустым")
        if self.mode == "remove" and (not self.fields or self.groups):
            raise ValueError("Для удаления укажите fields, а groups оставьте пустым")
        return self


class WindowAction(Strict):
    type: Literal["window"]
    period_from: ISODate | None = None
    period_to: ISODate | None = None
    last_months: int | None = Field(default=None, ge=1, le=120)


class OptionsAction(Strict):
    type: Literal["options"]
    contribution: bool | None = Field(
        default=None,
        description="Показать вклад групп в общий показатель: true; убрать вклад: false",
    )
    top_n: int | None = Field(
        default=None, ge=1, le=100, description="Число крупнейших групп; остальные объединяются"
    )
    clear_top_n: bool = Field(
        default=False, description="Убрать ограничение Top N, вернув все группы"
    )
    rank_metric: str | None = Field(
        default=None,
        description="Зарегистрированная метрика ранжирования групп, без изменения набора столбцов",
    )
    rank_date: str | None = Field(
        default=None,
        description="Месяц ранжирования YYYY-MM-01; null означает последний доступный месяц по оси",
    )
    min_sample: int | None = Field(
        default=None,
        ge=0,
        description="Минимум базы групп за весь отображаемый период. Для сравнения/аномалии используй их собственный min_sample",
    )
    mature_only: bool | None = Field(
        default=None, description="true — только вызревшие когорты, false — также предварительные"
    )
    horizon: int | None = Field(default=None, ge=1, le=60)


class StatsAction(Strict):
    type: Literal["statistics"]
    statistics: list[Statistic]


Action = Annotated[
    Union[
        ViewAction,
        MetricsAction,
        FilterAction,
        GroupAction,
        WindowAction,
        OptionsAction,
        StatsAction,
    ],
    Field(discriminator="type"),
]


class AnalysisRequest(Strict):
    kind: Literal["analysis"]
    actions: list[Action] = Field(
        default_factory=list,
        max_length=20,
        description="Явные изменения плана; пустой список пересчитывает текущие слоты на актуальных данных",
    )


class KnowledgeRequest(Strict):
    kind: Literal["knowledge"]
    query: str = Field(min_length=1, max_length=2000)
    as_of: str | None = Field(
        default=None,
        description="Дата редакции только при ЯВНОМ запросе исторической методики. Для обычного вопроса о расчёте или полях — null. Дата покрытия портфеля не является датой редакции.",
    )


class SqlRequest(Strict):
    kind: Literal["sql"]
    sql: str = Field(
        min_length=1,
        max_length=10000,
        description="SQL по указанной схеме. В scope=current таблицы уже отфильтрованы планом; дополнительные даты/условия только по явному запросу. Не ограничивай выдачи датой покрытия или вымышленным периодом.",
    )
    explanation: str = Field(max_length=1000)
    scope: Literal["current", "custom"] = "current"


class MonitorRequest(Strict):
    metric_operation: Literal["replace", "add", "remove"] = Field(
        default="replace",
        description="Режим изменения метрик сохранённого мониторинга: добавить add, убрать remove, новый полный набор replace",
    )
    kind: Literal["monitor"]
    action: Literal["save", "open", "delete", "list", "recalculate", "update"]
    name: str = Field(default="", max_length=100)
    metrics: list[str] | None = None
    chart_metrics: list[str] | None = Field(default=None, max_length=50)
    comment: str = Field(
        default="",
        max_length=2000,
        description="Только явно указанная пользователем причина. Если причины не было, пустая строка, не придумывай обоснование.",
    )

    @model_validator(mode="after")
    def named_operation(self):
        if self.action in {"save", "update", "open", "delete"} and not self.name.strip():
            raise ValueError("Для операции с мониторингом нужно его точное имя")
        return self


class Rule(Strict):
    scope: Literal["latest", "period"] = Field(
        default="latest",
        description="latest — проверка последней точки; period — найти сегменты и месяцы с выполненным условием за весь выбранный период, показать таблицу и график",
    )
    metric: str = Field(description="Показатель для проверки: идентификатор метрики из каталога")
    op: Literal[
        "gt",
        "gte",
        "lt",
        "lte",
        "crosses_above",
        "crosses_below",
        "absolute_increase_gt",
        "relative_increase_gt",
        "absolute_decrease_gt",
        "relative_decrease_gt",
        "consecutive_increase",
        "consecutive_decrease",
        "ci_mean",
    ] = Field(
        description="Метод: gt/gte/lt/lte — сравнение с порогом; crosses_above/below — пересечение; absolute/relative_increase/decrease_gt — абсолютное/относительное изменение; consecutive_increase/decrease — последовательный рост/снижение; ci_mean — выше верхней границы 95% t-интервала среднего по 12 предыдущим месяцам"
    )
    threshold: float | None = Field(
        default=None,
        description="Порог в единицах метрики, доля 5% = 0.05; для ci_mean и consecutive не нужен (null)",
    )
    steps: int = Field(
        default_factory=lambda values: 1 if values.get("op", "").endswith(("_increase_gt", "_decrease_gt")) else 3,
        ge=1,
        le=12,
        description="Число переходов: для разового изменения 1 по умолчанию, для consecutive 3",
    )
    min_sample: int = Field(
        default=20,
        ge=0,
        description="Минимальное число кредитов в точке проверки; без указания пользователя 20",
    )
    months: Literal[12] = Field(
        default=12, description="История для ci_mean: 12 предыдущих месяцев, текущий исключён"
    )


class AnomalyRequest(Strict):
    actions: list[Action] = Field(
        default_factory=list,
        max_length=20,
        description="Только явно запрошенные изменения анализа перед проверкой; пусто для повторной проверки прежнего плана",
    )
    kind: Literal["anomaly"]
    action: Literal["run", "save_rule", "check_monitors", "list_rules"] = Field(
        description="run — проверить текущий анализ; save_rule — сохранить явно запрошенное правило; check_monitors — проверить мониторинги; list_rules — список правил"
    )
    rule: Rule | None = None
    name: str = Field(default="", max_length=100)

    @model_validator(mode="after")
    def validate_target(self):
        if self.action == "check_monitors" and self.rule is not None:
            raise ValueError(
                "Для переданного правила и текущего анализа используйте action=run; check_monitors использует сохранённые правила"
            )
        return self


class ComparisonRequest(Strict):
    conditions: list[Condition] = Field(
        default_factory=list,
        max_length=10,
        description="AND-условия на вычисленные изменения метрик, не на исходные кредиты: например обе дельты > 0",
    )
    actions: list[Action] = Field(
        default_factory=list,
        max_length=20,
        description="Явные изменения метрик или групп перед сравнением; пусто сохраняет текущий анализ",
    )
    kind: Literal["comparison"]
    months_back: int = Field(default=3, ge=1, le=36)
    metrics: list[str] = Field(default_factory=list)
    rank_metric: str | None = None
    relative: bool = Field(
        default=False,
        description="true — относительное изменение конец/начало−1; false — разность, для долей в процентных пунктах",
    )
    min_sample: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_metric_bands(self):
        for condition in self.conditions:
            if condition.op != "outside_bands":
                continue
            bounds = condition.value
            if not isinstance(bounds, list) or any(
                value is not None and not isinstance(value, (int, float)) for value in bounds
            ):
                raise ValueError("Условие сравнения требует числовые границы")
        return self


class ReplyRequest(Strict):
    kind: Literal["reply"]
    message: str = Field(min_length=1, max_length=2000)


REQUEST_TYPES = {
    "analysis": AnalysisRequest,
    "knowledge": KnowledgeRequest,
    "sql": SqlRequest,
    "monitor": MonitorRequest,
    "anomaly": AnomalyRequest,
    "comparison": ComparisonRequest,
    "reply": ReplyRequest,
}


def validate_request(value: dict) -> Strict:
    cls = REQUEST_TYPES.get(value.get("kind"))
    if cls is None:
        raise ValueError("Неизвестная операция")
    return cls.model_validate(value)


from .mvp_contracts import MVP_REQUESTS  # noqa: E402 -- extends the base types defined above

REQUEST_TYPES.update(MVP_REQUESTS)
