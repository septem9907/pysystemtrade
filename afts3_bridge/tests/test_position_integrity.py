"""
Tests for the position check before order generation (spec section 6.7).

No test connects to IB or MongoDB: every socket connection is blocked, and the dataBlob
is pysystemtrade's own on a Parquet store in a temporary folder, which records and
refuses any attempt to build a MongoDB or IB class. The position files are written by
pysystemtrade's own classes, then damaged as the test needs. One fixed clock serves the
check and pysystemtrade's position stamps.
"""

import copy
import datetime
import socket
import types
import zoneinfo
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sysdata.data_blob import dataBlob
from sysdata.mongodb.mongo_roll_state_storage import mongoRollStateData
from sysdata.parquet.parquet_access import ParquetAccess
from sysdata.parquet.parquet_historic_contract_positions import (
    parquetContractPositionData,
)
from sysdata.parquet.parquet_historic_strategy_positions import (
    parquetStrategyPositionData,
)
from sysdata.production import historic_strategy_positions
from sysexecution.orders.contract_orders import contractOrder
from sysexecution.orders.instrument_orders import instrumentOrder
from sysexecution.stack_handler.fills import stackHandlerForFills
from sysexecution.trade_qty import tradeQuantity
from sysobjects.contracts import futuresContract
from sysobjects.production.tradeable_object import instrumentStrategy
from sysproduction.data import positions as production_positions
from sysproduction.data.positions import diagPositions

from afts3_bridge import position_integrity, run_system_afts3
from afts3_bridge.position_integrity import (
    position_files,
    position_integrity_problem,
    unreadable_position_files,
)
from afts3_bridge.tests.test_paper_guard import FakeLog

STRATEGY = "afts3_trend_carry"
OTHER_STRATEGY = "classic"
STRATEGIES = "strategy_positions"
CONTRACTS = "contract_positions"
COLLECTIONS = [STRATEGIES, CONTRACTS]
MARCH = "20270300"
JUNE = "20270600"
REFUSED = "Position check refused: "
# One good key of each collection
KEYS = {STRATEGIES: "afts3_trend_carry US10", CONTRACTS: "US10#20270300"}
NEW_YORK = zoneinfo.ZoneInfo("America/New_York")
SINGAPORE = zoneinfo.ZoneInfo("Asia/Singapore")
# pysystemtrade's message for an update that is not later than the last
OLDER_THAN_THE_LAST = "Adding a position which is older than the last position!"


def utc(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.UTC)


# 19:00 on 9 December in New York, 08:00 on 10 December in Singapore: after every day()
# the tests use
NOW = utc("2026-12-10 00:00")


def day(number: int) -> datetime.datetime:
    # A fill's time, naive machine-local, as pysystemtrade stamps a position
    return datetime.datetime(2026, 12, number, 21, 30, 5)


class Clock:
    """
    The machine's clock and zone: the check reads them as the hook does, and
    pysystemtrade stamps a position with the same naive local time
    """

    def __init__(self, monkeypatch):
        self.now = NOW
        self.zone = NEW_YORK
        monkeypatch.setattr(run_system_afts3, "utc_now", lambda: self.now)
        monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: self.zone)
        local = types.SimpleNamespace(datetime=types.SimpleNamespace(now=self.local))
        monkeypatch.setattr(production_positions, "datetime", local)
        monkeypatch.setattr(historic_strategy_positions, "datetime", local)

    def local(self) -> datetime.datetime:
        return self.now.astimezone(self.zone).replace(tzinfo=None)


class StoreBlob(dataBlob):
    """
    pysystemtrade's dataBlob on a temporary Parquet store, with one fake log for itself
    and its classes. A MongoDB or IB class is recorded and refused.
    """

    def __init__(self, store: Path):
        super().__init__(parquet_store_path=str(store), log=FakeLog())
        self.refused = []
        # diagPositions asks for pysystemtrade's roll states too, which live in
        # MongoDB; the check reads none
        self.db_roll_state = object()

    def _get_specific_logger(self, class_object):
        return self.log

    def _refuse(self, name: str):
        self.refused.append(name)
        raise AssertionError("a test built %s" % name)

    def _add_mongo_class(self, class_object):
        self._refuse(class_object.__name__)

    def _add_ib_class(self, class_object):
        self._refuse(class_object.__name__)

    def _get_new_mongo_db(self):
        self._refuse("a MongoDB connection")

    def _get_new_ib_connection(self):
        self._refuse("an IB connection")


