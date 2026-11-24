"""A dashboard card, plus the frame its source returned, as an ECharts option.

This is the one module that knows ECharts' option format. It picks columns and
says how to draw them; the numbers go into `dataset.source` untouched. Function-
valued settings (number formatting) can't travel as JSON, so `static/charts.js`
adds those in the browser.
"""

from datetime import date
from typing import TYPE_CHECKING, Any

from goblinvest.query import Frame

if TYPE_CHECKING:
    from goblinvest.dashboards import Card


class CardError(Exception):
    """A card asked for something its source doesn't have."""


def column(frame: Frame, name: str) -> int:
    try:
        return frame.columns.index(name)
    except ValueError:
        raise CardError(
            f"no column {name!r}; this source has {', '.join(frame.columns) or 'none'}"
        ) from None


def merge(base: dict, over: dict) -> dict:
    """`over` laid on top of `base`, recursing into dicts; anything else, lists
    included, is replaced whole."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def _json(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date) else value


_DIM_TYPES = {"date": "time", "number": "float", "text": "ordinal"}


def _dataset(frame: Frame, picks: list[int]) -> dict:
    return {
        "dimensions": [
            {"name": frame.columns[i], "type": _DIM_TYPES[frame.kinds[i]]} for i in picks
        ],
        "source": [[_json(row[i]) for i in picks] for row in frame.rows],
    }


def _ys(card: "Card", frame: Frame, skip: int) -> list[int]:
    if card.y is not None:
        return [column(frame, name) for name in card.y]
    return [i for i, kind in enumerate(frame.kinds) if kind == "number" and i != skip]


def option(card: "Card", frame: Frame) -> dict:
    if card.type == "pie":
        built = _pie(card, frame)
    else:
        built = _cartesian(card, frame)
    return merge(built, card.echarts)


def _cartesian(card: "Card", frame: Frame) -> dict:
    x = column(frame, card.x) if card.x else 0
    ys = _ys(card, frame, skip=x)
    names = [frame.columns[i] for i in ys]
    for name in [*card.right, *card.series]:
        if name not in names:
            raise CardError(f"{name!r} is not one of this card's y columns: {', '.join(names)}")

    x_name, x_kind = frame.columns[x], frame.kinds[x]
    series = []
    for name in names:
        extra = card.series.get(name)
        kind = (extra.type if extra and extra.type else None) or card.type
        right = name in card.right
        one: dict[str, Any] = {
            "type": kind,
            "name": name,
            "encode": {"x": x_name, "y": name},
            "yAxisIndex": 1 if right else 0,
            "emphasis": {"focus": "series"},
        }
        stack = extra.stack if extra and extra.stack is not None else card.stack
        if stack:
            # Stacking across two axes would add numbers in different units.
            one["stack"] = "right" if right else "left"
        if kind == "line":
            one["showSymbol"] = False
            area = extra.area if extra and extra.area is not None else card.area
            if area:
                one["areaStyle"] = {}
        if extra:
            one = merge(one, extra.echarts)
        series.append(one)

    y_axes: list[dict] = [{"type": "value"}]
    if card.right:
        y_axes.append({"type": "value", "position": "right", "splitLine": {"show": False}})
    time = x_kind == "date"
    built: dict[str, Any] = {
        "dataset": _dataset(frame, [x, *ys]),
        "xAxis": {"type": "time" if time else "value" if x_kind == "number" else "category"},
        "yAxis": y_axes,
        "series": series,
        "tooltip": {"trigger": "axis"},
        "legend": {"type": "scroll", "top": 0},
        "grid": {
            "left": 8,
            "right": 8,
            "top": 32,
            "bottom": 40 if time else 8,
            "containLabel": True,
        },
    }
    if time:
        built["dataZoom"] = [
            {"type": "inside"},
            {"type": "slider", "height": 18, "bottom": 6},
        ]
    return built


def _pie(card: "Card", frame: Frame) -> dict:
    common: dict[str, Any] = {
        "tooltip": {"trigger": "item"},
        "legend": {"type": "scroll", "top": 0},
    }
    shape = {"type": "pie", "radius": "65%", "center": ["50%", "55%"]}

    if card.labels:
        label = column(frame, card.labels)
        ys = _ys(card, frame, skip=label)
        if len(ys) != 1:
            names = ", ".join(frame.columns[i] for i in ys) or "none"
            raise CardError(f"a pie with labels takes exactly one y column, not {names}")
        return common | {
            "dataset": _dataset(frame, [label, ys[0]]),
            "series": [
                shape
                | {"encode": {"itemName": frame.columns[label], "value": frame.columns[ys[0]]}}
            ],
        }

    # No labels: one slice per y column, at the source's last row -- for a
    # series over time, where things stand today.
    x = column(frame, card.x) if card.x else 0
    ys = _ys(card, frame, skip=x)
    last = frame.rows[-1] if frame.rows else None
    data = [{"name": frame.columns[i], "value": last[i]} for i in ys] if last else []
    return common | {"series": [shape | {"data": data}]}
