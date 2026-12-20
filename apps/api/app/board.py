"""One card of the panel's home board (#777), read in one statement: how many rows wait, since
when, and the few the card shows.

Each module that answers a card builds the statement over its own tables (ADR 0003) and reads
it through `read_board`. The count and the bounds are window values over every row the
statement's WHERE keeps, so they are exact whatever the limit, and they agree with the rows
shown because one statement (one snapshot) reads both. A card with nothing waiting reads no
row: count 0, no bounds.

`local_midnight` is the day's edge in the business time zone, by Postgres's own time zones: the
follow-ups due "today" and the actions taken "today" use the same one.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import TIMESTAMP, ColumnElement, Date, Row, Select, cast, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

_COUNT: Final = "board_count"
_OLDEST_AT: Final = "board_oldest_at"
_NEWEST_AT: Final = "board_newest_at"
_NEWEST_ID: Final = "board_newest_id"

# A statement of any columns, and a row of one: each card names its own.
type _AnySelect = Select[*tuple[Any, ...]]
type _AnyRow = Row[*tuple[Any, ...]]


@dataclass(frozen=True)
class Board[RowT]:
    """`count` rows wait; the longest since `oldest_at`, the latest since `newest_at` (the row
    `newest_id`); `rows` are the first few in the card's order."""

    count: int
    oldest_at: datetime | None
    newest_at: datetime | None
    newest_id: uuid.UUID | None
    rows: tuple[RowT, ...]


def board_statement(
    statement: _AnySelect,
    row_id: InstrumentedAttribute[uuid.UUID],
    since: InstrumentedAttribute[datetime],
    *,
    oldest_first: bool,
    limit: int,
) -> _AnySelect:
    """`statement` (its columns and WHERE are the caller's) with the card's count and bounds
    added, ordered by `since` then `row_id` (the longest waiting first, or the latest first)
    and cut at `limit` rows."""
    newest = (since.desc(), row_id.desc())
    return (
        statement.add_columns(
            func.count().over().label(_COUNT),
            func.min(since).over().label(_OLDEST_AT),
            func.max(since).over().label(_NEWEST_AT),
            func.first_value(row_id).over(order_by=newest).label(_NEWEST_ID),
        )
        .order_by(*((since, row_id) if oldest_first else newest))
        .limit(limit)
    )


async def read_board[RowT](
    session: AsyncSession, statement: _AnySelect, shape: Callable[[_AnyRow], RowT]
) -> Board[RowT]:
    """Runs a `board_statement` (one statement) and shapes each row it shows."""
    rows = (await session.execute(statement)).all()
    if not rows:
        return Board(count=0, oldest_at=None, newest_at=None, newest_id=None, rows=())
    first = rows[0]._mapping
    return Board(
        count=first[_COUNT],
        oldest_at=first[_OLDEST_AT],
        newest_at=first[_NEWEST_AT],
        newest_id=first[_NEWEST_ID],
        rows=tuple(shape(row) for row in rows),
    )


def local_midnight(
    time_zone: str, moment: datetime, *, days_ahead: int = 0
) -> ColumnElement[datetime]:
    """Midnight in `time_zone` at the start of the day `moment` falls on there, `days_ahead`
    days later (1: the end of that day), as an expression for a statement: local midnight by
    Postgres's own time zones, so a daylight-saving day is 23 or 25 hours long."""
    day = cast(func.timezone(time_zone, moment), Date)
    return func.timezone(time_zone, cast(day + days_ahead, TIMESTAMP))
