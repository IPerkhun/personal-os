"""Trusted universal UI templates, adapted from docs/generative-ui/reference.

No model calls, persistence or actions. The same validated data feeds HTML and text.
"""

import calendar
import math
import zlib
from datetime import date
from html import escape
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    ValidationError,
    model_validator,
)

CSS = """<style>
body{margin:0;
padding:0;
color:var(--tg-theme-text-color,#19232f);
font:15px system-ui,sans-serif}
.w{padding:12px 14px 16px;
overflow-wrap:anywhere}
.h{font-weight:650;
font-size:16px;
margin:0 0 12px}
.muted{color:var(--tg-theme-hint-color,#687789);
font-size:12px}
.big{font-size:30px;
font-weight:650;
line-height:1.25;
 font-variant-numeric:tabular-nums}
.med{font-size:20px;
font-weight:650}
.row{display:flex;
align-items:center;
justify-content:space-between;
gap:8px;
margin:6px 0}
.grid{display:grid;
grid-template-columns:repeat(2,minmax(0,1fr));
gap:12px}
.cell{background:var(--tg-theme-secondary-bg-color,#f1f4f7);
padding:9px;
border-radius:8px}
.track{background:var(--tg-theme-secondary-bg-color,#e5e9ee);
height:8px;
border-radius:8px;
overflow:hidden;
margin:9px 0}
.fill{height:100%;
background:var(--tg-theme-button-color,#299bd8);
border-radius:8px}
.sep{border-top:1px solid var(--tg-theme-section-separator-color,#dce3e9);
padding-top:8px;
margin-top:10px}
.accent{color:var(--tg-theme-link-color,#237db5)}
.cal{display:grid;
grid-template-columns:repeat(7,minmax(0,1fr));
gap:3px;
text-align:center}
.day{padding:5px 0;
border-radius:6px;
font-size:13px}
.marked{background:var(--tg-theme-button-color,#299bd8);
color:var(--tg-theme-button-text-color,#fff)}
.done{text-decoration:line-through;
color:var(--tg-theme-hint-color,#687789)}
.pill{border-radius:5px;
padding:3px 6px;
background:var(--tg-theme-secondary-bg-color,#f1f4f7);
font-size:11px}
.axis{fill:currentColor;
font-size:11px}
.rule{stroke:currentColor;
stroke-opacity:.16}
.trend{fill:none;
stroke:var(--tg-theme-button-color,#299bd8);
stroke-width:2.4;
stroke-linejoin:round;
stroke-linecap:round}
.dot{fill:var(--tg-theme-button-color,#299bd8)}
svg{width:100%;
height:auto;
display:block}
table{border-collapse:collapse;
width:100%;
font-size:13px}
th,td{padding:6px 4px;
text-align:left;
border-bottom:1px solid var(--tg-theme-section-separator-color,#e1e6ec)}
th{font-weight:650}
p{margin:6px 0}
.segments{display:flex;
height:10px;
overflow:hidden;
border-radius:5px;
margin:10px 0}
.key{display:inline-block;
width:9px;
height:9px;
border-radius:2px;
margin-right:6px}
</style>"""
PALETTE = ("#5689c5", "#49a486", "#d4a34b", "#9681c5", "#cf7967", "#7799a0")


def s(x):
    if not isinstance(x, str) or len(x) > 500:
        raise ValueError("expected bounded string")
    return escape(x, quote=True)


