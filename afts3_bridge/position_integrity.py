"""
Position check before the order generator trades (spec section 6.7)

The order generator trades the difference between a band and the recorded position.
pysystemtrade can take a wrong position for a right one, without an error: it reads a
position file it cannot open as a position of 0 (the Parquet position classes turn any
error into missing data, and the current position of missing data is 0), and it can
lose a fill stamped before the last recorded one, which this check sees only in part
(the limit, below). run_guarded therefore starts update_strategy_orders and
run_strategy_order_generator only if position_integrity_problem finds nothing.

Two checks, in this order. First every file of the strategy and contract positions,
whether its instrument is traded or not, read without pysystemtrade's position classes:
its name is one pysystemtrade reads back as that file, it opens, and it holds only the
position column, with a last row that is dated after all the others, not after the time
now, without a time zone, and is a whole number of contracts. pysystemtrade records a
fill only with a naive local stamp later than the last one, so after a last row dated
ahead of the clock, or in a time zone, the next fill would be lost. The history above
the last row is not judged: pysystemtrade trades on the last row alone. Then
pysystemtrade's own comparison, for each instrument, of the sum of the strategy
positions with the sum of the contract positions. It reads a damaged file as 0, so it is
made only when every file is good.

Anything that cannot be checked refuses. No position file at all passes: that is the
first cycle.

The limit: an error that both records share passes. The ordinary lost fill is one: in
the hour a clock change repeats, a fill of a contract whose own last stamp is later
raises in the contract's record, which pysystemtrade updates first, and ends the stack
handler before the strategy's record is tried, so neither has the fill. The check
refuses while the clock is behind that stamp and passes after it. Such a fill, the files
of an instrument gone from both records or a wrong fill in both show only against the
Gateway's positions: the stack handler's "Break for ..." (AFTS3 runbook step 10), which
locks the instrument, or the reconcile report (step 12). Two errors that cancel in one
sum pass too.

The check changes no position file, and it runs when the process starts.
"""

import datetime
import numbers
from pathlib import Path

import pandas as pd

from sysdata.data_blob import dataBlob
from sysdata.parquet.parquet_access import LocalAccessor
from sysdata.parquet.parquet_historic_contract_positions import (
    CONTRACT_POSITION_COLLECTION,
    from_contract_to_key,
    from_key_to_contract,
)
from sysdata.parquet.parquet_historic_strategy_positions import (
    STRATEGY_POSITION_COLLECTION,
)
from sysobjects.production.tradeable_object import instrumentStrategy
from sysproduction.data.positions import diagPositions

from afts3_bridge import run_system_afts3

# Each collection, with the key pysystemtrade reads for a key it has listed: it makes the
# file's name again from the strategy and instrument, or the contract, in the name
POSITION_COLLECTIONS = {
    STRATEGY_POSITION_COLLECTION: lambda key: instrumentStrategy.from_key(key).key,
    CONTRACT_POSITION_COLLECTION: lambda key: from_contract_to_key(
        from_key_to_contract(key)
    ),
}

# The one column pysystemtrade writes
POSITION_COLUMN = "position"

REFUSAL = (
    "Position check refused: %s. The order generator trades from the recorded "
    "positions, and pysystemtrade reads a damaged position file as 0. Run no further "
    "step of the cycle. If run_stack_handler is running, set it to Pause, not STOP: the "
    "clean-up that STOP runs writes the position files. Keep every position file as it "
    "is, compare the positions with the Gateway's and ask; never edit, move or delete a "
    "position file to pass this check. See step 9 of the AFTS3 runbook "
    "docs/runbooks/pst-daily-cycle.md"
)


def position_files(data: dataBlob) -> list[str]:
    """
    The key and collection of every strategy and contract position file, good or not;
    empty before the first fill
    """
    return [
        "%s in %s" % (key, collection)
        for collection in POSITION_COLLECTIONS
        for key in _keys_in_folder(data, collection)
    ]


def unreadable_position_files(data: dataBlob) -> list[str]:
    """
    A line for each strategy or contract position file pysystemtrade would not read as
    the position it holds, naming the file's key and collection; empty when all are good
    """
    problems = []
    for collection in POSITION_COLLECTIONS:
        listed = data.parquet_access.get_all_identifiers_with_data_type(collection)
        for key in _keys_in_folder(data, collection):
            problem = _file_problem(data, collection, key, listed)
            if problem is not None:
                problems.append("%s in %s %s" % (key, collection, problem))

    return problems


