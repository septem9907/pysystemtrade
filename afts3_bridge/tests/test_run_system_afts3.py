"""
Characterisation tests for the AFTS3 run_systems hook and its report (FR-I10).

No test connects to IB or MongoDB and none starts AFTS3: subprocess.run is replaced by
a fake AFTS3 that writes the targets file, and the production data layers the hook
uses (capital, currency, prices, contracts, optimal positions) and the paper-account
guard are fakes in the hook's module. pysystemtrade's own bufferedOptimalPositions,
instrumentStrategy, futuresAdjustedPrices, backtest-directory functions and report
types are used as they are, so an upstream change to them shows up here.
"""

import datetime
import hashlib
import inspect
import json
import subprocess
import zoneinfo
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from syscore.exceptions import missingData
from syscore.fileutils import get_resolved_pathname
from syscore.objects import resolve_function
from syscore.pandas.frequency import resample_prices_to_business_day_index
from sysdata.config.configdata import Config
from sysobjects.adjusted_prices import futuresAdjustedPrices
from sysobjects.production.optimal_positions import bufferedOptimalPositions
from sysobjects.production.tradeable_object import instrumentStrategy
from sysproduction.data import backtest as pst_backtest
from sysproduction.reporting.reporting_functions import body_text, header, table

from afts3_bridge import paper_guard, report, run_system_afts3
from afts3_bridge.paper_guard import PaperAccountError
from afts3_bridge.report import afts3_report_items, report_afts3
from afts3_bridge.run_system_afts3 import latest_price_date, runSystemAFTS3
from afts3_bridge.targets import (
    AFTS3TargetsError,
    TARGETS_SCHEMA,
    audit_file_name,
    targets_command,
    validate_targets_for_strategy,
)

STRATEGY = "afts3_trend_carry"
CONFIG = "examples/configs/pst_paper_trend_carry.yaml"
INSTRUMENTS = ["GAS_US", "SP500_micro", "US10"]
PRICE_DATE = "2026-12-04"  # a Friday
CAPITAL = 250000.0
CREATED_UTC = "2026-12-04T22:35:12Z"
# The hook's clock in every test unless it sets world.now: when AFTS3 wrote the file,
# Friday 17:35 in New York, after the session's 17:00 cutoff. With the stamp zone New
# York, the expected stamp date is PRICE_DATE
NOW_UTC = datetime.datetime(2026, 12, 4, 22, 35, 12, tzinfo=datetime.timezone.utc)
NEW_YORK = zoneinfo.ZoneInfo("America/New_York")
SINGAPORE = zoneinfo.ZoneInfo("Asia/Singapore")
AUDIT_NAME = "20261204_223512_afts3_targets.json"
PARTIAL_NAME = "20261204_223512_afts3_targets.partial.json"
STORE = "/path/to/parquet"
# Replaced by the fake AFTS3 with the SHA-256 of the config file it is given
CONFIG_SHA256_OF_THE_FILE = "<sha256 of the config file>"
# Placeholder id in IB's paper form; not a real account
PAPER = "DU0000001"
NOTICE = (
    "Derived from pysystemtrade (https://github.com/pst-group/pysystemtrade), "
    "GPL-3.0. Modified by septem9907 for AFTS3."
)
PRICED_CONTRACTS = dict(GAS_US="20270200", SP500_micro="20261200", US10="20270300")
EXAMPLES = Path(run_system_afts3.__file__).parent / "examples"
FRESHNESS_KEYS = (
    "price_date_timezone",
    "price_date_cutoff",
    "max_price_age_business_days",
)


def targets_doc() -> dict:
    """What 'afts3 pst positions' writes (schema afts3.targets/1, spec S6.5)"""
    return {
        "schema": TARGETS_SCHEMA,
        "strategy_config": CONFIG,
        "config_sha256": CONFIG_SHA256_OF_THE_FILE,
        "afts3_commit": "a" * 40,
        "pysystemtrade_commit": "e70f2c886ed9470f1f076f4021ae2bb7d66b7c31",
        "created_utc": CREATED_UTC,
        "capital": CAPITAL,
        "base_currency": "USD",
        "instruments": {
            "GAS_US": dict(
                price_date=PRICE_DATE, price=3.21, optimal=0.4, lower=0.0, upper=1.0
            ),
            "SP500_micro": dict(
                price_date=PRICE_DATE, price=6050.25, optimal=3.4, lower=3.0, upper=4.0
            ),
            "US10": dict(
                price_date=PRICE_DATE, price=110.5, optimal=-2.6, lower=-3.0, upper=-2.0
            ),
        },
    }


def adjusted_prices(stamps_and_prices: dict) -> futuresAdjustedPrices:
    series = pd.Series(
        list(stamps_and_prices.values()),
        index=pd.DatetimeIndex(list(stamps_and_prices.keys())),
        dtype="float64",
    )
    return futuresAdjustedPrices(series)


def prices_ending(date: str, last_price: float = 101.0) -> futuresAdjustedPrices:
    # An evening stamp two days before and one on the last day
    earlier = datetime.date.fromisoformat(date) - datetime.timedelta(days=2)
    return adjusted_prices(
        {"%s 21:00" % earlier.isoformat(): 100.0, "%s 21:00" % date: last_price}
    )


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FakeLog:
    def __init__(self):
        self.messages = []

    def _record(self, level, msg, *args, **kwargs):
        self.messages.append((level, msg % args if args else msg, kwargs))

    def debug(self, msg, *args, **kwargs):
        self._record("debug", msg, *args, **kwargs)

    def info(self, msg, *args, **kwargs):
        self._record("info", msg, *args, **kwargs)

    def warning(self, msg, *args, **kwargs):
        self._record("warning", msg, *args, **kwargs)

    def error(self, msg, *args, **kwargs):
        self._record("error", msg, *args, **kwargs)

    def critical(self, msg, *args, **kwargs):
        self._record("critical", msg, *args, **kwargs)

    def criticals(self):
        return [msg for level, msg, _ in self.messages if level == "critical"]

    def of_level(self, level):
        return [msg for msg_level, msg, _ in self.messages if msg_level == level]


class FakeIB:
    """The part of ib_async.IB the paper-account guard reads"""

    def __init__(self, accounts):
        self._accounts = list(accounts)

    def managedAccounts(self):
        return list(self._accounts)


class FakeConnection:
    """Stands in for sysbrokers.IB.ib_connection.connectionIB"""

    def __init__(self, ib):
        self.ib = ib


class FakeData:
    """The parts of dataBlob the hook reads, plus the state behind the fake layers"""

    def __init__(self):
        self.log = FakeLog()
        self.config = Config(dict(broker_account=PAPER))
        self.managed_accounts = [PAPER]
        self.parquet_root_directory = STORE
        self.capital = CAPITAL
        self.base_currency = "USD"
        # pysystemtrade's latest adjusted price is the one in the targets file
        self.adjusted_prices = {
            code: prices_ending(PRICE_DATE, target["price"])
            for code, target in targets_doc()["instruments"].items()
        }
        self.priced_contracts = dict(PRICED_CONTRACTS)
        self.preexisting_bands = []
        self.optimal_lookup_error = None
        self.written = []
        self.write_error_after = None
        self.audit_path = None
        self.audit_present_at_write = []
        self.calls = []
        self.closed = 0
        self.close_error = None

    @property
    def ib_conn(self):
        return FakeConnection(FakeIB(self.managed_accounts))

    def close(self):
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


class FakeCapital:
    def __init__(self, data):
        self.data = data

    def get_current_capital_for_strategy(self, strategy_name: str) -> float:
        self.data.calls.append("capital")
        if self.data.capital is None:
            raise missingData("no capital for %s" % strategy_name)
        return self.data.capital


