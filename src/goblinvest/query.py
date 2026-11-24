"""The SQL a dashboard's cards are written in, run by DuckDB over core's tables.

Each dashboard page gets one throwaway in-memory DuckDB. The tables in it are
goblinvest_core's DataFrames, and each is loaded **only when a query names
it** — a dashboard that never mentions `list_transactions` never asks core for
the ledger — and at most once per page, however many cards read it.

DuckDB is locked down before anything runs: no file system, no network, no
extensions, no Python variables, and no changing any of that from SQL
(`lock_configuration`). A query that runs too long is interrupted. What a
dashboard's SQL can reach is the tables this module registers, which are the
signed-in user's own data, and nothing else.
"""

import math
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Self

import duckdb

TIMEOUT_SECONDS = 5.0

_CONFIG = {
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "python_enable_replacements": False,
    "memory_limit": "1GB",
    "threads": 1,  # the queries are small; no worker threads to start and stop
    "lock_configuration": True,
}

# A dynamic PIVOT is a CREATE (of the enum it pivots on) and then a SELECT, so
# CREATE has to pass. Neither can reach anything outside the in-memory
# database, which is gone at the end of the request.
_ALLOWED = {duckdb.StatementType.SELECT, duckdb.StatementType.CREATE}

NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


class QueryError(Exception):
    """A dashboard's SQL failed: bad syntax, an unknown table, a timeout."""


@dataclass(frozen=True)
class Frame:
    """A query's result as plain Python: column names, a kind per column
    (`"date"`, `"number"` or `"text"`), and rows of `date` / `int` / `float` /
    `str`, with `None` for SQL NULL and for NaN."""

    columns: list[str]
    kinds: list[str]
    rows: list[list[Any]]


_NUMBER_TYPES = (
    "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT",
    "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT",
    "FLOAT", "DOUBLE", "DECIMAL",
)  # fmt: skip


def _kind(duck_type: str) -> str:
    if duck_type.startswith(("DATE", "TIMESTAMP")):
        return "date"
    if duck_type.startswith(_NUMBER_TYPES):
        return "number"
    return "text"


def _cell(value: Any) -> Any:
    # Every date in this app is a day, so a TIMESTAMP (what pandas dates and
    # date_trunc() arrive as) is shown and charted as one.
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


class Workspace:
    """One page's DuckDB.

    `loaders` maps a table name to a function returning its DataFrame, called
    the first time a query needs that table. `views` maps a name to SQL over
    other tables, created (as a view) the first time it is needed.
    """

    def __init__(self, loaders: dict[str, Callable[[], Any]], views: dict[str, str]):
        self.loaders = loaders
        self.views = views
        self.ready: set[str] = set()
        self.con = duckdb.connect(":memory:", config=_CONFIG)

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _names(self, sql: str) -> list[str]:
        """The known tables `sql` mentions, by whole word. DuckDB's own
        `get_table_names` can't see through a PIVOT, and a word that only looks
        like a table name (in a comment, say) costs a load, not a wrong answer."""
        words = set(re.findall(r"[a-z_][a-z0-9_]*", sql.lower()))
        return sorted(words & (self.loaders.keys() | self.views.keys()))

    def _prepare(self, sql: str, path: tuple[str, ...] = ()) -> None:
        """Load or create every table `sql` names, and what those depend on."""
        for name in self._names(sql):
            if name in self.ready:
                continue
            if name in path:
                loop = " -> ".join((*path[path.index(name) :], name))
                raise QueryError(f"tables refer to each other in a loop: {loop}")
            if name in self.views:
                self._prepare(self.views[name], (*path, name))
                self._run(f'CREATE VIEW "{name}" AS {self.views[name]}', what=f"table {name}")
            else:
                self.con.register(name, self.loaders[name]())
            self.ready.add(name)

    def _run(self, sql: str, what: str = "query") -> Any:
        timer = threading.Timer(TIMEOUT_SECONDS, self.con.interrupt)
        timer.start()
        try:
            return self.con.sql(sql)
        except duckdb.InterruptException:
            raise QueryError(f"{what} took longer than {TIMEOUT_SECONDS:g}s") from None
        except duckdb.Error as exc:
            raise QueryError(_short(exc)) from None
        finally:
            timer.cancel()

    def query(self, sql: str) -> Frame:
        try:
            statements = self.con.extract_statements(sql)
        except duckdb.Error as exc:
            raise QueryError(_short(exc)) from None
        if not statements:
            raise QueryError("the sql is empty")
        if any(s.type not in _ALLOWED for s in statements):
            raise QueryError("only queries can run here (SELECT, WITH, PIVOT, ...)")

        self._prepare(sql)
        relation = self._run(sql)
        if relation is None:
            raise QueryError("the sql returned no rows to show (does it end in a query?)")
        timer = threading.Timer(TIMEOUT_SECONDS, self.con.interrupt)
        timer.start()
        try:
            rows = relation.fetchall()
        except duckdb.InterruptException:
            raise QueryError(f"query took longer than {TIMEOUT_SECONDS:g}s") from None
        except duckdb.Error as exc:
            raise QueryError(_short(exc)) from None
        finally:
            timer.cancel()
        return Frame(
            columns=list(relation.columns),
            kinds=[_kind(str(t)) for t in relation.types],
            rows=[[_cell(v) for v in row] for row in rows],
        )


def _short(exc: Exception) -> str:
    """DuckDB's first line: what went wrong, without the caret drawing under
    it or a "did you mean" that suggests DuckDB's own catalog tables."""
    return str(exc).strip().splitlines()[0]
