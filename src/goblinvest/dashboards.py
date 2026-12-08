"""Dashboards: one YAML file per dashboard, a list of cards in it.

    data/users/<id>/dashboards/<slug>.yaml

Each card is a SQL query and a way to draw its result: a `table`, or a `line`
/ `bar` / `pie` chart. The query runs in DuckDB (`query.py`) over tables that
are goblinvest_core's own answers: every source below is a table of the same
name, holding what that core call returns with no arguments. A file can add
its own under `tables:`, either a source called with arguments or SQL over
other tables that every card can then read.

So whatever a dashboard computes is written in its own file, by its user — the
UI layer holds no finance logic, it runs the user's. The file is data, not code:
`yaml.safe_load`, the models below, and a locked-down DuckDB.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from goblinvest import charts, query, storage, vaults
from goblinvest.charts import CardError, column

MAIN_SLUG = "main-dashboard"


# --- sources ----------------------------------------------------------------


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(_Args):
    pass


class AccumulateMvArgs(_Args):
    group_by: Literal["account_name", "asset", "account_group_name"] | None = None


Names = str | list[str] | None


class ListTransactionsArgs(_Args):
    start_date: date | None = None
    end_date: date | None = None
    accounts: Names = None
    account_groups: Names = None
    assets: Names = None
    categories: Names = None
    descriptions: Names = None
    apply_ownership_share: bool = False


@dataclass(frozen=True)
class Source:
    args: type[_Args]
    call: Callable[..., Any]  # (vault, **args) -> DataFrame


# Each is a core call, unchanged but for accumulate_mv's date index becoming a
# `date` column, since a SQL table has no index.
SOURCES: dict[str, Source] = {
    "list_transactions": Source(ListTransactionsArgs, lambda v, **a: v.list_transactions(**a)),
    "summarize_accounts": Source(NoArgs, lambda v: v.summarize_accounts()),
    "accumulate_mv": Source(AccumulateMvArgs, lambda v, **a: v.accumulate_mv(**a).reset_index()),
    "list_accounts": Source(NoArgs, lambda v: v.list_accounts()),
    "list_assets": Source(NoArgs, lambda v: v.list_assets()),
    "list_categories": Source(NoArgs, lambda v: v.list_categories()),
}


def _check_args(source: str, args: dict[str, Any]) -> _Args:
    try:
        return SOURCES[source].args.model_validate(args)
    except ValidationError as exc:
        raise ValueError(f"args: {_explain(exc)}") from None


# --- the file format --------------------------------------------------------


class Table(BaseModel):
    """An entry under `tables:` — exactly one of `source` or `sql`."""

    model_config = ConfigDict(extra="forbid")

    source: str | None = None
    args: dict[str, Any] = {}
    sql: str | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> "Table":
        if (self.source is None) == (self.sql is None):
            raise ValueError("give a table either `source:` (and `args:`) or `sql:`")
        if self.source is not None:
            if self.source not in SOURCES:
                raise ValueError(
                    f"unknown source {self.source!r}; the sources are {', '.join(SOURCES)}"
                )
            _check_args(self.source, self.args)
        elif self.args:
            raise ValueError("`args:` goes with `source:`, not `sql:`")
        return self


class SeriesOptions(BaseModel):
    """Per-series overrides on a line or bar card, keyed by column name."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["line", "bar"] | None = None
    area: bool | None = None
    stack: bool | None = None
    echarts: dict[str, Any] = {}