class FakeCurrency:
    def __init__(self, data):
        self.data = data

    def get_base_currency(self) -> str:
        return self.data.base_currency


class FakePrices:
    def __init__(self, data):
        self.data = data

    def get_adjusted_prices(self, instrument_code: str) -> futuresAdjustedPrices:
        # pysystemtrade's graceful fail for a missing instrument is an empty series
        return self.data.adjusted_prices.get(
            instrument_code, futuresAdjustedPrices.create_empty()
        )


class FakeContracts:
    def __init__(self, data):
        self.data = data

    def get_priced_contract_id(self, instrument_code: str) -> str:
        contract = self.data.priced_contracts[instrument_code]
        if isinstance(contract, Exception):
            raise contract
        return contract


class FakeOptimalPositions:
    def __init__(self, data):
        self.data = data

    def get_list_of_instruments_for_strategy_with_optimal_position(
        self, strategy_name: str, raw_positions=False
    ) -> list:
        # Every instrument with an entry, as the order generator lists them
        if self.data.optimal_lookup_error is not None:
            raise self.data.optimal_lookup_error
        held = set(self.data.preexisting_bands)
        held.update(
            instrument_strategy.instrument_code
            for instrument_strategy, _ in self.data.written
            if instrument_strategy.strategy_name == strategy_name
        )
        return sorted(held)

    def update_optimal_position_for_instrument_strategy(
        self, instrument_strategy, position_entry, raw_positions=False
    ):
        data = self.data
        data.calls.append("write")
        data.audit_present_at_write.append(data.audit_path.exists())
        if data.write_error_after is not None:
            if len(data.written) >= data.write_error_after:
                raise OSError("disk full")
        data.written.append((instrument_strategy, position_entry))


def fake_guard(refuse: bool = False):
    def require_paper_account(data):
        data.calls.append("guard")
        if refuse:
            # The real guard logs its refusal as critical before raising
            message = "Paper-account guard refused: test refusal"
            data.log.critical(message)
            raise PaperAccountError(message)

    return require_paper_account


class FakeAFTS3:
    """Stands in for subprocess.run: writes the targets file to --out"""

    def __init__(self, data, doc, returncode=0, stderr="", raises=None):
        self.data = data
        self.doc = doc
        self.returncode = returncode
        self.stderr = stderr
        self.raises = raises
        self.calls = []
        self.written_doc = None

    def __call__(self, args, **kwargs):
        self.data.calls.append("afts3")
        self.calls.append((list(args), kwargs))
        if self.raises is not None:
            raise self.raises
        if self.returncode == 0 and self.doc is not None:
            out = Path(args[args.index("--out") + 1])
            if isinstance(self.doc, str):
                out.write_text(self.doc)
            else:
                doc = json.loads(json.dumps(self.doc))
                if doc.get("config_sha256") == CONFIG_SHA256_OF_THE_FILE:
                    # As AFTS3 does: the config path is relative to its checkout
                    doc["config_sha256"] = sha256_of(Path(kwargs["cwd"], args[7]))
                self.written_doc = doc
                out.write_text(json.dumps(doc))
        return subprocess.CompletedProcess(
            args, self.returncode, stdout="", stderr=self.stderr
        )


class World:
    def __init__(self, data, afts3, afts3_root, backtests):
        self.data = data
        self.afts3 = afts3
        self.afts3_root = afts3_root
        self.backtests = backtests
        self.now = NOW_UTC
        self.stamp_zone = NEW_YORK

    @property
    def stamp_zone(self):
        return self._stamp_zone

    @stamp_zone.setter
    def stamp_zone(self, zone):
        # Set up as on a machine whose processes all run in the zone price_stamp_timezone
        # names; a test of a mismatch sets the config's value after the zone
        self._stamp_zone = zone
        self.data.config.price_stamp_timezone = getattr(zone, "key", None)

    @property
    def strategy_directory(self) -> Path:
        return self.backtests / STRATEGY

    def hook(self, **kwargs) -> runSystemAFTS3:
        return runSystemAFTS3(
            self.data,
            STRATEGY,
            afts3_config_filename=CONFIG,
            afts3_root=str(self.afts3_root),
            **kwargs,
        )

    def set_doc(self, doc):
        self.afts3.doc = doc


def write_afts3_config(afts3_root: Path, instruments):
    path = afts3_root / CONFIG
    path.parent.mkdir(parents=True, exist_ok=True)
    config = dict(
        name="pst_paper_trend_carry",
        capital=1_000_000,
        instruments={
            code: dict(weight=round(1 / len(instruments), 4)) for code in instruments
        },
    )
    path.write_text(yaml.safe_dump(config))


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    afts3_root = tmp_path / "afts3"
    write_afts3_config(afts3_root, INSTRUMENTS)

    # pysystemtrade's own backtest-directory functions, rooted in tmp_path
    backtests = tmp_path / "backtests"
    backtests.mkdir()
    monkeypatch.setattr(
        pst_backtest, "get_directory_store_backtests", lambda: backtests
    )

    data = FakeData()
    data.audit_path = backtests / STRATEGY / AUDIT_NAME
    monkeypatch.setattr(run_system_afts3, "dataCapital", FakeCapital)
    monkeypatch.setattr(run_system_afts3, "dataCurrency", FakeCurrency)
    monkeypatch.setattr(run_system_afts3, "diagPrices", FakePrices)
    monkeypatch.setattr(run_system_afts3, "dataContracts", FakeContracts)
    monkeypatch.setattr(run_system_afts3, "dataOptimalPositions", FakeOptimalPositions)
    monkeypatch.setattr(run_system_afts3, "require_paper_account", fake_guard())

    afts3 = FakeAFTS3(data, targets_doc())
    monkeypatch.setattr(subprocess, "run", afts3)

    world = World(data, afts3, afts3_root, backtests)
    # The freshness check's clock and the zone of pysystemtrade's stamps (the
    # machine's); a test changes them by setting world.now and world.stamp_zone
    monkeypatch.setattr(run_system_afts3, "utc_now", lambda: world.now)
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: world.stamp_zone)

    return world


def assert_nothing_written(world: World):
    assert world.data.written == []
    assert "write" not in world.data.calls
    assert not world.strategy_directory.exists() or not any(
        world.strategy_directory.iterdir()
    )


def assert_refused(world: World, error_type, *fragments: str, **hook_kwargs) -> str:
    with pytest.raises(error_type) as excinfo:
        world.hook(**hook_kwargs).run_backtest()
    criticals = world.data.log.criticals()
    assert len(criticals) == 1, criticals
    for fragment in fragments:
        assert fragment in criticals[0]
    assert_nothing_written(world)
    return criticals[0]


def test_targets_command():
    assert targets_command(
        "/path/to/afts3", CONFIG, STORE, 250000.0, "/tmp/out/targets.json"
    ) == [
        "uv",
        "run",
        "--project",
        "/path/to/afts3",
        "afts3",
        "pst",
        "positions",
        CONFIG,
        "--store",
        STORE,
        "--capital",
        "250000.0",
        "--out",
        "/tmp/out/targets.json",
    ]
    # numpy 2's repr would give 'np.float64(250000.0)'
    command = targets_command("/a", CONFIG, STORE, np.float64(250000.0), "/o.json")
    assert command[command.index("--capital") + 1] == "250000.0"