class OneOrder:
    """An order stack holding order 1, as pysystemtrade's fill code uses a stack"""

    def __init__(self, order):
        self._order = order

    def get_list_of_order_ids(self) -> list:
        return [1]

    def get_order_with_id_from_stack(self, order_id: int):
        return copy.copy(self._order)

    def change_fill_quantity_for_order(self, order_id: int, fill_qty, **kwargs):
        self._order.fill_order(fill_qty, **kwargs)


class FillHandler(stackHandlerForFills):
    """
    pysystemtrade's own fill code for one US10 order of the strategy in one contract:
    the contract's record first, then the strategy's
    """

    def __init__(self, data: StoreBlob, trade: int, contract: str):
        self._data = data
        self._log = data.log
        self._trade = trade
        self._instrument_stack = OneOrder(
            instrumentOrder(STRATEGY, "US10", trade, order_id=1, children=[1])
        )
        self._contract_stack = OneOrder(
            contractOrder(STRATEGY, "US10", contract, trade, order_id=1, parent=1)
        )

    def handle_completed_instrument_order(self, instrument_order_id: int):
        # Only archives the finished orders, in MongoDB
        pass

    def fill(self):
        self.apply_fills_to_contract_order(
            contract_order_before_fill=self.contract_stack.get_order_with_id_from_stack(
                1
            ),
            filled_qty=tradeQuantity(self._trade),
            filled_price=110.0,
            fill_datetime=NOW,
        )