def n(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise ValueError("expected finite number")
    return x


def fmt(x):
    return format(n(x), ",.12g").replace(",", "\u202f").replace(".", ",")


def arr(x, lo=1, hi=12):
    if not isinstance(x, list) or not lo <= len(x) <= hi:
        raise ValueError("invalid list length")
    return x


def heading(d):
    return f'<div class="h">{s(d["title"])}</div>'


def muted(x):
    return f'<div class="muted">{s(x)}</div>'


def row(a, b):
    return f'<div class="row"><span>{a}</span><span>{b}</span></div>'


def bar(p):
    return (
        '<div class="track"><div class="fill" '
        f'style="width:{max(0, min(100, p)):.2f}%"></div></div>'
    )


def unit(d):
    return s(d.get("unit", ""))


def metric(d):
    return (
        heading(d)
        + f'<div class="big">{fmt(d["value"])} <span class="muted">{unit(d)}</span></div>'
        + (muted(d["detail"]) if d.get("detail") else "")
    )


def progress(d):
    total, current = n(d["total"]), n(d["current"])
    if total <= 0 or current < 0:
        raise ValueError("invalid progress")
    pct = current / total * 100
    if not math.isfinite(pct):
        raise ValueError("invalid percentage")
    rest = max(0, total - current)
    return (
        heading(d)
        + row(
            f'<span class="big">{fmt(current)} / {fmt(total)}</span>',
            f'<span class="muted">{pct:.0f}%</span>',
        )
        + bar(pct)
        + f'<div class="muted">Осталось {fmt(rest)} {unit(d)}</div>'
        + (muted("Цель превышена") if current > total else "")
    )


def metrics_grid(d):
    return (
        heading(d)
        + '<div class="grid">'
        + "".join(
            f'<div class="cell">{muted(i["label"])}<div class="med">{fmt(i["value"])} '
            f'<span class="muted">{unit(i)}</span></div></div>'
            for i in arr(d["items"], 1, 6)
        )
        + "</div>"
    )


def checklist(d):
    items = arr(d["items"], 1, 12)
    if any(type(i["done"]) is not bool for i in items):
        raise ValueError("done must be boolean")
    done = sum(i["done"] for i in items)
    return (
        heading(d)
        + muted(f"Выполнено {done} из {len(items)}")
        + bar(done / len(items) * 100)
        + "".join(
            f'<div class="row"><span class="{"done" if i["done"] else ""}">'
            f"{'✓' if i['done'] else '○'} {s(i['label'])}</span></div>"
            for i in items
        )
    )


def timeline(d):
    statuses = {
        "done": "Завершено",
        "active": "В процессе",
        "planned": "Запланировано",
        "event": "Событие",
    }
    icons = {"done": "✓", "active": "◉", "planned": "○", "event": "•"}
    return heading(d) + "".join(
        f'<div class="sep"><b>{icons[i["status"]]} {s(i["label"])}</b>'
        + muted(i.get("date", "") + (" · " if i.get("date") else "") + statuses[i["status"]])
        + "</div>"
        for i in arr(d["items"], 1, 10)
    )


def calendar_widget(d):
    y, m = map(int, d["month"].split("-"))
    date(y, m, 1)
    if d["month"] != f"{y:04d}-{m:02d}":
        raise ValueError("month format")
    first, last = calendar.monthrange(y, m)
    marks = arr(d["days"], 0, 31)
    if any(type(i) is not int or not 1 <= i <= last for i in marks):
        raise ValueError("invalid day")
    days = (
        "".join(
            f'<span class="muted">{x}</span>' for x in ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
        )
        + "<span></span>" * first
    )
    days += "".join(
        f'<span class="day {"marked" if i in marks else ""}">{i}</span>' for i in range(1, last + 1)
    )
    return heading(d) + f'<div class="cal">{days}</div>' + muted(d.get("legend", "Отмеченные дни"))


def reminder(d):
    # Display only; creation/changes belong to actual scheduler tool.
    return (
        heading(d)
        + f'<div class="big">{s(d["time"])}</div><p>{s(d["schedule"])}</p>'
        + muted(d.get("detail", ""))
    )


def breakdown(d):
    items = arr(d["items"], 1, 6)
    vals = [n(i["value"]) for i in items]
    if any(v < 0 for v in vals):
        raise ValueError("negative breakdown")
    total = sum(vals)
    if total <= 0:
        raise ValueError("empty breakdown")
    seg = "".join(
        f'<div style="width:{v / total * 100:.3f}%;background:{PALETTE[j]}"></div>'
        for j, v in enumerate(vals)
    )
    rows = "".join(
        row(
            f'<span class="key" style="background:{PALETTE[j]}"></span>{s(i["label"])}',
            f"{fmt(v)} {unit(d)} · {v / total * 100:.0f}%",
        )
        for j, (i, v) in enumerate(zip(items, vals, strict=True))
    )
    return (
        heading(d)
        + f'<div class="big">{fmt(total)} <span class="muted">{unit(d)}</span></div>'
        + f'<div class="segments">{seg}</div>'
        + rows
    )


def comparison(d):
    cols = arr(d["columns"], 2, 3)
    rows = arr(d["rows"], 1, 8)
    if any(len(r["values"]) != len(cols) for r in rows):
        raise ValueError("column mismatch")
    return (
        heading(d)
        + "<table><thead><tr><th></th>"
        + "".join(f"<th>{s(x)}</th>" for x in cols)
        + "</tr></thead><tbody>"
        + "".join(
            f"<tr><th>{s(r['label'])}</th>"
            + "".join(f"<td>{s(v)}</td>" for v in r["values"])
            + "</tr>"
            for r in rows
        )
        + "</tbody></table>"
    )


def bar_chart(d):
    items = arr(d["items"], 1, 10)
    vals = [n(i["value"]) for i in items]
    if min(vals) < 0:
        raise ValueError("negative bar values unsupported; text fallback")
    peak = max(vals) or 1
    return heading(d) + "".join(
        row(s(i["label"]), f"<b>{fmt(v)} {unit(d)}</b>") + bar(v / peak * 100)
        for i, v in zip(items, vals, strict=True)
    )


def line_chart(d):
    points = arr(d["points"], 2, 24)
    vals = [n(i["value"]) for i in points]
    labels = [s(i["label"][:24]) for i in points]
    # Equal spacing = ordered samples, not elapsed time. Preserve dates in labels.
    low, high = min(vals), max(vals)
    pad = (high - low) * 0.12 or max(abs(high) * 0.05, 1)
    low -= pad
    high += pad

    def x(j):
        return 48 + j * 248 / (len(vals) - 1)

    def y(v):
        return 14 + 104 * (high - v) / (high - low)

    coords = " ".join(f"{x(j):.1f},{y(v):.1f}" for j, v in enumerate(vals))
    lines = "".join(
        f'<line class="rule" x1="48" x2="296" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
        f'<text class="axis" x="2" y="{y(v) + 4:.1f}">{fmt(v)}</text>'
        for v in [high, (high + low) / 2, low]
    )
    dots = "".join(
        f'<circle class="dot" cx="{x(j):.1f}" cy="{y(v):.1f}" r="2.8"/>' for j, v in enumerate(vals)
    )
    ticks = (
        f'<text class="axis" x="48" y="139">{labels[0]}</text>'
        f'<text class="axis" x="296" y="139" text-anchor="end">{labels[-1]}</text>'
    )
    return (
        heading(d)
        + f'<div class="muted">{unit(d)} · последовательность наблюдений</div>'
        + f'<svg viewBox="0 0 308 146">{lines}'
        + f'<polyline class="trend" points="{coords}"/>{dots}{ticks}</svg>'
        + muted("Последнее значение: " + fmt(vals[-1]))
    )


def knowledge(d):
    return (
        heading(d)
        + f"<p>{s(d['summary'])}</p>"
        + (" ".join(f'<span class="pill">{s(t)}</span>' for t in arr(d.get("tags", []), 0, 6)))
        + ('<div class="sep">' + muted(d["detail"]) + "</div>" if d.get("detail") else "")
    )


REGISTRY = {
    "metric": metric,
    "progress": progress,
    "metrics_grid": metrics_grid,
    "line_chart": line_chart,
    "checklist": checklist,
    "timeline": timeline,
    "calendar": calendar_widget,
    "reminder": reminder,
    "breakdown": breakdown,
    "comparison": comparison,
    "bar_chart": bar_chart,
    "knowledge": knowledge,
}


def render(component):
    component = validate_component(component)
    return REGISTRY[component["type"]](component)


def widget(components):
    components = [validate_component(c) for c in arr(components, 1, 3)]
    fragments = [REGISTRY[c["type"]](c) for c in components]
    html = CSS + '<div class="w">' + '<div class="sep"></div>'.join(fragments) + "</div>"
    raw = html.encode("utf-8")
    if len(raw) > 32768 or len(zlib.compress(raw, 9)) > 4096 or "\x00" in html:
        raise ValueError("Telegram widget size/profile limit")
    return html


# Deliberately small schema catalog. Unknown fields cannot carry styles, code or actions.


def safe_string(value):
    if "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError("invalid Unicode text")
    return value


Text = Annotated[str, Field(max_length=500), AfterValidator(safe_string)]
Label = Annotated[Text, Field(min_length=1, max_length=120)]
Unit = Annotated[Text, Field(max_length=40)]
Number = Annotated[StrictInt | StrictFloat, Field(ge=-1e15, le=1e15)]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Component(Schema):
    title: Label
    source_ids: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(
        default_factory=list, max_length=6
    )


class ValueItem(Schema):
    label: Label
    value: Number


class MetricItem(ValueItem):
    unit: Unit = ""


class Metric(Component):
    type: Literal["metric"]
    value: Number
    unit: Unit = ""
    detail: Text = ""


class Progress(Component):
    type: Literal["progress"]
    current: Number | None = None
    total: Number = Field(gt=0)
    remaining: Number | None = None
    unit: Unit = ""

    @model_validator(mode="after")
    def quantities(self):
        if self.remaining is not None:
            if not 0 <= self.remaining <= self.total:
                raise ValueError("inconsistent remaining")
            calculated = self.total - self.remaining
            if self.current is not None and not math.isclose(self.current, calculated):
                raise ValueError("inconsistent progress")
            self.current = calculated
        if self.current is None or self.current < 0:
            raise ValueError("current or remaining required")
        if not math.isfinite(self.current / self.total * 100):
            raise ValueError("percentage overflow")
        return self


class MetricsGrid(Component):
    type: Literal["metrics_grid"]
    items: list[MetricItem] = Field(min_length=1, max_length=6)


class LineChart(Component):
    type: Literal["line_chart"]
    points: list[ValueItem] = Field(min_length=2, max_length=24)
    unit: Unit = ""


class CheckItem(Schema):
    label: Label
    done: bool


class Checklist(Component):
    type: Literal["checklist"]
    items: list[CheckItem] = Field(min_length=1, max_length=12)


class EventItem(Schema):
    label: Label
    status: Literal["done", "active", "planned", "event"]
    date: Annotated[Text, Field(max_length=80)] = ""


class Timeline(Component):
    type: Literal["timeline"]
    items: list[EventItem] = Field(min_length=1, max_length=10)


class Calendar(Component):
    type: Literal["calendar"]
    month: Annotated[str, Field(pattern=r"^\d{4}-\d{2}$")]
    days: list[StrictInt] = Field(max_length=31)
    legend: Text = ""

    @model_validator(mode="after")
    def valid_days(self):
        year, month = map(int, self.month.split("-"))
        date(year, month, 1)
        last = calendar.monthrange(year, month)[1]
        if len(set(self.days)) != len(self.days) or any(not 1 <= d <= last for d in self.days):
            raise ValueError("invalid calendar days")
        return self


class Reminder(Component):
    type: Literal["reminder"]
    time: Label
    schedule: Annotated[Text, Field(min_length=1)]
    detail: Text = ""


class Breakdown(Component):
    type: Literal["breakdown"]
    items: list[ValueItem] = Field(min_length=1, max_length=6)
    unit: Unit = ""

    @model_validator(mode="after")
    def shares(self):
        if any(i.value < 0 for i in self.items) or sum(i.value for i in self.items) <= 0:
            raise ValueError("nonnegative shares with positive total required")
        return self


class ComparisonRow(Schema):
    label: Label
    values: list[Text] = Field(min_length=2, max_length=3)


class Comparison(Component):
    type: Literal["comparison"]
    columns: list[Label] = Field(min_length=2, max_length=3)
    rows: list[ComparisonRow] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def aligned(self):
        if any(len(r.values) != len(self.columns) for r in self.rows):
            raise ValueError("column mismatch")
        return self


class BarChart(Component):
    type: Literal["bar_chart"]
    items: list[ValueItem] = Field(min_length=1, max_length=10)
    unit: Unit = ""

    @model_validator(mode="after")
    def nonnegative(self):
        if any(i.value < 0 for i in self.items):
            raise ValueError("negative bars unsupported")
        return self


class Knowledge(Component):
    type: Literal["knowledge"]
    summary: Annotated[Text, Field(min_length=1)]
    tags: list[Annotated[Text, Field(max_length=60)]] = Field(default_factory=list, max_length=6)
    detail: Text = ""


SCHEMAS = {
    c.model_fields["type"].annotation.__args__[0]: c
    for c in (
        Metric,
        Progress,
        MetricsGrid,
        LineChart,
        Checklist,
        Timeline,
        Calendar,
        Reminder,
        Breakdown,
        Comparison,
        BarChart,
        Knowledge,
    )
}


def validate_component(raw):
    if not isinstance(raw, dict) or raw.get("type") not in SCHEMAS:
        raise ValueError("unknown component")
    return SCHEMAS[raw["type"]].model_validate(raw).model_dump(exclude={"remaining"})


def validate_components(raw):
    """Bad UI never invalidates the action or triggers another model call."""
    valid = []
    if not isinstance(raw, list):
        return valid
    for component in raw[:3]:
        try:
            valid.append(validate_component(component))
        except (ValidationError, ValueError, TypeError, OverflowError):
            continue
    return valid


STATUSES = {
    "done": "Завершено",
    "active": "В процессе",
    "planned": "Запланировано",
    "event": "Событие",
}
MONTH_NAMES = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)