def test_hook_writes_buffered_positions(world):
    before = datetime.datetime.now()
    assert world.hook().run_backtest() is None
    after = datetime.datetime.now()

    doc = targets_doc()
    assert [s.instrument_code for s, _ in world.data.written] == INSTRUMENTS
    for instrument_strategy, entry in world.data.written:
        code = instrument_strategy.instrument_code
        assert instrument_strategy == instrumentStrategy(
            strategy_name=STRATEGY, instrument_code=code
        )
        assert type(entry) is bufferedOptimalPositions
        target = doc["instruments"][code]
        assert entry.lower_position == target["lower"]
        assert entry.upper_position == target["upper"]
        assert entry.reference_price == target["price"]
        assert entry.reference_contract == PRICED_CONTRACTS[code]
        assert before <= entry.date <= after

    assert world.data.calls == ["guard", "capital", "afts3", "write", "write", "write"]
    assert world.data.log.criticals() == []

    # The audit copy is in place before the first position is written
    assert world.data.audit_present_at_write == [True, True, True]
    assert sorted(p.name for p in world.strategy_directory.iterdir()) == [AUDIT_NAME]
    kept = json.loads((world.strategy_directory / AUDIT_NAME).read_text())
    assert kept == world.afts3.written_doc
    assert kept["config_sha256"] == sha256_of(world.afts3_root / CONFIG)

    # No sticky instrument_code: the per-instrument attribute lasts one message
    tagged = [
        kwargs
        for _, _, kwargs in world.data.log.messages
        if "instrument_code" in kwargs
    ]
    assert len(tagged) == 3
    assert all(kwargs.get("method") == "temp" for kwargs in tagged)

    # The hook's own dataBlob is closed after the run
    assert world.data.closed == 1


@pytest.mark.parametrize("pst_latest", ["2026-12-07", "2026-12-03"])
def test_hook_refuses_stale_targets(world, pst_latest):
    # pysystemtrade's latest US10 price is on another day than the one AFTS3 used
    world.data.adjusted_prices["US10"] = prices_ending(pst_latest, 110.5)
    assert_refused(world, AFTS3TargetsError, "US10", PRICE_DATE, pst_latest)


def test_hook_accepts_a_weekend_stamp_as_friday(world):
    # pysystemtrade's daily prices put a Sunday-evening stamp in Friday's bin
    world.data.adjusted_prices["GAS_US"] = adjusted_prices(
        {"2026-12-03 21:00": 3.1, "2026-12-04 21:00": 3.2, "2026-12-06 23:00": 3.21}
    )
    world.hook().run_backtest()
    assert len(world.data.written) == 3


@pytest.mark.parametrize(
    "case",
    ["file_lacks_one", "file_has_extra", "config_has_extra"],
)
def test_hook_refuses_instrument_mismatch(world, case):
    doc = targets_doc()
    if case == "file_lacks_one":
        del doc["instruments"]["GAS_US"]
        fragment = "GAS_US"
    elif case == "file_has_extra":
        doc["instruments"]["EUROSTX"] = dict(doc["instruments"]["US10"])
        fragment = "EUROSTX"
    else:
        write_afts3_config(world.afts3_root, INSTRUMENTS + ["CORN"])
        world.data.adjusted_prices["CORN"] = prices_ending(PRICE_DATE)
        world.data.priced_contracts["CORN"] = "20270300"
        fragment = "CORN"
    world.set_doc(doc)
    assert_refused(world, AFTS3TargetsError, fragment)


def test_hook_refuses_non_usd_base(world):
    world.data.base_currency = "GBP"
    assert_refused(world, AFTS3TargetsError, "GBP")
    # Stopped before AFTS3 runs
    assert world.afts3.calls == []


def test_hook_refuses_non_usd_targets_file(world):
    doc = targets_doc()
    doc["base_currency"] = "EUR"
    world.set_doc(doc)
    assert_refused(world, AFTS3TargetsError, "base_currency", "EUR")


STDERR = "\n".join("line %d" % i for i in range(50)) + "\nError: pin mismatch\n"


@pytest.mark.parametrize(
    "returncode, stderr, raises, doc, fragments",
    [
        (2, STDERR, None, None, ["exited with code 2", "Error: pin mismatch"]),
        (
            0,
            "",
            subprocess.TimeoutExpired(["uv"], 120.0, output=b"", stderr=b"slow\n"),
            None,
            ["timed out", "slow"],
        ),
        (
            0,
            "",
            FileNotFoundError(2, "No such file or directory", "uv"),
            None,
            ["could not start", "No such file or directory"],
        ),
        (0, "", None, None, ["no targets file"]),
        (0, "", None, "{not json", ["not valid JSON"]),
        (0, "", None, "[1, 2]", ["not a JSON object"]),
    ],
)
def test_hook_stops_on_afts3_failure(world, returncode, stderr, raises, doc, fragments):
    world.afts3.returncode = returncode
    world.afts3.stderr = stderr
    world.afts3.raises = raises
    world.set_doc(doc)
    message = assert_refused(world, AFTS3TargetsError, *fragments)
    assert "afts3 pst positions" in message
    # Only the last lines of stderr reach the log
    assert "line 0\n" not in message


def mutated(field: str, value):
    doc = targets_doc()
    if value is KeyError:
        del doc["instruments"]["US10"][field]
    else:
        doc["instruments"]["US10"][field] = value
    return doc


@pytest.mark.parametrize(
    "doc",
    [
        mutated("lower", -1.0),  # lower > upper
        mutated("price", float("nan")),
        mutated("optimal", float("inf")),
        mutated("upper", True),  # lower -3 <= 1: only the bool rule refuses
        mutated("price", True),
        mutated("price", "110.5"),
        mutated("upper", KeyError),
        mutated("price_date", "2026-12-4"),
        mutated("price_date", "20261204"),
        mutated("price_date", None),
    ],
)
def test_hook_writes_nothing_if_one_instrument_invalid(world, doc):
    world.set_doc(doc)
    assert_refused(world, AFTS3TargetsError, "US10")


def test_hook_calls_paper_guard_first(world, monkeypatch):
    monkeypatch.setattr(run_system_afts3, "require_paper_account", fake_guard(True))
    with pytest.raises(PaperAccountError):
        world.hook().run_backtest()

    assert world.data.calls == ["guard"]
    assert world.afts3.calls == []
    # One critical only: the guard's own
    assert world.data.log.criticals() == ["Paper-account guard refused: test refusal"]
    assert_nothing_written(world)
    assert world.data.closed == 1


@pytest.mark.parametrize(
    "configured_store", [STORE, "data.parquet"], ids=["absolute", "relative"]
)
def test_afts3_runs_in_its_checkout_with_absolute_paths(world, configured_store):
    # Ruling 33: uv run --project keeps the caller's working directory
    world.data.parquet_root_directory = configured_store
    world.hook(timeout_seconds=45).run_backtest()

    [(args, kwargs)] = world.afts3.calls
    assert kwargs == dict(
        cwd=str(world.afts3_root),
        timeout=45.0,
        capture_output=True,
        text=True,
        check=False,
    )
    assert args[:8] == [
        "uv",
        "run",
        "--project",
        str(world.afts3_root),
        "afts3",
        "pst",
        "positions",
        CONFIG,  # relative to the AFTS3 checkout, as configured
    ]
    store = args[args.index("--store") + 1]
    assert Path(store).is_absolute()
    assert store == get_resolved_pathname(configured_store)
    assert store.endswith("data/parquet" if configured_store != STORE else STORE)

    out = Path(args[args.index("--out") + 1])
    assert out.is_absolute()
    assert not out.exists()  # the temporary output is removed after the run
    assert args[args.index("--capital") + 1] == repr(CAPITAL)


@pytest.mark.parametrize(
    "capital, fragment",
    [
        (None, "Capital data is missing"),
        (0.0, "capital"),
        (-5.0, "capital"),
        (float("nan"), "capital"),
    ],
)
def test_hook_refuses_missing_or_unusable_capital(world, capital, fragment):
    world.data.capital = capital
    assert_refused(world, AFTS3TargetsError, fragment)
    assert world.afts3.calls == []