class World:
    """A position store, written by pysystemtrade's classes, and the check's dataBlob"""

    def __init__(self, store: Path):
        # pysystemtrade's path resolver reads a '.' in a folder name as a separator
        assert "." not in str(store), store
        self.store = store
        self.access = ParquetAccess(str(store))
        self.writers_log = FakeLog()
        self.strategy_positions = parquetStrategyPositionData(
            self.access, log=self.writers_log
        )
        self.contract_positions = parquetContractPositionData(
            self.access, log=self.writers_log
        )
        self.data = StoreBlob(store)

    def strategy(self, *positions, instrument="US10", strategy=STRATEGY, first_day=1):
        """One update a day, as the stack handler makes them"""
        for number, position in enumerate(positions, start=first_day):
            self.strategy_positions.update_position_for_instrument_strategy_object(
                instrumentStrategy(strategy, instrument), position, date=day(number)
            )

    def contract(self, *positions, instrument="US10", contract=MARCH, first_day=1):
        for number, position in enumerate(positions, start=first_day):
            self.contract_positions.update_position_for_contract_object(
                futuresContract(instrument, contract), position, date=day(number)
            )

    def upstream_strategy_position(self, instrument="US10", strategy=STRATEGY):
        return (
            self.strategy_positions.get_current_position_for_instrument_strategy_object(
                instrumentStrategy(strategy, instrument)
            )
        )

    def upstream_contract_position(self, instrument="US10", contract=MARCH):
        return self.contract_positions.get_current_position_for_contract_object(
            futuresContract(instrument, contract)
        )

    def path(self, collection: str, key: str) -> Path:
        return self.store / collection / (key + ".parquet")

    def cut_in_half(self, collection: str, key: str) -> bytes:
        path = self.path(collection, key)
        half = path.read_bytes()[: path.stat().st_size // 2]
        path.write_bytes(half)
        return half

    def write_frame(self, collection: str, key: str, frame: pd.DataFrame):
        """A file written past pysystemtrade's position classes"""
        self.access.write_data_given_data_type_and_identifier(
            frame, data_type=collection, identifier=key
        )

    def files(self) -> dict:
        return {
            str(path.relative_to(self.store)): path.read_bytes()
            for path in sorted(self.store.rglob("*.parquet"))
        }

    def problem(self) -> str | None:
        return position_integrity_problem(self.data)


@pytest.fixture(autouse=True)
def no_connections(monkeypatch):
    attempts = []

    def blocked(self, address, *args, **kwargs):
        attempts.append(address)
        raise AssertionError("a test tried to connect to %r" % (address,))

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    yield
    # Recorded, because the check turns an exception into a refusal
    assert attempts == []


@pytest.fixture(autouse=True)
def clock(monkeypatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def world(tmp_path) -> World:
    world = World(tmp_path / "store")
    yield world
    assert world.data.refused == []


def frame(values, dates=None) -> pd.DataFrame:
    dates = (
        [day(number) for number in range(1, len(values) + 1)] if not dates else dates
    )
    return pd.DataFrame(dict(position=values), index=pd.DatetimeIndex(dates))


def assert_refused(problem, *fragments: str) -> str:
    assert problem is not None
    assert problem.startswith(REFUSED), problem
    for fragment in fragments:
        assert fragment in problem, (fragment, problem)
    return problem


# --- stores that pass ------------------------------------------------------------


def test_no_position_files_passes(world):
    # The first cycle: no position was ever recorded, and the folders do not exist
    assert not world.store.exists()

    assert position_files(world.data) == []
    assert unreadable_position_files(world.data) == []
    assert world.problem() is None


def test_agreeing_positions_pass(world):
    # Two strategies and two contracts of one instrument, a short position, and the
    # float pysystemtrade records when it adds a first fill to 0.0
    world.strategy(1, 2, 3)
    world.strategy(1, strategy=OTHER_STRATEGY)
    world.contract(1.0, 3.0)
    world.contract(1.0, contract=JUNE)
    world.strategy(-2, instrument="GAS_US")
    world.contract(-2.0, instrument="GAS_US")
    before = world.files()
    assert len(before) == 6

    assert position_files(world.data) == [
        "afts3_trend_carry GAS_US in strategy_positions",
        "afts3_trend_carry US10 in strategy_positions",
        "classic US10 in strategy_positions",
        "GAS_US#20270300 in contract_positions",
        "US10#20270300 in contract_positions",
        "US10#20270600 in contract_positions",
    ]
    assert unreadable_position_files(world.data) == []
    assert world.problem() is None

    # It only reads: the files are as they were, and it bound the two position classes
    assert world.files() == before
    assert world.data._attr_list == ["db_strategy_position", "db_contract_position"]
    assert world.data.log.messages == []


def test_closed_positions_pass(world):
    # pysystemtrade keeps a last row of 0 for a closed instrument and a rolled contract
    world.strategy(2, 0, instrument="GAS_US")
    world.contract(2, 0, instrument="GAS_US")
    world.strategy(3)
    world.contract(3, 0)
    world.contract(3, contract=JUNE, first_day=2)

    assert world.problem() is None


@pytest.mark.parametrize("collection", COLLECTIONS)
@pytest.mark.parametrize(
    "history",
    [
        frame([1.0, np.nan, 2.0]),
        frame([1.5, 2.0]),
        frame([1.0, 1.0, 2.0], dates=[day(2), day(1), day(3)]),
        frame([1.0, 1.0, 2.0], dates=[day(1), day(1), day(2)]),
    ],
    ids=["nan", "fraction", "unsorted", "duplicate_date"],
)
def test_an_odd_row_before_the_last_one_passes(world, collection, history):
    # pysystemtrade trades on the last row only, so the history above it cannot be
    # misread as today's position
    world.strategy(2)
    world.contract(2)
    world.write_frame(collection, KEYS[collection], history)

    assert world.problem() is None


@pytest.mark.parametrize("zone", [NEW_YORK, SINGAPORE], ids=str)
def test_a_last_row_dated_now_passes(world, clock, zone):
    clock.zone = zone
    last = frame([1, 2], dates=[day(1), clock.local()])
    for collection, key in KEYS.items():
        world.write_frame(collection, key, last)

    assert world.problem() is None


def test_a_fill_recorded_while_the_files_are_read_passes(world, clock, monkeypatch):
    # Each file gets a row stamped a second after the last look at the clock, as a
    # stack handler that is still running may write one
    world.strategy(2)
    world.contract(2)
    read = ParquetAccess.read_data_given_data_type_and_identifier

    def filled_then_read(self, data_type, identifier):
        clock.now += datetime.timedelta(seconds=1)
        world.write_frame(
            data_type, identifier, frame([2, 3], dates=[day(1), clock.local()])
        )
        return read(self, data_type, identifier)

    monkeypatch.setattr(
        ParquetAccess, "read_data_given_data_type_and_identifier", filled_then_read
    )

    assert unreadable_position_files(world.data) == []


@pytest.mark.parametrize("collection", COLLECTIONS)
def test_other_files_in_the_folder_are_ignored(world, collection):
    # As pysystemtrade ignores them; the Finder leaves a .DS_Store in a folder it opened
    world.strategy(2)
    world.contract(2)
    for name in [".DS_Store", "notes.txt"]:
        (world.store / collection / name).write_bytes(b"not a position")

    assert world.problem() is None


# --- files that cannot be read ---------------------------------------------------


def test_truncated_strategy_position_is_refused(world):
    world.strategy(*range(1, 8))
    world.contract(*range(1, 8))
    assert world.upstream_strategy_position() == 7
    assert world.problem() is None

    half = world.cut_in_half(STRATEGIES, "afts3_trend_carry US10")
    # What pysystemtrade trades on: no error, a position of 0. If this fails, upstream
    # no longer swallows the error (parity log PST-019)
    assert world.upstream_strategy_position() == 0

    problem = assert_refused(
        world.problem(),
        "afts3_trend_carry US10 in strategy_positions could not be read (ArrowInvalid: ",
        "Run no further step of the cycle",
        # STOP runs pysystemtrade's clean-up, which records fills: over a damaged file
        "If run_stack_handler is running, set it to Pause, not STOP",
        "Keep every position file as it is",
        "compare the positions with the Gateway's and ask",
        "step 9 of the AFTS3 runbook docs/runbooks/pst-daily-cycle.md",
    )
    assert "US10#" not in problem
    assert len(unreadable_position_files(world.data)) == 1
    # The damaged file is the evidence: the check leaves it alone
    assert world.path(STRATEGIES, KEYS[STRATEGIES]).read_bytes() == half


def test_truncated_contract_position_is_refused(world):
    world.strategy(7)
    world.contract(7)
    world.cut_in_half(CONTRACTS, "US10#20270300")
    assert world.upstream_contract_position() == 0

    problem = assert_refused(
        world.problem(), "US10#20270300 in contract_positions could not be read"
    )
    assert "afts3_trend_carry" not in problem


def test_both_files_of_an_instrument_damaged_are_refused(world):
    # 0 on both sides: the comparison of strategies and contracts sees no break
    world.strategy(7)
    world.contract(7)
    for collection in COLLECTIONS:
        world.cut_in_half(collection, KEYS[collection])
    assert (
        diagPositions(
            world.data
        ).get_list_of_breaks_between_contract_and_strategy_positions()
        == []
    )

    assert_refused(world.problem(), *KEYS.values())
    assert len(unreadable_position_files(world.data)) == 2


def test_damaged_file_of_an_untraded_instrument_is_refused(world):
    # Closed long ago, so a wrong 0 is the right 0; the store is damaged all the same
    world.strategy(2)
    world.contract(2)
    world.strategy(1, 0, instrument="GAS_US", strategy=OTHER_STRATEGY)
    world.contract(1, 0, instrument="GAS_US")
    world.cut_in_half(STRATEGIES, "classic GAS_US")

    problem = assert_refused(world.problem(), "classic GAS_US in strategy_positions")
    assert "US10" not in problem


@pytest.mark.parametrize("collection", COLLECTIONS)
def test_an_empty_file_is_refused(world, collection):
    world.strategy(2)
    world.contract(2)
    world.path(collection, KEYS[collection]).write_bytes(b"")

    assert_refused(
        world.problem(),
        "%s in %s could not be read" % (KEYS[collection], collection),
    )


def test_a_refusal_is_one_line(world):
    # One wrong byte in the page header: pyarrow's message has several lines, and the
    # runbook reads the log with grep
    world.strategy(2)
    world.contract(2)
    path = world.path(STRATEGIES, KEYS[STRATEGIES])
    damaged = bytearray(path.read_bytes())
    damaged[4] ^= 0xFF
    path.write_bytes(damaged)
    with pytest.raises(OSError, match="\n"):
        pd.read_parquet(path)

    problem = assert_refused(world.problem(), KEYS[STRATEGIES], "Run no further step")
    assert len(problem.splitlines()) == 1


@pytest.mark.parametrize("collection", COLLECTIONS)
def test_a_file_without_rows_is_refused(world, collection):
    # pysystemtrade deletes the file with its last row, so it never writes one
    world.strategy(0)
    world.contract(0)
    world.write_frame(collection, KEYS[collection], frame([]).astype("int64"))

    assert_refused(
        world.problem(), "%s in %s has no rows" % (KEYS[collection], collection)
    )


# --- files that pysystemtrade would misread --------------------------------------


@pytest.mark.parametrize("collection", COLLECTIONS)
@pytest.mark.parametrize(
    "values, shown",
    [
        ([1.0, np.nan], "nan (float64)"),
        ([1.0, np.inf], "inf (float64)"),
        ([1.0, -np.inf], "-inf (float64)"),
        (pd.array([1, pd.NA], dtype="Int64"), "<NA> (NAType)"),
        ([1.0, 2.5], "2.5 (float64)"),
        (["1", "4"], "4 (str)"),
        ([False, True], "True (bool)"),
        # Read back as Python's bool, which is an int
        (pd.array([False, True], dtype="bool[pyarrow]"), "True (bool)"),
    ],
    ids=["nan", "inf", "minus_inf", "NA", "fraction", "text", "bool", "python_bool"],
)
def test_a_last_value_that_is_no_whole_number_is_refused(
    world, collection, values, shown
):
    world.write_frame(collection, KEYS[collection], frame(values))

    [line] = unreadable_position_files(world.data)
    assert line == "%s in %s ends in %s, not a whole number of contracts" % (
        KEYS[collection],
        collection,
        shown,
    )
    assert_refused(world.problem(), line)


TWO_DAYS = pd.DatetimeIndex([day(1), day(2)])


@pytest.mark.parametrize("collection", COLLECTIONS)
@pytest.mark.parametrize(
    "columns",
    [
        pd.DataFrame(dict(price=[110.0, 111.0], position=[2, 2]), index=TWO_DAYS),
        pd.DataFrame(dict(position=[2, 2], average=[2, 2]), index=TWO_DAYS),
        pd.DataFrame(index=TWO_DAYS),
        pd.DataFrame(dict(price=[2, 2]), index=TWO_DAYS),
    ],
    ids=["another_first", "another_second", "none", "another_name"],
)
def test_other_columns_than_position_are_refused(world, collection, columns):
    # pysystemtrade reads the first column, whatever it holds, and writes only one
    world.write_frame(collection, KEYS[collection], columns)

    [line] = unreadable_position_files(world.data)
    assert line == "%s in %s has the columns %s, not only 'position'" % (
        KEYS[collection],
        collection,
        list(columns.columns),
    )
    assert_refused(world.problem(), line)


@pytest.mark.parametrize("collection", COLLECTIONS)
@pytest.mark.parametrize(
    "positions",
    [
        frame([1, 2], dates=[day(2), day(1)]),
        frame([1, 2, 3], dates=[day(3), day(1), day(2)]),
        frame([1, 2], dates=[day(1), day(1)]),
        frame([1, 2], dates=[day(1), None]),
        frame([1], dates=[None]),
        pd.DataFrame(dict(position=[1, 2])),
    ],
    ids=["older", "older_than_one", "same", "no_date", "one_row_no_date", "no_dates"],
)
def test_a_last_row_that_is_not_the_latest_is_refused(world, collection, positions):
    # pysystemtrade takes the last row, not the latest date
    world.write_frame(collection, KEYS[collection], positions)

    [line] = unreadable_position_files(world.data)
    assert line == "%s in %s has a last row not dated after all the others" % (
        KEYS[collection],
        collection,
    )
    assert_refused(world.problem(), line)


@pytest.mark.parametrize("zone", [NEW_YORK, SINGAPORE], ids=str)
@pytest.mark.parametrize("collection", COLLECTIONS)
@pytest.mark.parametrize("position", [2, 0], ids=["open", "closed"])
def test_a_last_row_dated_after_now_is_refused(
    world, clock, collection, zone, position
):
    # pysystemtrade refuses an update that is not later than the last row, so a fill
    # before that time would be lost: for a closed position, the one that opens it
    clock.zone = zone
    last = clock.local() + datetime.timedelta(minutes=1)
    world.write_frame(
        collection, KEYS[collection], frame([1, position], dates=[day(1), last])
    )

    [line] = unreadable_position_files(world.data)
    assert line == (
        "%s in %s has a last row dated %s, after the time now %s in the stamp zone, so "
        "a fill before then cannot be recorded"
        % (KEYS[collection], collection, last, clock.local())
    )
    assert_refused(world.problem(), line)


@pytest.mark.parametrize("collection", COLLECTIONS)
def test_a_last_row_dated_in_a_time_zone_is_refused(world, collection):
    # pysystemtrade cannot compare its next, naive stamp with it, so no fill is recorded
    dated = frame([1, 2])
    dated.index = dated.index.tz_localize("UTC")
    world.write_frame(collection, KEYS[collection], dated)

    [line] = unreadable_position_files(world.data)
    assert line == (
        "%s in %s has a last row dated in a time zone (UTC), so the next fill cannot be "
        "recorded" % (KEYS[collection], collection)
    )
    assert_refused(world.problem(), line)

    if collection == STRATEGIES:
        world.strategy(3, first_day=5)
        assert world.upstream_strategy_position() == 2


@pytest.mark.parametrize(
    "collection, key",
    [
        # pysystemtrade lists a file under its name up to the first dot
        (STRATEGIES, "afts3.trend US10"),
        (STRATEGIES, "afts3_trend_carry US10.old"),
        (STRATEGIES, ".afts3 US10"),
        (CONTRACTS, "US.10#20270300"),
        # and makes the file's name again from the strategy, instrument and contract
        (STRATEGIES, "US10"),
        (STRATEGIES, "afts3 trend US10"),
        (CONTRACTS, "US10"),
        (CONTRACTS, "US10#202703"),
        (CONTRACTS, "US10#March"),
    ],
    ids=repr,
)
def test_a_file_name_pysystemtrade_does_not_read_back_is_refused(
    world, collection, key
):
    # A whole file holding a position pysystemtrade never sees, beside good ones
    world.strategy(2)
    world.contract(2)
    world.write_frame(collection, key, frame([3]))

    [line] = unreadable_position_files(world.data)
    assert line == (
        "%s in %s is not a name pysystemtrade reads back as this file"
        % (key, collection)
    )
    assert_refused(world.problem(), line)


@pytest.mark.parametrize("collection", COLLECTIONS)
def test_a_folder_that_cannot_be_listed_is_refused(world, collection):
    # pysystemtrade's glob finds no file in it, and so no position
    world.strategy(2)
    world.contract(2)
    folder = world.store / collection
    folder.chmod(0o000)
    try:
        assert world.access.get_all_identifiers_with_data_type(collection) == []
        problem = world.problem()
    finally:
        folder.chmod(0o755)

    assert_refused(problem, "could not check the positions (PermissionError: ")


# --- positions that disagree -----------------------------------------------------


def test_strategy_and_contract_positions_disagree(world):
    world.strategy(1)
    world.contract(1)
    world.contract(3, contract=JUNE)
    world.strategy(2, instrument="GAS_US")
    world.contract(2, instrument="GAS_US")

    assert unreadable_position_files(world.data) == []
    problem = assert_refused(
        world.problem(),
        "strategy and contract positions disagree: US10 (strategies 1, contracts 4). ",
        "Run no further step",
    )
    assert "GAS_US" not in problem


def test_every_instrument_that_disagrees_is_named(world):
    for instrument in ["US10", "GAS_US", "SP500_micro"]:
        world.strategy(1, instrument=instrument)
        world.contract(-1, instrument=instrument)

    assert_refused(
        world.problem(),
        "GAS_US (strategies 1, contracts -1), SP500_micro (strategies 1, contracts "
        "-1), US10 (strategies 1, contracts -1). ",
    )


# The hour New York repeats on 1 November 2026: 01:50, then 01:20 half an hour later
FIRST_PASS = utc("2026-11-01 05:50")
SECOND_PASS = utc("2026-11-01 06:20")


def test_an_update_dropped_for_the_strategy_only_is_caught(world, clock):
    clock.now = FIRST_PASS
    FillHandler(world.data, 1, MARCH).fill()
    assert world.problem() is None

    # A fill of 3 of a contract without a record of its own in the repeated hour:
    # recorded for the contract, dropped for the strategy
    clock.now = SECOND_PASS
    FillHandler(world.data, 3, JUNE).fill()
    # If this fails, upstream no longer swallows the failed update (parity log PST-020)
    assert world.upstream_strategy_position() == 1
    assert world.upstream_contract_position(contract=JUNE) == 3
    assert world.data.log.criticals()[0] == OLDER_THAN_THE_LAST

    clock.now = NOW
    assert_refused(world.problem(), "US10 (strategies 1, contracts 4). ")


def test_a_fill_missing_from_both_records_passes_until_the_strategy_has_it(
    world, clock
):
    # The limit of this check, and the ordinary case of PST-020: the contract's record
    # is updated first and raises, so the fill of a contract that was filled in the first
    # pass of the hour reaches neither record. Only the Gateway's positions show it
    clock.now = FIRST_PASS
    FillHandler(world.data, 1, MARCH).fill()
    clock.now = SECOND_PASS
    handler = FillHandler(world.data, 3, MARCH)
    with pytest.raises(Exception, match=OLDER_THAN_THE_LAST):
        handler.fill()

    # Four contracts are held. If this fails, upstream records the fill
    assert world.upstream_strategy_position() == 1
    assert world.upstream_contract_position() == 1
    # While the repeated hour lasts, the last rows are dated after the time now
    assert_refused(world.problem(), "after the time now 2026-11-01 01:20:00")
    clock.now = NOW
    assert world.problem() is None

    # The handler started again later records the fill for the strategy only
    handler.pass_fills_from_contract_up_to_instrument()
    assert_refused(world.problem(), "US10 (strategies 4, contracts 1). ")


def test_a_fill_missing_from_both_records_for_good_passes(world, clock):
    # As above, but the handler is started again inside the repeated hour: the
    # strategy's update is dropped, and no later run tries it again
    clock.now = FIRST_PASS
    FillHandler(world.data, 1, MARCH).fill()
    clock.now = SECOND_PASS
    handler = FillHandler(world.data, 3, MARCH)
    with pytest.raises(Exception, match=OLDER_THAN_THE_LAST):
        handler.fill()
    handler.pass_fills_from_contract_up_to_instrument()

    clock.now = NOW
    handler.pass_fills_from_contract_up_to_instrument()
    assert world.upstream_strategy_position() == 1
    assert world.upstream_contract_position() == 1
    assert world.problem() is None


@pytest.mark.parametrize(
    "missing, sums",
    [
        (STRATEGIES, "US10 (strategies 0, contracts 2)"),
        (CONTRACTS, "US10 (strategies 2, contracts 0)"),
    ],
)
def test_a_missing_file_is_a_disagreement(world, missing, sums):
    world.strategy(2)
    world.contract(2)
    world.path(missing, KEYS[missing]).unlink()

    assert_refused(world.problem(), sums)


def test_positions_are_compared_only_when_every_file_is_good(world, monkeypatch):
    # pysystemtrade's sums count a damaged file as 0, so they would name a wrong cause
    world.strategy(7)
    world.contract(7)
    world.cut_in_half(STRATEGIES, KEYS[STRATEGIES])

    def compared(data):
        raise AssertionError("the positions were compared")

    monkeypatch.setattr(position_integrity, "diagPositions", compared)

    problem = assert_refused(world.problem(), KEYS[STRATEGIES])
    assert "disagree" not in problem
    assert "compared" not in problem


# --- a check that cannot run -----------------------------------------------------


def test_an_error_while_listing_the_files_refuses(world, monkeypatch):
    def no_store(self):
        raise Exception("Need to define parquet_store in config to use parquet")

    monkeypatch.setattr(StoreBlob, "parquet_root_directory", property(no_store))

    assert_refused(
        world.problem(),
        "could not check the positions (Exception: Need to define parquet_store in "
        "config to use parquet). ",
        "Run no further step",
    )


def test_a_clock_that_cannot_be_read_refuses(world, monkeypatch):
    world.strategy(2)
    world.contract(2)

    def no_clock():
        raise OSError("no clock")

    monkeypatch.setattr(run_system_afts3, "utc_now", no_clock)

    assert_refused(
        world.problem(), "could not check the positions (OSError: no clock). "
    )


def test_an_error_while_comparing_the_positions_refuses(world, monkeypatch):
    world.strategy(2)
    world.contract(2)

    def broken(data):
        raise RuntimeError("bug in the comparison")

    monkeypatch.setattr(position_integrity, "diagPositions", broken)

    assert_refused(
        world.problem(),
        "could not check the positions (RuntimeError: bug in the comparison). ",
    )


def test_the_store_blob_refuses_mongodb(tmp_path):
    # The guard of this file's own fixture: without it diagPositions would bind
    # pysystemtrade's roll states to the MongoDB on this machine
    data = StoreBlob(tmp_path / "store")
    del data.db_roll_state
    with pytest.raises(AssertionError, match="a test built mongoRollStateData"):
        diagPositions(data)
    assert data.refused == [mongoRollStateData.__name__]