class Card(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["table", "line", "bar", "pie"]
    sql: str
    title: str = ""
    width: int = Field(12, ge=1, le=12)
    height: int = Field(320, ge=100, le=2000)
    # table: a column to split the rows into labelled groups by, in the order
    # the query returned them; the column itself moves into the group labels
    group_rows: str | None = None
    # table: how many of the query's last rows are a footer (totals, say) --
    # drawn in <tfoot>, apart from the groups, and never moved by a sort
    footer_rows: int = Field(0, ge=0)
    # charts: the x column (default the first), the y columns (default every
    # numeric one but x), and for a pie, the column naming the slices
    x: str | None = None
    y: list[str] | None = None
    labels: str | None = None
    stack: bool = False
    area: bool = False
    right: list[str] = []
    series: dict[str, SeriesOptions] = {}
    # merged over the generated ECharts option: the escape hatch for anything
    # the keys above don't cover
    echarts: dict[str, Any] = {}


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    tables: dict[str, Any] = {}
    cards: list[Any] = []


def _explain(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"])
        msg = err["msg"].removeprefix("Value error, ")
        parts.append(f"{where}: {msg}" if where else msg)
    return "; ".join(parts)


@dataclass
class Parsed:
    """A dashboard file read as far as it would go. `error` is about the file
    as a whole; a card or table that didn't validate is a string in its place."""

    title: str | None = None
    tables: dict[str, Table | str] = field(default_factory=dict)
    cards: list[Card | str] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def errors(self) -> list[str]:
        if self.error:
            return [self.error]
        return [f"table {name}: {t}" for name, t in self.tables.items() if isinstance(t, str)] + [
            f"card {n}: {c}" for n, c in enumerate(self.cards, 1) if isinstance(c, str)
        ]


def _table(name: str, raw: Any) -> Table | str:
    if not query.NAME.match(name):
        return "a table name is lowercase letters, digits and _, starting with a letter"
    if name in SOURCES:
        return f"{name!r} is already a source's name"
    try:
        return Table.model_validate(raw)
    except ValidationError as exc:
        return _explain(exc)


def parse(text: str) -> Parsed:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return Parsed(error=f"not valid YAML: {exc}")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return Parsed(error="the file should be a mapping with `title:`, `tables:` and `cards:`")
    try:
        top = _File.model_validate(data)
    except ValidationError as exc:
        return Parsed(error=_explain(exc))

    cards: list[Card | str] = []
    for raw in top.cards:
        try:
            cards.append(Card.model_validate(raw))
        except ValidationError as exc:
            cards.append(_explain(exc))
    tables = {str(name): _table(str(name), raw) for name, raw in top.tables.items()}
    return Parsed(top.title, tables, cards)


# --- on disk ----------------------------------------------------------------

_HEADER = """\
# Each card is a SQL query (DuckDB's dialect) and a way to draw what it returns.
#
# Tables: every goblinvest_core source is a table of the same name, holding
# what that call returns with no arguments:
#   list_transactions, summarize_accounts, accumulate_mv,
#   list_accounts, list_assets, list_categories
# Under `tables:` a file can add its own, which every card can read:
#   name: {source: <a source>, args: {...}}   -- core asked for something narrower
#   name: {sql: <a query over other tables>}  -- your own reusable step
# A table is only loaded if some query mentions it.
#
# A card has a `type` (table, line, bar, pie) and `sql`; the rest is optional:
#   title, width (out of 12), height (px, charts)
#   group_rows -- table: a column to split the rows into labelled groups by
#   footer_rows -- table: how many of the last rows are a footer (e.g. a total)
#   x, y      -- charts: the x column (default the first) and a list of y columns
#   labels    -- pie: the column naming the slices (default: y at the last row)
#   stack, area, right (y columns drawn against a second axis); a stack is
#             in column order, the first column at the bottom
#   series    -- per-column overrides: {type, area, stack, echarts}
#   echarts   -- merged over the generated ECharts option
"""

MAIN_DEFAULT = (
    _HEADER
    + """
title: Main Dashboard

tables:
  mv_by_group:
    source: accumulate_mv
    args:
      group_by: account_group_name

cards:
  - type: table
    title: Holdings by account
    sql: |
      select coalesce(account_name, 'Total') as account_name,
             account_group_name,
             sum(market_value) as market_value
      from summarize_accounts
      group by grouping sets ((account_name, account_group_name), ())
      order by grouping(account_name), account_name
    footer_rows: 1

  - type: line
    title: Market value by account group
    # Stacked in column order, first at the bottom: to reorder, name the
    # columns, e.g. `select date, cash, investments, debt, ...`
    sql: |
      select *, list_sum([*columns(* exclude (date))]) as net
      from mv_by_group
      order by date
    stack: true
    area: true
    height: 380
    series:
      net:
        stack: false
        area: false
        echarts:
          z: 10
          lineStyle: {width: 3, color: "#000"}
          itemStyle: {color: "#000"}
"""
)


def default_text(slug: str, title: str) -> str:
    if slug == MAIN_SLUG:
        return MAIN_DEFAULT
    # A JSON string is a YAML string, quoted and escaped whatever the label holds.
    return _HEADER + f"\ntitle: {json.dumps(title)}\ncards: []\n"


def read(user_id: int, slug: str, title: str) -> str:
    """The dashboard's YAML. A dashboard that has never been opened gets its
    starting file written, so there is always a file to edit by hand."""
    path = storage.dashboard_path(user_id, slug)
    if not path.is_file():
        write(user_id, slug, default_text(slug, title))
    return path.read_text(encoding="utf-8")


def write(user_id: int, slug: str, text: str) -> None:
    path = storage.dashboard_path(user_id, slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
    tmp.replace(path)


# --- rendering --------------------------------------------------------------


@dataclass
class TableView:
    """`groups` is (label, rows) pairs; an ungrouped table is one group with
    no label."""

    columns: list[str]
    kinds: list[str]
    groups: list[tuple[Any, list[list[Any]]]]
    footer: list[list[Any]] = field(default_factory=list)


@dataclass
class Rendered:
    title: str
    width: int
    height: int = 320
    table: TableView | None = None
    chart: dict | None = None
    error: str = ""


def _table_view(card: Card, frame: query.Frame) -> TableView:
    picks = list(range(len(frame.columns)))
    split = len(frame.rows) - min(card.footer_rows, len(frame.rows))
    body, footer = frame.rows[:split], frame.rows[split:]
    if card.group_rows is None:
        groups = [(None, body)]
    else:
        by = column(frame, card.group_rows)
        picks.remove(by)
        grouped: dict[Any, list[list[Any]]] = {}
        for row in body:
            grouped.setdefault(row[by], []).append(row)
        groups = list(grouped.items())
    return TableView(
        columns=[frame.columns[i] for i in picks],
        kinds=[frame.kinds[i] for i in picks],
        groups=[(label, [[row[i] for i in picks] for row in rows]) for label, rows in groups],
        footer=[[row[i] for i in picks] for row in footer],
    )


def _loaders(vault: Any, tables: dict[str, Table | str]) -> dict[str, Callable[[], Any]]:
    """What each table name loads, called only when a query first needs it."""

    def call(source: str, args: dict[str, Any]) -> Callable[[], Any]:
        def load() -> Any:
            return SOURCES[source].call(vault, **_check_args(source, args).model_dump())

        return load

    loaders = {name: call(name, {}) for name in SOURCES}
    for name, table in tables.items():
        if isinstance(table, Table) and table.source is not None:
            loaders[name] = call(table.source, table.args)
    return loaders


def render(vault: Any, parsed: Parsed) -> list[Rendered]:
    """Every card drawn from its query, all against one DuckDB, so a table two
    cards read is loaded from core once."""
    views = {name: t.sql for name, t in parsed.tables.items() if isinstance(t, Table) and t.sql}
    out = []
    with query.Workspace(_loaders(vault, parsed.tables), views) as workspace:
        for n, card in enumerate(parsed.cards, 1):
            if isinstance(card, str):
                out.append(Rendered(title=f"card {n}", width=12, error=card))
                continue
            shown = Rendered(card.title, card.width, card.height)
            try:
                frame = workspace.query(card.sql)
                if card.type == "table":
                    shown.table = _table_view(card, frame)
                else:
                    shown.chart = charts.option(card, frame)
            except (CardError, query.QueryError) as exc:
                shown.error = str(exc)
            except vaults.CORE_ERRORS as exc:
                shown.error = vaults.explain(exc)
            out.append(shown)
    return out