def test_hook_refuses_targets_sized_on_other_capital(world):
    doc = targets_doc()
    doc["capital"] = CAPITAL + 1.0
    world.set_doc(doc)
    assert_refused(world, AFTS3TargetsError, "capital")


def test_hook_passes_numpy_capital_as_a_plain_number(world):
    world.data.capital = np.float64(CAPITAL)
    world.hook().run_backtest()
    [(args, _)] = world.afts3.calls
    assert args[args.index("--capital") + 1] == "250000.0"
    assert len(world.data.written) == 3


@pytest.mark.parametrize(
    "prices",
    [
        futuresAdjustedPrices.create_empty(),
        adjusted_prices({"2026-12-03 21:00": np.nan, "2026-12-04 21:00": np.nan}),
    ],
    ids=["empty", "all_nan"],
)
def test_hook_refuses_instrument_without_pysystemtrade_prices(world, prices):
    world.data.adjusted_prices["SP500_micro"] = prices
    assert_refused(world, AFTS3TargetsError, "SP500_micro")


@pytest.mark.parametrize(
    "problem, fragment",
    [
        ("relative_root", "absolute"),
        ("missing_config", "pst_paper_trend_carry.yaml"),
        ("no_instruments", "instruments"),
    ],
)
def test_hook_refuses_bad_afts3_configuration(world, problem, fragment):
    if problem == "relative_root":
        world.afts3_root = Path("relative/afts3")
    elif problem == "missing_config":
        (world.afts3_root / CONFIG).unlink()
    else:
        (world.afts3_root / CONFIG).write_text(yaml.safe_dump(dict(name="x")))
    assert_refused(world, AFTS3TargetsError, fragment)
    assert world.afts3.calls == []


def test_hook_writes_nothing_if_the_audit_copy_fails(world):
    # A file where the strategy's backtest directory should be: mkdir fails
    world.strategy_directory.write_text("in the way")
    with pytest.raises(Exception):
        world.hook().run_backtest()
    assert len(world.data.log.criticals()) == 1
    assert world.data.written == []
    assert "write" not in world.data.calls


def test_hook_writes_nothing_if_a_priced_contract_is_missing(world):
    # Upstream raises missingData with an empty message for empty multiple prices
    world.data.priced_contracts["US10"] = missingData()
    critical = assert_refused(world, AFTS3TargetsError, "US10", "priced contract")
    assert "missingData" in critical
    assert_nothing_written(world)


def test_partial_write_failure_names_the_instruments_written(world):
    world.data.write_error_after = 1
    with pytest.raises(OSError):
        world.hook().run_backtest()
    [critical] = world.data.log.criticals()
    assert "disk full" in critical
    assert "written before the failure: GAS_US" in critical
    assert [s.instrument_code for s, _ in world.data.written] == ["GAS_US"]
    # The file of what was intended stays, marked partial, out of the report's reach
    assert sorted(p.name for p in world.strategy_directory.iterdir()) == [PARTIAL_NAME]
    assert str(world.strategy_directory / PARTIAL_NAME) in critical
    texts = " ".join(
        item.Text
        for item in afts3_report_items(world.data, STRATEGY)
        if isinstance(item, body_text)
    )
    assert "No AFTS3 targets file" in texts


def test_hook_never_replaces_an_existing_targets_file(world):
    world.strategy_directory.mkdir()
    (world.strategy_directory / AUDIT_NAME).write_text("an earlier run's file")
    with pytest.raises(FileExistsError):
        world.hook().run_backtest()
    [critical] = world.data.log.criticals()
    assert AUDIT_NAME in critical
    assert world.data.written == []
    # Left as it was: not replaced, not renamed
    assert sorted(p.name for p in world.strategy_directory.iterdir()) == [AUDIT_NAME]
    assert (world.strategy_directory / AUDIT_NAME).read_text() == (
        "an earlier run's file"
    )


def test_hook_refuses_when_pysystemtrade_holds_a_band_for_an_instrument_not_in_the_config(
    world,
):
    # Day 1: the three instruments get their bands
    world.hook().run_backtest()
    assert len(world.data.written) == 3

    # Day 2: GAS_US is dropped from the AFTS3 config, and AFTS3's file follows. The
    # order generator would still trade GAS_US on day 1's band.
    write_afts3_config(world.afts3_root, ["SP500_micro", "US10"])
    doc = targets_doc()
    del doc["instruments"]["GAS_US"]
    doc["created_utc"] = "2026-12-06T21:05:12Z"
    world.set_doc(doc)
    world.data.log.messages.clear()

    with pytest.raises(AFTS3TargetsError):
        world.hook().run_backtest()
    [critical] = world.data.log.criticals()
    assert "GAS_US" in critical
    assert "SP500_micro" not in critical.split("not in the AFTS3 config")[-1]
    assert len(world.data.written) == 3  # nothing new
    assert sorted(p.name for p in world.strategy_directory.iterdir()) == [AUDIT_NAME]


def test_hook_refuses_a_band_held_before_any_afts3_run(world):
    world.data.preexisting_bands = ["CORN"]
    assert_refused(world, AFTS3TargetsError, "CORN", "not in the AFTS3 config")


def test_the_refusal_points_to_the_runbook_procedure_not_a_delete(world):
    # No delete exists for optimal positions at the pin: the message names the
    # AFTS3 runbook section that retires an instrument instead
    world.data.preexisting_bands = ["CORN"]
    message = assert_refused(
        world,
        AFTS3TargetsError,
        "Retiring an instrument",
        "docs/runbooks/pst-daily-cycle.md",
        "move its optimal-position file out of the store",
        "Put it back in the config first",
        # closing the position needs the usual cycle; only taking the instrument out
        # and moving its file go in one sitting, with no step 7 or 9 between them
        "close its position through the usual cycle (steps 7, 9 and 10)",
        "in one sitting",
        "neither step 7 nor step 9 between taking it out and moving the file",
        "To keep trading it, put it back in the config",
    )
    assert "delete" not in message.lower()


def test_hook_refuses_when_it_cannot_list_the_bands_pysystemtrade_holds(world):
    # A lookup that fails says nothing about which bands are held: it must stop the
    # run, never read as "none held" and let a dropped instrument's band stay live
    world.data.optimal_lookup_error = OSError("optimal_positions unreadable")
    assert_refused(world, OSError, "OSError", "optimal_positions unreadable")
    assert world.afts3.calls == []


@pytest.mark.parametrize(
    "price, accepted",
    [
        (110.5 * (1 + 1e-12), True),  # float noise
        (110.5 + 1 / 64, False),  # one tick of US10
        (-110.5, False),
    ],
)
def test_hook_refuses_a_price_other_than_pysystemtrade_s(world, price, accepted):
    doc = targets_doc()
    doc["instruments"]["US10"]["price"] = price
    world.set_doc(doc)
    if accepted:
        world.hook().run_backtest()
        assert len(world.data.written) == 3
    else:
        assert_refused(world, AFTS3TargetsError, "US10", "price", "110.5")


def test_hook_refuses_a_config_sha256_other_than_the_config_s(world):
    doc = targets_doc()
    doc["config_sha256"] = "f" * 64
    world.set_doc(doc)
    assert_refused(
        world, AFTS3TargetsError, "config_sha256", sha256_of(world.afts3_root / CONFIG)
    )