def fallback(component):
    """Plain text, escaped/paginated by the existing Telegram message renderer."""
    d = validate_component(component)
    kind, suffix = d["type"], (" " + d["unit"]) if d.get("unit") else ""
    lines = [d["title"]]
    if kind == "metric":
        lines += [fmt(d["value"]) + suffix, d["detail"]]
    elif kind == "progress":
        current, total = d["current"], d["total"]
        pct = current / total * 100
        fill = min(12, int(pct * 12 / 100 + 1e-9))
        lines += [
            f"{fmt(current)} из {fmt(total)}{suffix}",
            f"Осталось {fmt(max(0, total - current))}{suffix} · {pct:.1f}%".replace(".", ","),
            "🟩" * fill + "⬜" * (12 - fill),
        ]
        if current > total:
            lines.append("Цель превышена")
    elif kind in {"metrics_grid", "line_chart", "bar_chart", "breakdown"}:
        items = d.get("items", d.get("points", []))
        total = sum(i["value"] for i in items)
        if kind == "breakdown":
            lines.append("Всего: " + fmt(total) + suffix)
        for item in items:
            unit_suffix = " " + item["unit"] if item.get("unit") else suffix
            part = f"{item['label']}: {fmt(item['value'])}{unit_suffix}"
            if kind == "breakdown":
                part += f" · {item['value'] / total * 100:.1f}%".replace(".", ",")
            lines.append(part)
        if kind == "line_chart":
            lines += [
                "Равный шаг: последовательность наблюдений.",
                "Последнее значение: " + fmt(items[-1]["value"]) + suffix,
            ]
    elif kind == "checklist":
        done = sum(i["done"] for i in d["items"])
        lines.append(f"Выполнено {done} из {len(d['items'])}")
        lines += [("✓ " if i["done"] else "○ ") + i["label"] for i in d["items"]]
    elif kind == "timeline":
        lines += [
            f"{i['label']} — {STATUSES[i['status']]}" + (" · " + i["date"] if i["date"] else "")
            for i in d["items"]
        ]
    elif kind == "calendar":
        year, month = map(int, d["month"].split("-"))
        lines += [
            f"{MONTH_NAMES[month - 1].capitalize()} {year}",
            "Даты: " + (", ".join(map(str, sorted(d["days"]))) or "нет отмеченных дней"),
            d["legend"],
        ]
    elif kind == "reminder":
        lines += [d["time"], d["schedule"], d["detail"]]
    elif kind == "comparison":
        for item in d["rows"]:
            lines.append(
                item["label"]
                + ": "
                + "; ".join(
                    f"{col} — {v}" for col, v in zip(d["columns"], item["values"], strict=True)
                )
            )
    elif kind == "knowledge":
        lines += [d["summary"], " ".join(d["tags"]), d["detail"]]
    return "\n".join(line for line in lines if line)