def position_integrity_problem(data: dataBlob) -> str | None:
    """
    Why the order generator must not trade from the recorded positions, naming each
    damaged file or each instrument whose strategy and contract positions disagree; None
    when every file is good and they agree
    """
    try:
        problems = unreadable_position_files(data)
        if len(problems) == 0:
            problems = _disagreements(data)
    except Exception as e:
        problems = ["could not check the positions (%s)" % _in_one_line(e)]

    if len(problems) == 0:
        return None

    return REFUSAL % "; ".join(problems)


def _keys_in_folder(data: dataBlob, collection: str) -> list[str]:
    # The folder itself, since pysystemtrade's list cuts a name at its first dot and is
    # empty, without an error, for a folder that cannot be read
    folder = data.parquet_access.accessor.get_pathname_given_data_type(collection)
    return [
        filename.removesuffix("." + LocalAccessor.EXTENSION)
        for filename in sorted(path.name for path in Path(folder).iterdir())
        if filename.endswith(LocalAccessor.EXTENSION)
    ]


def _file_problem(
    data: dataBlob, collection: str, key: str, listed: list[str]
) -> str | None:
    if key not in listed or not _reads_back(collection, key):
        return "is not a name pysystemtrade reads back as this file"

    try:
        positions = data.parquet_access.read_data_given_data_type_and_identifier(
            data_type=collection, identifier=key
        )
    except Exception as e:
        return "could not be read (%s)" % _in_one_line(e)

    columns = list(positions.columns)
    if columns != [POSITION_COLUMN]:
        return "has the columns %s, not only %r" % (columns, POSITION_COLUMN)

    if len(positions) == 0:
        return "has no rows"

    if not _last_is_latest(positions.index):
        return "has a last row not dated after all the others"

    unrecordable = _next_fill_problem(positions.index[-1])
    if unrecordable is not None:
        return unrecordable

    last = positions[POSITION_COLUMN].iloc[-1]
    if not _is_whole_number(last):
        return "ends in %s (%s), not a whole number of contracts" % (
            last,
            type(last).__name__,
        )

    return None


def _in_one_line(error: Exception) -> str:
    # pyarrow's messages can hold line breaks, and a refusal is read with grep
    return "%s: %s" % (type(error).__name__, " ".join(str(error).split()))


def _reads_back(collection: str, key: str) -> bool:
    try:
        return POSITION_COLLECTIONS[collection](key) == key
    except Exception:
        # Not a strategy and an instrument, or not a contract
        return False


def _last_is_latest(dates: pd.Index) -> bool:
    if not isinstance(dates, pd.DatetimeIndex) or pd.isna(dates[-1]):
        return False

    return bool((dates[:-1] < dates[-1]).all())


def _next_fill_problem(last: pd.Timestamp) -> str | None:
    # pysystemtrade stamps a fill with its naive local time and records it only if that
    # is later than the last stamp
    if last.tzinfo is not None:
        return (
            "has a last row dated in a time zone (%s), so the next fill cannot be "
            "recorded" % last.tzinfo
        )

    now = _now_in_stamp_zone()
    if last > now:
        return (
            "has a last row dated %s, after the time now %s in the stamp zone, so a "
            "fill before then cannot be recorded" % (last, now)
        )

    return None


def _now_in_stamp_zone() -> datetime.datetime:
    # Read after each file, so that a fill recorded during the check is not after it.
    # The hook's clock and zone, so a test sets one clock for every step
    now = run_system_afts3.utc_now().astimezone(run_system_afts3.stamp_zone())
    return now.replace(tzinfo=None)


def _is_whole_number(value) -> bool:
    # A bool is a number to Python; NaN and the infinities are not whole
    return (
        isinstance(value, numbers.Real)
        and not isinstance(value, bool)
        and float(value).is_integer()
    )


def _disagreements(data: dataBlob) -> list[str]:
    diag_positions = diagPositions(data)
    breaks = diag_positions.get_list_of_breaks_between_contract_and_strategy_positions()
    if len(breaks) == 0:
        return []

    strategies = diag_positions.get_all_current_strategy_instrument_positions().sum_for_instrument()
    contracts = diag_positions.get_all_current_contract_positions().sum_for_instrument()
    named = [
        "%s (strategies %d, contracts %d)"
        % (
            instrument_code,
            strategies.position_for_instrument(instrument_code),
            contracts.position_for_instrument(instrument_code),
        )
        for instrument_code in sorted(
            instrument.instrument_code for instrument in breaks
        )
    ]
    return ["strategy and contract positions disagree: " + ", ".join(named)]