@pytest.mark.parametrize(
    "timeout_seconds", [float("inf"), float("nan"), 0, -1.0, True, "soon"]
)
def test_hook_refuses_an_unusable_timeout(world, timeout_seconds):
    assert_refused(
        world, AFTS3TargetsError, "timeout_seconds", timeout_seconds=timeout_seconds
    )
    assert world.afts3.calls == []


THURSDAY = "2026-12-03"
WEEK = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
ZONES = dict(argvalues=[SINGAPORE, NEW_YORK], ids=["singapore", "new_york"])


def stale_everywhere(world: World, price_date: str, nan_last_day: bool = False):
    """
    Every instrument's last finite price on price_date, and AFTS3's file computed from
    that store, so the hook's date and price checks agree with it
    """
    doc = targets_doc()
    earlier = datetime.date.fromisoformat(price_date) - datetime.timedelta(days=2)
    for code, target in doc["instruments"].items():
        target["price_date"] = price_date
        stamps = {
            "%s 21:00" % earlier.isoformat(): 100.0,
            "%s 21:00" % price_date: target["price"],
        }
        if nan_last_day:
            # A PRICE_DATE row without a price for every instrument
            stamps["%s 21:00" % PRICE_DATE] = np.nan
        world.data.adjusted_prices[code] = adjusted_prices(stamps)
    world.set_doc(doc)


def previous_weekday(day: str) -> str:
    previous = datetime.date.fromisoformat(day) - datetime.timedelta(days=1)
    while previous.weekday() >= 5:
        previous -= datetime.timedelta(days=1)
    return previous.isoformat()


def new_york_time(day: str, hour: int, minute: int = 0) -> datetime.datetime:
    """The hook's UTC clock at that time of day in New York"""
    local = datetime.datetime.combine(
        datetime.date.fromisoformat(day), datetime.time(hour, minute), tzinfo=NEW_YORK
    )
    return local.astimezone(datetime.timezone.utc)


def session_stamps(session: datetime.date, zone, hourly: bool) -> list:
    """
    The stamps pysystemtrade gives one CME Globex session's IB bars on a machine in
    zone: the daily bar at 23:00 of the session date, and hourly bars, each at its
    start, from 18:00 New York the evening before to 16:00, in local time with the
    zone stripped
    """
    stamps = [pd.Timestamp(datetime.datetime.combine(session, datetime.time(23)))]
    if hourly:
        opens = datetime.datetime.combine(
            session - datetime.timedelta(days=1), datetime.time(18), tzinfo=NEW_YORK
        ).astimezone(datetime.timezone.utc)
        stamps += [
            pd.Timestamp(
                (opens + datetime.timedelta(hours=hour))
                .astimezone(zone)
                .replace(tzinfo=None)
            )
            for hour in range(23)
        ]
    return stamps


def store_through(world: World, last_session: str, zone, hourly: bool = True) -> dict:
    """
    pysystemtrade's adjusted prices for two weeks of sessions up to last_session, as
    stamped on a machine in zone, and AFTS3's file computed from that store (its
    price_date the last business-day bin), so the hook's date and price checks agree
    """
    last = datetime.date.fromisoformat(last_session)
    sessions = [last - datetime.timedelta(days=days) for days in range(14, -1, -1)]
    stamps = sorted(
        {
            stamp
            for session in sessions
            if session.weekday() < 5
            for stamp in session_stamps(session, zone, hourly)
        }
    )
    doc = targets_doc()
    for code, target in doc["instruments"].items():
        prices = futuresAdjustedPrices(
            pd.Series(target["price"], index=pd.DatetimeIndex(stamps), dtype="float64")
        )
        last_bin = resample_prices_to_business_day_index(prices).index[-1]
        target["price_date"] = last_bin.date().isoformat()
        world.data.adjusted_prices[code] = prices
    world.set_doc(doc)
    return doc


@pytest.mark.parametrize("nan_last_day", [False, True], ids=["not_updated", "nan"])
def test_hook_refuses_store_stale_everywhere(world, nan_last_day):
    stale_everywhere(world, THURSDAY, nan_last_day)
    message = assert_refused(
        world,
        AFTS3TargetsError,
        "GAS_US: last adjusted-price stamp 2026-12-03 21:00:00 is 1 business day "
        "before the expected stamp date 2026-12-04",
        "SP500_micro: last adjusted-price stamp 2026-12-03 21:00:00 is 1",
        "US10: last adjusted-price stamp 2026-12-03 21:00:00 is 1",
        "session 2026-12-04",
        "17:00",
        "America/New_York",
        "2026-12-04 17:35",
        "stamp zone America/New_York",
        "max_price_age_business_days 0",
    )
    # Refused after AFTS3 ran and before the file was kept or anything written
    assert world.data.calls == ["guard", "capital", "afts3"]
    assert "targets file: not kept" in message
    assert not world.data.audit_path.exists()


@pytest.mark.parametrize("zone", **ZONES)
@pytest.mark.parametrize("session", WEEK)
def test_hook_accepts_a_store_through_the_expected_session(world, zone, session):
    world.now, world.stamp_zone = new_york_time(session, 19), zone
    store_through(world, session, zone)
    world.hook().run_backtest()
    assert len(world.data.written) == 3
    assert world.data.log.of_level("warning") == []


@pytest.mark.parametrize("zone", **ZONES)
@pytest.mark.parametrize("session", WEEK)
def test_hook_refuses_a_store_one_session_stale(world, zone, session):
    world.now, world.stamp_zone = new_york_time(session, 19), zone
    doc = store_through(world, previous_weekday(session), zone)
    if zone is SINGAPORE and session != WEEK[0]:
        # In Singapore the previous session's afternoon bars carry the next date,
        # so the file's price_date, the business-day bin, is the expected session
        assert {t["price_date"] for t in doc["instruments"].values()} == {session}
    assert_refused(
        world,
        AFTS3TargetsError,
        "is 1 business day before the expected stamp date",
        "session %s" % session,
        "stamp zone %s" % zone.key,
    )


@pytest.mark.parametrize(
    "zone, accepted", [(NEW_YORK, True), (SINGAPORE, False)], ids=["new_york", "sg"]
)
def test_hook_on_a_daily_only_store(world, zone, accepted):
    # Without hourly bars a session's last stamp is its daily bar, 23:00 of the
    # session date. In Singapore that is a day before the date the session's close
    # carries there, so a fresh store is refused: the loud way, never a pass
    world.now, world.stamp_zone = new_york_time("2026-12-09", 19), zone
    store_through(world, "2026-12-09", zone, hourly=False)
    if accepted:
        world.hook().run_backtest()
        assert len(world.data.written) == 3
    else:
        assert_refused(
            world,
            AFTS3TargetsError,
            "last adjusted-price stamp 2026-12-09 23:00:00 is 1 business day before "
            "the expected stamp date 2026-12-10",
        )


# The limits the refusal states, at the 17:00 New York cutoff
LIMITS = (
    "the check compares dates only",
    "a run during the session, or after a session cut short, can pass",
    "update prices and run after the close",
    "a machine 7 h to under 8 h ahead of New York refuses a fresh store",
    "a store of daily bars only is refused on a machine 7 h or more ahead",
)


@pytest.mark.parametrize(
    "zone_name, hourly, accepted",
    [
        # 5 h ahead of New York in December: the session date, as in New York
        ("Europe/London", True, True),
        ("Europe/London", False, True),
        # 7 h ahead: the 17:00 close carries the next date, the 16:00 bar does not
        ("Europe/Athens", True, False),
        ("Europe/Athens", False, False),
        # 8 h ahead: the 16:00 bar carries the next date, the daily bar does not
        ("Europe/Moscow", True, True),
        ("Europe/Moscow", False, False),
    ],
)
def test_hook_freshness_by_hours_ahead_of_new_york(world, zone_name, hourly, accepted):
    zone = zoneinfo.ZoneInfo(zone_name)
    world.now, world.stamp_zone = new_york_time("2026-12-09", 19), zone
    store_through(world, "2026-12-09", zone, hourly=hourly)
    if accepted:
        world.hook().run_backtest()
        assert len(world.data.written) == 3
    else:
        assert_refused(
            world,
            AFTS3TargetsError,
            "is 1 business day before the expected stamp date 2026-12-10",
            *LIMITS,
        )