def fits_height(components):
    # Conservative bound at Telegram's minimum 200px bubble width. Long data stays
    # readable through full text pagination rather than being clipped at 600px.
    import re

    estimate = 24
    for c in components:
        text = re.sub("<[^>]+>", "", REGISTRY[c["type"]](c))
        lines = sum(max(1, math.ceil(len(line) / 18)) for line in text.splitlines())
        # HTML fragments have little whitespace; count block rows as well.
        rows = len(c.get("items", c.get("rows", c.get("points", []))))
        base = {
            "calendar": 240,
            "line_chart": 210,
            "progress": 130,
            "metrics_grid": 100 + math.ceil(rows / 2) * 65,
        }.get(c["type"], 55 + rows * 28)
        estimate += max(base, lines * 22 + 40)
    return estimate <= 550


def ground_components(raw, question, sources):
    """Check numeric witnesses and keep provenance private, without an entailment LLM.

    A matching source ID alone is never evidence. Numeric inputs must occur in the
    selected source text or current owner message. This is a conservative witness
    check, not a claim that Python can prove arbitrary natural-language summaries.
    """
    import json
    import re

    by_id = {s.id: s for s in sources}
    accepted, provenance = [], []
    allowed_urls = {s.url for s in sources if s.url}

    def clean_strings(value, key=""):
        if isinstance(value, str) and key not in {"type", "source_ids"}:
            value = re.sub(r"\[(?:#?\d+|[NFDWH]\w+)\]", "", value)
            return re.sub(
                r"(?:https?://|tg://|javascript:|data:)[^\s<>\[\]()]+",
                lambda m: m[0] if m[0].rstrip(".,;!?") in allowed_urls else "[ссылка не проверена]",
                value,
            )
        if isinstance(value, dict):
            return {k: clean_strings(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [clean_strings(v, key) for v in value]
        return value

    def numbers(text):
        return {
            float(n.replace(",", "."))
            for n in re.findall(
                r"(?<![\w])[+-]?\d+(?:[.,]\d+)?", text.replace("\u202f", "").replace("\u00a0", "")
            )
        }

    def numeric_inputs(value, path=""):
        if type(value) in {int, float}:
            yield path, value
        elif isinstance(value, dict):
            for key, child in value.items():
                if key not in {"source_ids", "title"}:
                    yield from numeric_inputs(child, path + "." + key)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                yield from numeric_inputs(child, path + f"[{i}]")

    for candidate in raw[:3] if isinstance(raw, list) else []:
        try:
            candidate = clean_strings(candidate)
            component = validate_component(candidate)
        except (ValueError, TypeError, OverflowError):
            continue
        refs = component["source_ids"]
        if any(ref not in by_id for ref in refs):
            continue
        contexts = {"current_message": question} | {ref: by_id[ref].text for ref in refs}
        witnesses = {ref: numbers(text) for ref, text in contexts.items()}
        derived = {}
        # Derive current from a single structured fact with the same units/total.
        # There is no domain vocabulary or alternate progress action here.
        if component["type"] == "progress":
            if candidate.get("remaining") is not None:
                remaining = candidate["remaining"]
                total_ref = next(
                    (r for r, ns in witnesses.items() if component["total"] in ns), None
                )
                remaining_ref = next((r for r, ns in witnesses.items() if remaining in ns), None)
                if total_ref and remaining_ref:
                    derived[".current"] = {
                        "operation": "total - remaining",
                        "total": component["total"],
                        "remaining": remaining,
                        "total_source_id": total_ref,
                        "remaining_source_id": remaining_ref,
                    }
            for ref in refs:
                source = by_id[ref]
                if source.kind != "Актуальный факт":
                    continue
                try:
                    value = json.loads(
                        source.text.split("\nИсходное сообщение:", 1)[0].split(" = ", 1)[1]
                    )
                    if not isinstance(value, dict) or value.get("total") != component["total"]:
                        continue
                    if (
                        component["unit"]
                        and value.get("unit")
                        and (value["unit"] != component["unit"])
                    ):
                        derived[".current"] = None
                        break
                    if "remaining" not in value:
                        continue
                    expected = validate_component(
                        {
                            "type": "progress",
                            "title": component["title"],
                            "total": value["total"],
                            "remaining": value["remaining"],
                        }
                    )["current"]
                    if not math.isclose(component["current"], expected):
                        raise ValueError("current contradicts fact")
                    component["current"] = expected
                    derived[".current"] = {
                        "source_id": ref,
                        "operation": "total - remaining",
                        "total": value["total"],
                        "remaining": value["remaining"],
                    }
                except (KeyError, IndexError, TypeError, ValueError):
                    derived[".current"] = None
                    break
        inputs, valid = [], True
        for path, value in numeric_inputs(component):
            if path in derived:
                if derived[path] is None:
                    valid = False
                    break
                inputs.append({"path": path, "value": value, **derived[path]})
                continue
            ref = next((r for r, ns in witnesses.items() if value in ns), None)
            if ref is None:
                valid = False
                break
            inputs.append({"path": path, "value": value, "source_id": ref})
        if valid:
            accepted.append(component)
            provenance.append(
                {
                    "type": component["type"],
                    "source_ids": refs,
                    "inputs": inputs,
                    "evidence": (
                        "Числовые входы найдены; смысл текста/единиц интерпретирован моделью."
                    ),
                }
            )
    return accepted, provenance