@pytest.mark.parametrize("zone", **ZONES)
@pytest.mark.parametrize(
    "now",
    [
        new_york_time("2026-12-12", 12),
        new_york_time("2026-12-13", 16),
        new_york_time("2026-12-14", 9, 30),
    ],
    ids=["saturday", "sunday", "monday_morning"],
)
@pytest.mark.parametrize(
    "last_session, accepted",
    [("2026-12-11", True), ("2026-12-10", False)],
    ids=["friday_store", "thursday_store"],
)
def test_hook_over_the_weekend_expects_friday_s_session(
    world, zone, now, last_session, accepted
):
    world.now, world.stamp_zone = now, zone
    store_through(world, last_session, zone)
    if accepted:
        world.hook().run_backtest()
        assert len(world.data.written) == 3
    else:
        assert_refused(world, AFTS3TargetsError, "session 2026-12-11")


@pytest.mark.parametrize(
    "key, value",
    [
        ("price_date_timezone", "America/NewYork"),
        ("price_date_cutoff", 1020),  # what YAML makes of an unquoted 17:00
        ("max_price_age_business_days", "1"),  # quoted in YAML: refused, not parsed
    ],
)
def test_hook_refuses_bad_freshness_config(world, key, value):
    # Every value rule is in test_freshness.py; here, that each key is checked
    # before AFTS3 runs, as the timeout is
    assert_refused(world, AFTS3TargetsError, key, repr(value), **{key: value})
    assert world.afts3.calls == []


@pytest.mark.parametrize(
    "last_session, outcome",
    [("2026-12-09", "fresh"), ("2026-12-08", "one_old"), ("2026-12-07", "two_old")],
)
def test_hook_accepts_one_day_override(world, last_session, outcome):
    # A missed cycle: the owner allows one business day for one run, and no more.
    # Wednesday evening, in Singapore
    world.now, world.stamp_zone = new_york_time("2026-12-09", 19), SINGAPORE
    store_through(world, last_session, SINGAPORE)
    if outcome == "two_old":
        assert_refused(
            world,
            AFTS3TargetsError,
            "is 2 business days before",
            max_price_age_business_days=1,
        )
        [override] = world.data.log.of_level("warning")
        assert "max_price_age_business_days is 1, not 0" in override
        return

    world.hook(max_price_age_business_days=1).run_backtest()
    assert len(world.data.written) == 3
    assert world.data.log.criticals() == []
    warnings = world.data.log.of_level("warning")
    # Every run with the override in place says so, a fresh day included
    assert "max_price_age_business_days is 1, not 0" in warnings[0]
    if outcome == "fresh":
        assert len(warnings) == 1
    else:
        # A forgotten override must not pass old prices silently
        [warning] = warnings[1:]
        for fragment in (
            "max_price_age_business_days 1",
            "GAS_US 1 business day",
            "SP500_micro 1 business day",
            "US10 1 business day",
            "expected stamp date 2026-12-10",
            "session 2026-12-09",
            "back to 0",
        ):
            assert fragment in warning


@pytest.mark.parametrize("max_age", [1, 2])
def test_hook_warns_on_every_run_while_the_override_is_above_0(world, max_age):
    # An override left in place after the run it was set for says nothing on a fresh
    # day otherwise, and passes stale prices on the next missed update
    world.now, world.stamp_zone = new_york_time("2026-12-09", 19), SINGAPORE
    store_through(world, "2026-12-09", SINGAPORE)
    world.hook(max_price_age_business_days=max_age).run_backtest()
    assert len(world.data.written) == 3
    [warning] = world.data.log.of_level("warning")
    for fragment in (
        "AFTS3 hook for strategy %s" % STRATEGY,
        "max_price_age_business_days is %d, not 0" % max_age,
        "up to %d business day" % max_age,
        "set it back to 0",
    ):
        assert fragment in warning


def test_hook_does_not_warn_with_the_override_at_0(world):
    world.now, world.stamp_zone = new_york_time("2026-12-09", 19), SINGAPORE
    store_through(world, "2026-12-09", SINGAPORE)
    world.hook(max_price_age_business_days=0).run_backtest()
    assert len(world.data.written) == 3
    assert world.data.log.of_level("warning") == []


@pytest.mark.parametrize(
    "timezone, cutoff, accepted",
    [
        ("America/New_York", "17:00", True),
        ("Europe/London", "17:00", False),
        ("America/New_York", "14:30", False),
    ],
)
def test_hook_reads_the_clock_in_the_configured_zone_and_cutoff(
    world, timezone, cutoff, accepted
):
    # Friday 19:59 UTC is 14:59 in New York, before Friday's session ends, so
    # Thursday's price is the latest the store can hold; in London it is 19:59
    world.now = datetime.datetime(2026, 12, 4, 19, 59, tzinfo=datetime.timezone.utc)
    stale_everywhere(world, THURSDAY)
    config = dict(price_date_timezone=timezone, price_date_cutoff=cutoff)
    if accepted:
        world.hook(**config).run_backtest()
        assert len(world.data.written) == 3
    else:
        assert_refused(world, AFTS3TargetsError, timezone, cutoff, **config)


# The stamp-zone check: price_stamp_timezone in the private config names the zone every
# pysystemtrade process on this machine runs in, so the price update and the hook date
# the same bar alike
STAMP_ZONE_REFUSED = "Stamp-zone check refused: "
# UTC-5 all year: New York's offset in winter, an hour off it in summer
PANAMA = zoneinfo.ZoneInfo("America/Panama")


class OffAtFridayStamp(datetime.tzinfo):
    """
    New York's offsets, except an hour behind from 02:00 to 04:00 UTC on 31 October
    2026, around Friday's 23:00 daily bar (03:00 UTC). The check at the time now (the
    time now and 00:00 UTC of every day for 400 days either side) cannot see it, so
    only the check at the last stamps can; real zones can differ like this for hours
    around a daylight-saving change
    """

    START = datetime.datetime(2026, 10, 31, 2, 0)
    END = datetime.datetime(2026, 10, 31, 4, 0)

    def fromutc(self, dt):
        utc = dt.replace(tzinfo=None)
        offset = utc.replace(tzinfo=datetime.timezone.utc).astimezone(NEW_YORK)
        offset = offset.utcoffset()
        if self.START <= utc < self.END:
            offset -= datetime.timedelta(hours=1)
        # A fixed zone, so the converted time reports this offset
        return (utc + offset).replace(tzinfo=datetime.timezone(offset, "OFF"))

    def utcoffset(self, dt):
        return NEW_YORK.utcoffset(dt)

    def dst(self, dt):
        return NEW_YORK.dst(dt)

    def tzname(self, dt):
        return "OFF"


@pytest.mark.parametrize(
    "configured, fragment",
    [
        (KeyError, "price_stamp_timezone is not set in the private config"),
        (None, "price_stamp_timezone is not set in the private config"),
        (
            "America/NewYork",
            "price_stamp_timezone 'America/NewYork' is not a known time zone",
        ),
        (8, "price_stamp_timezone 8 is not a known time zone"),
    ],
    ids=["missing", "empty", "unknown", "a_number"],
)
def test_hook_refuses_a_missing_or_unknown_stamp_timezone_before_afts3_runs(
    world, configured, fragment
):
    if configured is KeyError:
        del world.data.config.price_stamp_timezone
    else:
        world.data.config.price_stamp_timezone = configured
    critical = assert_refused(
        world, AFTS3TargetsError, STAMP_ZONE_REFUSED, fragment, "TZ="
    )
    # Checked with the freshness keys: after the guard and the capital, and AFTS3
    # never started
    assert world.data.calls == ["guard", "capital"]
    assert world.afts3.calls == []
    assert "targets file: not kept" in critical


@pytest.mark.parametrize(
    "local_zone",
    [SINGAPORE, zoneinfo.ZoneInfo("UTC"), zoneinfo.ZoneInfo("Europe/London")],
    ids=["singapore", "utc", "london"],
)
def test_hook_refuses_a_local_zone_other_than_the_stamp_timezone_before_afts3_runs(
    world, local_zone
):
    # The store was stamped in New York time; this process runs in another zone
    # (launchd or cron in UTC, a shell's TZ, travel)
    world.stamp_zone = local_zone
    world.data.config.price_stamp_timezone = "America/New_York"
    assert_refused(
        world,
        AFTS3TargetsError,
        STAMP_ZONE_REFUSED,
        "the process's local time zone is not price_stamp_timezone 'America/New_York'",
        # The time now, first of the instants checked
        "at 2026-12-04 22:35:12 UTC the process's local zone is",
        "and America/New_York is UTC-0500 (EST)",
        "offsets differ at 802 of 802 instants checked",
    )
    assert world.data.calls == ["guard", "capital"]
    assert world.afts3.calls == []


def test_hook_refuses_other_daylight_saving_rules_before_afts3_runs(world):
    # Panama has New York's offset at the time now, in December, but not in New
    # York's summers within 400 days: refused before AFTS3 runs
    world.stamp_zone = PANAMA
    world.data.config.price_stamp_timezone = "America/New_York"
    assert_refused(
        world,
        AFTS3TargetsError,
        STAMP_ZONE_REFUSED,
        "the process's local time zone is not price_stamp_timezone 'America/New_York': "
        "at 2025-10-30 00:00:00 UTC the process's local zone is UTC-0500 (EST) and "
        "America/New_York is UTC-0400 (EDT); offsets differ at 480 of 802 instants "
        "checked",
    )
    assert world.data.calls == ["guard", "capital"]
    assert world.afts3.calls == []


@pytest.mark.parametrize("stale_code", INSTRUMENTS)
@pytest.mark.parametrize(
    "local_zone, accepted",
    [(NEW_YORK, True), (OffAtFridayStamp(), False)],
    ids=["ny", "off_at_friday_stamp"],
)
def test_hook_checks_the_zone_at_each_last_stamp(
    world, stale_code, local_zone, accepted
):
    # Monday 2 November 2026, 19:00 in New York. The process's zone agrees with New
    # York at the time now and every midnight checked with it, not at Friday's 23:00
    # stamp. One instrument's store ends on Friday; the one-run override accepts it,
    # so only the zone check at that instrument's stamp can refuse
    world.now = new_york_time("2026-11-02", 19)
    world.stamp_zone = local_zone
    world.data.config.price_stamp_timezone = "America/New_York"
    friday = store_through(world, "2026-10-30", NEW_YORK)
    friday_prices = world.data.adjusted_prices[stale_code]
    doc = store_through(world, "2026-11-02", NEW_YORK)
    world.data.adjusted_prices[stale_code] = friday_prices
    doc["instruments"][stale_code] = friday["instruments"][stale_code]
    world.set_doc(doc)
    if accepted:
        world.hook(max_price_age_business_days=1).run_backtest()
        assert len(world.data.written) == 3
        return

    critical = assert_refused(
        world,
        AFTS3TargetsError,
        STAMP_ZONE_REFUSED,
        "the process's local time zone is not price_stamp_timezone 'America/New_York'",
        # Friday's daily bar, 23:00 New York daylight time, read in that zone
        "at 2026-10-31 03:00:00 UTC the process's local zone is UTC-0500 (OFF) and "
        "America/New_York is UTC-0400 (EDT); offsets differ at 1 of 2 instants checked",
        "the last adjusted-price stamps, read in price_stamp_timezone: ",
        "%s 2026-10-30 23:00:00" % stale_code,
        max_price_age_business_days=1,
    )
    # Neither the time now nor Monday's stamps (both 3 November in UTC) differ
    assert "2026-11-03" not in critical
    # Refused after AFTS3 ran, before the file was kept
    assert world.data.calls == ["guard", "capital", "afts3"]
    assert "targets file: not kept" in critical


def test_hook_refuses_a_last_stamp_with_a_zone(world):
    # pysystemtrade stores stamps without a zone; one with a zone cannot be read in
    # price_stamp_timezone
    zoned = adjusted_prices({"2026-12-02 21:00": 100.0, "2026-12-04 21:00": 110.5})
    zoned.index = zoned.index.tz_localize("UTC")
    world.data.adjusted_prices["US10"] = zoned
    assert_refused(
        world,
        AFTS3TargetsError,
        STAMP_ZONE_REFUSED,
        "US10: the price stamp Timestamp('2026-12-04 21:00:00+0000', tz='UTC') is not "
        "a time without a zone",
    )
    assert world.data.calls == ["guard", "capital", "afts3"]


def test_hook_with_the_real_guard_and_a_confirmed_rule_writes(world, monkeypatch):
    monkeypatch.setattr(
        run_system_afts3, "require_paper_account", paper_guard.require_paper_account
    )
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    world.hook().run_backtest()
    assert len(world.data.written) == 3
    assert world.data.log.criticals() == []


def test_hook_with_the_real_guard_and_the_unconfirmed_rule_refuses(world, monkeypatch):
    # The rule as shipped until Task 14 Step 1 sets it: every id is refused
    monkeypatch.setattr(
        run_system_afts3, "require_paper_account", paper_guard.require_paper_account
    )
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ())
    with pytest.raises(PaperAccountError):
        world.hook().run_backtest()
    [critical] = world.data.log.criticals()
    assert critical.startswith("Paper-account guard refused")
    assert "unconfirmed" in critical
    assert PAPER not in critical
    assert world.afts3.calls == []
    assert world.data.calls == []  # capital never read
    assert_nothing_written(world)
    assert world.data.closed == 1


def test_hook_closes_its_data_after_a_refusal(world):
    world.afts3.returncode = 2
    with pytest.raises(AFTS3TargetsError):
        world.hook().run_backtest()
    assert world.data.closed == 1


def test_a_failing_close_does_not_hide_the_outcome(world):
    world.data.close_error = RuntimeError("Gateway went away")
    assert world.hook().run_backtest() is None
    assert len(world.data.written) == 3
    assert world.data.log.criticals() == []
    assert any("Gateway went away" in msg for msg in world.data.log.of_level("warning"))

    world.afts3.returncode = 2
    with pytest.raises(AFTS3TargetsError):
        world.hook().run_backtest()


def test_latest_price_date_follows_pysystemtrade_daily_bins():
    prices = adjusted_prices(
        {
            "2026-12-03 21:00": 1.0,
            "2026-12-04 15:00": 2.0,
            "2026-12-04 21:00": np.nan,
            "2026-12-06 23:00": 3.0,  # Sunday evening: Friday's bin
            "2026-12-07 01:00": np.nan,  # Monday, no valid price
        }
    )
    assert latest_price_date(prices) == datetime.date(2026, 12, 4)

    thursday = adjusted_prices({"2026-12-03 21:00": 1.0, "2026-12-04 21:00": np.nan})
    assert latest_price_date(thursday) == datetime.date(2026, 12, 3)

    with pytest.raises(AFTS3TargetsError):
        latest_price_date(futuresAdjustedPrices.create_empty())
    with pytest.raises(AFTS3TargetsError):
        latest_price_date(adjusted_prices({"2026-12-04 21:00": np.inf}))


def file_level(key: str, value):
    doc = targets_doc()
    if value is KeyError:
        del doc[key]
    else:
        doc[key] = value
    return doc


@pytest.mark.parametrize(
    "doc, fragment",
    [
        (file_level("schema", "afts3.targets/2"), "schema"),
        (file_level("config_sha256", KeyError), "config_sha256"),
        (file_level("created_utc", "yesterday"), "created_utc"),
        (file_level("created_utc", "2026-12-05T21:05:12"), "created_utc"),
        (file_level("capital", float("nan")), "capital"),
        (file_level("instruments", []), "instruments"),
    ],
)
def test_validate_targets_rejects(doc, fragment):
    latest = {code: datetime.date(2026, 12, 4) for code in INSTRUMENTS}
    with pytest.raises(AFTS3TargetsError) as excinfo:
        validate_targets_for_strategy(doc, INSTRUMENTS, latest)
    assert fragment in str(excinfo.value)


def test_validate_targets_accepts_the_spec_example():
    latest = {code: datetime.date(2026, 12, 4) for code in INSTRUMENTS}
    assert validate_targets_for_strategy(targets_doc(), INSTRUMENTS, latest) is None
    assert audit_file_name(targets_doc()) == AUDIT_NAME

    # position_management: none gives lower = upper = optimal (spec S6.4)
    no_band = targets_doc()
    no_band["instruments"]["US10"].update(optimal=-2.6, lower=-2.6, upper=-2.6)
    assert validate_targets_for_strategy(no_band, INSTRUMENTS, latest) is None


def write_audit(directory: Path, created_utc: str, lower_us10: float) -> Path:
    doc = targets_doc()
    doc["created_utc"] = created_utc
    doc["instruments"]["US10"]["lower"] = lower_us10
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / audit_file_name(doc)
    path.write_text(json.dumps(doc))
    return path


class FakeBacktest:
    """What pysystemtrade's strategy report passes; report_afts3 reads only the name"""

    strategy_name = STRATEGY


def test_report_afts3_shows_the_newest_targets_file(world):
    write_audit(world.strategy_directory, "2026-12-04T21:00:00Z", -9.0)
    write_audit(world.strategy_directory, CREATED_UTC, -3.0)
    (world.strategy_directory / "20991231_235959_backtest.pck").write_text("")

    items = report_afts3(world.data, FakeBacktest())

    assert isinstance(items, list)
    assert isinstance(items[0], header)
    assert STRATEGY in items[0].Heading
    assert AUDIT_NAME in items[0].Heading
    [band] = [item for item in items if isinstance(item, table)]
    assert list(band.Body.index) == INSTRUMENTS
    assert list(band.Body.columns) == [
        "price_date",
        "price",
        "optimal",
        "lower",
        "upper",
    ]
    assert band.Body.loc["US10", "lower"] == -3.0
    assert band.Body.loc["SP500_micro", "upper"] == 4.0
    texts = " ".join(item.Text for item in items if isinstance(item, body_text))
    assert CREATED_UTC in texts
    assert "USD" in texts

    # The helper gives the same report without a backtest object
    helper_items = afts3_report_items(world.data, STRATEGY)
    assert [type(item) for item in helper_items] == [type(item) for item in items]


def test_report_afts3_without_a_targets_file(world):
    items = afts3_report_items(world.data, STRATEGY)
    texts = " ".join(item.Text for item in items if isinstance(item, body_text))
    assert "No AFTS3 targets file" in texts


def test_report_entry_point_prints_without_a_backtest(world, capsys):
    write_audit(world.strategy_directory, CREATED_UTC, -3.0)
    assert report.main([STRATEGY], data_factory=lambda: world.data) == 0
    out = capsys.readouterr().out
    assert AUDIT_NAME in out
    for code in INSTRUMENTS:
        assert code in out
    assert world.data.closed


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"schema": TARGETS_SCHEMA, "created_utc": CREATED_UTC}),
        json.dumps({"instruments": {"US10": 3}}),
        "{not json",
    ],
    ids=["no_instruments", "instrument_not_a_mapping", "not_json"],
)
def test_report_shows_an_error_line_for_a_malformed_targets_file(
    world, capsys, content
):
    world.strategy_directory.mkdir()
    (world.strategy_directory / AUDIT_NAME).write_text(content)
    items = afts3_report_items(world.data, STRATEGY)
    texts = " ".join(item.Text for item in items if isinstance(item, body_text))
    assert "Could not read" in texts
    assert not any(isinstance(item, table) for item in items)
    assert report.main([STRATEGY], data_factory=lambda: world.data) == 0
    assert "Could not read" in capsys.readouterr().out


def test_modules_adapting_pysystemtrade_lines_carry_the_notice():
    assert run_system_afts3.__doc__.splitlines()[0] == NOTICE
    assert report.__doc__.splitlines()[0] == NOTICE


def test_examples_configure_the_hook_without_secrets(world):
    control_text = (EXAMPLES / "private_control_config.yaml.example").read_text()
    private_text = (EXAMPLES / "private_config.yaml.example").read_text()
    control = yaml.safe_load(control_text)
    private = yaml.safe_load(private_text)

    # As syscontrol.strategy_tools does: pop object, max_executions and frequency,
    # pass the rest as keyword arguments
    entry = dict(control["process_configuration_methods"]["run_systems"][STRATEGY])
    hook_class = resolve_function(entry.pop("object"))
    entry.pop("max_executions", None)
    entry.pop("frequency", None)
    assert hook_class is runSystemAFTS3
    hook = hook_class(world.data, STRATEGY, **entry)
    assert hook.afts3_config_filename == CONFIG
    assert hook.afts3_root == "/path/to/afts3"

    # The freshness keys are shown with the hook's defaults, as YAML reads them (an
    # unquoted 17:00 would be the number 1020), and the hook runs with them
    defaults = inspect.signature(runSystemAFTS3).parameters
    for key in FRESHNESS_KEYS:
        assert entry[key] == defaults[key].default
        assert type(entry[key]) is type(defaults[key].default)
    entry["afts3_root"] = str(world.afts3_root)
    hook_class(world.data, STRATEGY, **entry).run_backtest()
    assert len(world.data.written) == 3

    order_entry = control["process_configuration_methods"][
        "run_strategy_order_generator"
    ][STRATEGY]
    assert order_entry["object"] == (
        "sysexecution.strategies.classic_buffered_positions."
        "orderGeneratorForBufferedPositions"
    )

    strategy = private["strategy_list"][STRATEGY]
    assert resolve_function(strategy["reporting_code"]["function"]) is report_afts3
    assert "load_backtests" not in strategy
    assert private["base_currency"] == "USD"
    assert STRATEGY in private["strategy_capital_allocation"]["strategy_weights"]
    assert "strategy_report" in private_text  # the commented reports block
    # The stamp zone: an example IANA name, which the owner replaces with the machine's
    zone_name = private["price_stamp_timezone"]
    assert isinstance(zone_name, str)
    assert zoneinfo.ZoneInfo(zone_name).key == zone_name
    assert "readlink /etc/localtime" in private_text

    for secret_key in ("ib_ipaddress", "ib_port", "ib_idoffset", "broker_account"):
        assert secret_key not in private
        assert secret_key not in control
    for text in (control_text, private_text):
        assert "/Users/" not in text
        assert "127.0.0.1" not in text
