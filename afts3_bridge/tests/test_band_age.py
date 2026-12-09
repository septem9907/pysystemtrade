"""
Tests for the band-age check before order generation (spec section 6.7).

No test connects to IB or MongoDB. The dataBlob is a fake whose add_class_object only
records the class; its optimal-position store is pysystemtrade's own Parquet store in
a temporary folder, written as the hook writes it, and the control config is read by
pysystemtrade's own loader from a private control config in a temporary folder.
"""

import datetime
import json
import subprocess
import sys
import zoneinfo
from pathlib import Path

import pandas as pd
import pytest
import yaml

from syscore.constants import arg_not_supplied
from syscore.exceptions import missingData
from syscontrol.strategy_tools import get_class_object_and_other_arguments
from sysdata.parquet.parquet_access import ParquetAccess
from sysdata.parquet.parquet_optimal_positions import parquetOptimalPositionData
from sysobjects.production.optimal_positions import (
    bufferedOptimalPositions,
    simpleOptimalPosition,
)
from sysobjects.production.tradeable_object import instrumentStrategy
from sysproduction.data import control_process
from sysproduction.data.control_process import get_list_of_strategies_for_process
from sysproduction.data.optimal_positions import dataOptimalPositions

from afts3_bridge import band_age, run_system_afts3
from afts3_bridge.band_age import afts3_strategies, stale_band_problem
from afts3_bridge.targets import AFTS3TargetsError
from afts3_bridge.tests.test_paper_guard import FakeLog

STRATEGY = "afts3_trend_carry"
OTHER_AFTS3_STRATEGY = "afts3_other"
CLASSIC_STRATEGY = "classic"
CONFIG = "examples/configs/pst_paper_trend_carry.yaml"
INSTRUMENTS = ["GAS_US", "SP500_micro", "US10"]
HOOK = "afts3_bridge.run_system_afts3.runSystemAFTS3"
CLASSIC = "sysproduction.strategy_code.run_system_classic.runSystemClassic"
GENERATOR = (
    "sysexecution.strategies.classic_buffered_positions."
    "orderGeneratorForBufferedPositions"
)
NEW_YORK = zoneinfo.ZoneInfo("America/New_York")
SINGAPORE = zoneinfo.ZoneInfo("Asia/Singapore")
LONDON = zoneinfo.ZoneInfo("Europe/London")
EXAMPLES = Path(run_system_afts3.__file__).parent / "examples"
REFUSED = "Band-age check refused: "

# Wednesday 9 December 2026, 19:00 in New York: after the 17:00 cutoff, so the
# expected session is that Wednesday
NOW = datetime.datetime(2026, 12, 9, 19, 0, tzinfo=NEW_YORK)
# The session's cutoff, as naive machine-local time in each stamp zone
CUTOFF_IN = {NEW_YORK: "2026-12-09 17:00:00", SINGAPORE: "2026-12-10 06:00:00"}
# A band written half an hour after the cutoff, as the hook writes it (naive local)
FRESH_IN = {NEW_YORK: "2026-12-09 17:30:00", SINGAPORE: "2026-12-10 06:30:00"}
# NOW as naive machine-local time in each stamp zone
NOW_IN = {NEW_YORK: "2026-12-09 19:00:00", SINGAPORE: "2026-12-10 08:00:00"}
CHECKOUT_ROOT = Path(__file__).resolve().parents[2]
THIS_MODULE = "afts3_bridge.tests.test_band_age"
CANNOT_TELL = "so the check cannot tell whether it writes AFTS3 bands"


class earlyCutoffHook(run_system_afts3.runSystemAFTS3):
    """A subclass of the hook whose default cutoff is 16:00"""

    def __init__(self, *args, price_date_cutoff: str = "16:00", **kwargs):
        super().__init__(*args, price_date_cutoff=price_date_cutoff, **kwargs)


# The hook under another name
aliasHook = run_system_afts3.runSystemAFTS3


def new_york(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text).replace(tzinfo=NEW_YORK)


def naive(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text)


def buffered(written_at) -> bufferedOptimalPositions:
    return bufferedOptimalPositions(
        date=written_at,
        lower_position=1.0,
        upper_position=2.0,
        reference_price=100.0,
        reference_contract="20270300",
    )


class FakeData:
    """
    The parts of dataBlob the check uses: a log, add_class_object (recorded only, so
    nothing connects) and pysystemtrade's Parquet optimal-position store in a folder
    """

    def __init__(self, store: Path):
        self.log = FakeLog()
        self.added = []
        self.db_optimal_position = parquetOptimalPositionData(ParquetAccess(str(store)))
        self.closed = 0

    def add_class_object(self, class_object, use_prefix=arg_not_supplied):
        self.added.append(class_object.__name__)

    def close(self):
        self.closed += 1


class BandsOnly:
    """
    An optimal-position store holding the given bands for STRATEGY; an exception in
    place of a band is raised when that band is read
    """

    def __init__(self, bands: dict, list_error=None):
        self._bands = bands
        self._list_error = list_error

    def get_list_of_instruments_for_strategy_with_optimal_position(
        self, strategy_name: str
    ) -> list:
        if self._list_error is not None:
            raise self._list_error
        return sorted(self._bands) if strategy_name == STRATEGY else []

    def get_current_optimal_position_for_instrument_strategy(
        self, instrument_strategy: instrumentStrategy
    ):
        band = self._bands.get(instrument_strategy.instrument_code)
        if band is None:
            raise missingData
        if isinstance(band, Exception):
            raise band
        return band


def write_afts3_config(afts3_root: Path, instruments, filename: str = CONFIG):
    path = Path(afts3_root, filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(dict(instruments={code: {} for code in instruments}))
    )


class World:
    """
    A private control config, an AFTS3 checkout with the strategy's config and a band
    store; the stamp zone is set through run_system_afts3.stamp_zone, as for the hook
    """

    def __init__(self, tmp_path: Path, monkeypatch):
        # pysystemtrade's path resolver reads a '.' in a folder name as a separator
        assert "." not in str(tmp_path), tmp_path
        self.private = tmp_path / "private"
        self.private.mkdir()
        self.afts3_root = tmp_path / "afts3"
        write_afts3_config(self.afts3_root, INSTRUMENTS)
        self.data = FakeData(tmp_path / "store")
        self.stamp_zone = NEW_YORK
        monkeypatch.setenv("PYSYS_PRIVATE_CONFIG_DIR", str(self.private))
        monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: self.stamp_zone)
        self.set_control_config(
            run_systems={STRATEGY: self.hook_entry()},
            order_generator={STRATEGY: generator_entry()},
        )

    def hook_entry(self, **keys) -> dict:
        # Without the freshness keys, so the hook's defaults apply
        entry = dict(
            object=HOOK,
            afts3_config_filename=CONFIG,
            afts3_root=str(self.afts3_root),
            max_executions=1,
        )
        entry.update(keys)
        return entry

    def set_control_config(self, run_systems: dict, order_generator: dict = None):
        methods = dict(run_systems=run_systems)
        if order_generator is not None:
            methods["run_strategy_order_generator"] = order_generator
        self.write_control_config(
            yaml.safe_dump(dict(process_configuration_methods=methods))
        )

    def write_control_config(self, text: str):
        (self.private / "private_control_config.yaml").write_text(text)

    def write_band(self, instrument_code: str, band, strategy: str = STRATEGY):
        # Through dataOptimalPositions, as the hook writes it
        if isinstance(band, str):
            band = buffered(naive(band))
        dataOptimalPositions(self.data).update_optimal_position_for_instrument_strategy(
            instrumentStrategy(strategy_name=strategy, instrument_code=instrument_code),
            band,
        )

    def write_bands(self, written_at: str, strategy: str = STRATEGY, instruments=None):
        for instrument_code in INSTRUMENTS if instruments is None else instruments:
            self.write_band(instrument_code, written_at, strategy=strategy)

    def problem(self, now: datetime.datetime = NOW):
        return stale_band_problem(self.data, now)


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)


def generator_entry() -> dict:
    return dict(object=GENERATOR, max_executions=1)


def assert_refused(problem, *fragments: str):
    assert problem is not None
    assert problem.startswith(REFUSED), problem
    for fragment in fragments:
        assert fragment in problem, (fragment, problem)
    return problem


@pytest.mark.parametrize("zone", [NEW_YORK, SINGAPORE], ids=str)
def test_fresh_bands_pass(world, zone):
    world.stamp_zone = zone
    world.write_bands(FRESH_IN[zone])

    assert world.problem() is None


@pytest.mark.parametrize("zone", [NEW_YORK, SINGAPORE], ids=str)
def test_a_band_written_before_the_cutoff_is_refused(world, zone):
    world.stamp_zone = zone
    world.write_bands(FRESH_IN[zone], instruments=["GAS_US", "US10"])
    just_before = (
        naive(CUTOFF_IN[zone]) - datetime.timedelta(microseconds=1)
    ).isoformat(sep=" ")
    world.write_band("SP500_micro", just_before)

    problem = assert_refused(
        world.problem(),
        STRATEGY,
        "SP500_micro band dated %s, before the cutoff" % just_before,
        "the cutoff of session 2026-12-09 at 17:00 America/New_York",
        CUTOFF_IN[zone],
    )
    assert "GAS_US" not in problem
    assert "US10" not in problem


@pytest.mark.parametrize("zone", [NEW_YORK, SINGAPORE], ids=str)
def test_a_band_written_at_the_cutoff_passes(world, zone):
    world.stamp_zone = zone
    world.write_bands(CUTOFF_IN[zone])

    assert world.problem() is None


@pytest.mark.parametrize("zone", [NEW_YORK, SINGAPORE], ids=str)
def test_a_band_dated_after_now_is_refused(world, zone):
    # Only a clock set back, or a stamp zone moved west, since the band was written
    world.stamp_zone = zone
    world.write_bands(NOW_IN[zone], instruments=["GAS_US", "SP500_micro"])
    later = (naive(NOW_IN[zone]) + datetime.timedelta(microseconds=1)).isoformat(
        sep=" "
    )
    world.write_band("US10", later)

    problem = assert_refused(
        world.problem(),
        "US10 band dated %s, after the time now %s in the stamp zone"
        % (later, NOW_IN[zone]),
    )
    assert "GAS_US" not in problem
    assert "SP500_micro" not in problem


def test_the_previous_session_s_bands_are_refused_after_the_cutoff(world):
    # Step 7 refused or not run today: yesterday's bands are the last ones held
    world.write_bands("2026-12-08 17:30:00")

    assert_refused(
        world.problem(),
        "GAS_US band dated 2026-12-08 17:30:00",
        "SP500_micro band dated 2026-12-08 17:30:00",
        "US10 band dated 2026-12-08 17:30:00",
    )


def test_an_instrument_of_the_config_without_a_band_is_refused(world):
    world.write_bands(FRESH_IN[NEW_YORK], instruments=["GAS_US", "SP500_micro"])

    problem = assert_refused(world.problem(), STRATEGY, "US10 has no band")
    assert "GAS_US" not in problem


def test_a_strategy_that_is_not_the_afts3_hook_is_ignored(world):
    world.set_control_config(
        run_systems={
            STRATEGY: world.hook_entry(),
            CLASSIC_STRATEGY: dict(
                object=CLASSIC,
                backtest_config_filename="systems.provided.example.config.yaml",
                max_executions=1,
            ),
        },
        order_generator={
            STRATEGY: generator_entry(),
            CLASSIC_STRATEGY: generator_entry(),
        },
    )
    world.write_bands(FRESH_IN[NEW_YORK])
    # The classic strategy's band is a day old and has no AFTS3 config
    world.write_bands(
        "2026-12-08 17:30:00", strategy=CLASSIC_STRATEGY, instruments=["US10"]
    )

    assert list(afts3_strategies(world.data)) == [STRATEGY]
    assert world.problem() is None


@pytest.mark.parametrize(
    "hook_object",
    [
        "afts3_bridge.run_system_afts3.runSystemAfts3",
        "afts3_bridge.run_system_aftz3.runSystemAFTS3",
        "runSystemAFTS3",
        "afts3_bridge.run_system_afts3.utc_now",
    ],
    ids=["mistyped-class", "mistyped-module", "no-module", "a-function"],
)
def test_a_run_systems_object_that_does_not_resolve_to_a_class_is_refused(
    world, hook_object
):
    # run_systems cannot build it (resolve_function gives None, or raises), so step 7
    # writes no band, while the order generator still trades the old ones
    world.set_control_config(
        run_systems={STRATEGY: world.hook_entry(object=hook_object)},
        order_generator={STRATEGY: generator_entry()},
    )
    world.write_bands("2026-12-07 17:30:00")

    problem = assert_refused(
        world.problem(),
        "%s: object %r does not resolve" % (STRATEGY, hook_object),
        CANNOT_TELL,
    )
    assert "band dated" not in problem
    with pytest.raises(band_age.BandAgeError, match=CANNOT_TELL):
        afts3_strategies(world.data)


def test_a_run_systems_entry_without_an_object_is_refused(world):
    entry = world.hook_entry()
    entry.pop("object")
    world.set_control_config(
        run_systems={STRATEGY: entry}, order_generator={STRATEGY: generator_entry()}
    )
    world.write_bands(FRESH_IN[NEW_YORK])

    assert_refused(
        world.problem(), "%s: its run_systems entry has no object" % STRATEGY
    )


@pytest.mark.parametrize(
    "written_at, accepted",
    [("2026-12-09 16:00:00", True), ("2026-12-09 15:59:59", False)],
)
def test_a_subclass_of_the_hook_is_checked_as_run_systems_builds_it(
    world, written_at, accepted
):
    # Built from the class its object resolves to, so the subclass's 16:00 applies
    world.set_control_config(
        run_systems={
            STRATEGY: world.hook_entry(object=THIS_MODULE + ".earlyCutoffHook")
        },
        order_generator={STRATEGY: generator_entry()},
    )
    world.write_bands(written_at)

    assert list(afts3_strategies(world.data)) == [STRATEGY]
    problem = world.problem()
    if accepted:
        assert problem is None
    else:
        assert_refused(problem, "at 16:00 America/New_York")


def test_the_hook_under_another_path_is_checked(world):
    world.set_control_config(
        run_systems={STRATEGY: world.hook_entry(object=THIS_MODULE + ".aliasHook")},
        order_generator={STRATEGY: generator_entry()},
    )
    world.write_bands("2026-12-08 17:30:00")

    assert_refused(world.problem(), "GAS_US band dated 2026-12-08 17:30:00")


# Resolving run_systems objects imports their modules: run in a fresh interpreter with
# every socket connection blocked
RESOLVE_PROBE = r"""
import json, socket, threading

attempts = []


def blocked(self, address, *args, **kwargs):
    attempts.append(repr(address))
    raise OSError("connection blocked by the test")


socket.socket.connect = blocked
socket.socket.connect_ex = blocked

from afts3_bridge import band_age
from syscore.objects import resolve_function

classes = {
    path: resolve_function(path).__name__
    for path in (
        "sysproduction.strategy_code.run_system_classic.runSystemClassic",
        "afts3_bridge.run_system_afts3.runSystemAFTS3",
    )
}
threads = [thread.name for thread in threading.enumerate()]
print(json.dumps(dict(classes=classes, attempts=attempts, threads=threads)))
"""


def test_resolving_run_systems_objects_opens_no_connection():
    done = subprocess.run(
        [sys.executable, "-c", RESOLVE_PROBE],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    probe = json.loads(done.stdout.splitlines()[-1])
    assert probe["classes"] == {
        CLASSIC: "runSystemClassic",
        HOOK: "runSystemAFTS3",
    }
    assert probe["attempts"] == []
    assert probe["threads"] == ["MainThread"]


@pytest.mark.parametrize(
    "now, written_at, accepted",
    [
        # Saturday and Sunday: Friday's session
        ("2026-12-12 10:00", "2026-12-11 17:30:00", True),
        ("2026-12-12 10:00", "2026-12-11 16:30:00", False),
        ("2026-12-13 20:00", "2026-12-11 17:00:00", True),
        ("2026-12-13 20:00", "2026-12-10 17:30:00", False),
        # Before the cutoff: the previous session's (Friday's on a Monday)
        ("2026-12-09 10:00", "2026-12-08 17:30:00", True),
        ("2026-12-09 10:00", "2026-12-08 16:00:00", False),
        ("2026-12-14 16:59", "2026-12-11 17:30:00", True),
        ("2026-12-14 16:59", "2026-12-11 16:59:00", False),
        # From the cutoff on, that day's session
        ("2026-12-14 17:00", "2026-12-11 17:30:00", False),
        ("2026-12-14 17:00", "2026-12-14 17:00:00", True),
    ],
)
def test_weekend_and_pre_cutoff_runs_accept_the_previous_session_s_bands(
    world, now, written_at, accepted
):
    world.write_bands(written_at)

    problem = world.problem(new_york(now))
    if accepted:
        assert problem is None
    else:
        assert_refused(problem, "GAS_US band dated %s" % written_at)


def test_the_hook_s_defaults_set_the_cutoff(world):
    # The default world's entry has no freshness keys: 17:00 New York
    world.write_bands("2026-12-09 16:59:00")
    assert_refused(world.problem(), "at 17:00 America/New_York")


@pytest.mark.parametrize(
    "written_at, accepted",
    [("2026-12-09 11:30:00", True), ("2026-12-09 11:29:59", False)],
)
def test_the_cutoff_is_the_strategy_entry_s_zone_and_time(world, written_at, accepted):
    # 16:30 London is 11:30 in New York, the stamp zone
    world.set_control_config(
        run_systems={
            STRATEGY: world.hook_entry(
                price_date_timezone="Europe/London", price_date_cutoff="16:30"
            )
        },
        order_generator={STRATEGY: generator_entry()},
    )
    world.write_bands(written_at)

    problem = world.problem(datetime.datetime(2026, 12, 9, 18, 0, tzinfo=LONDON))
    if accepted:
        assert problem is None
    else:
        assert_refused(
            problem,
            "the cutoff of session 2026-12-09 at 16:30 Europe/London",
            "2026-12-09 11:30:00",
        )


def test_the_stamp_zone_is_read_through_run_system_afts3(world):
    # One stamp_zone() serves the hook and this check (no second definition here)
    assert "stamp_zone" not in vars(band_age)
    world.write_bands("2026-12-09 18:00:00")

    world.stamp_zone = NEW_YORK
    assert world.problem() is None

    # The same naive stamp read in Singapore is 05:00 New York time, before the cutoff
    world.stamp_zone = SINGAPORE
    assert_refused(world.problem(), "GAS_US band dated 2026-12-09 18:00:00")


def test_the_example_control_config_is_checked(world):
    example = yaml.safe_load(
        (EXAMPLES / "private_control_config.yaml.example").read_text()
    )
    entry = example["process_configuration_methods"]["run_systems"][STRATEGY]
    entry["afts3_root"] = str(world.afts3_root)
    world.write_control_config(yaml.safe_dump(example))

    world.write_bands(FRESH_IN[NEW_YORK])
    assert world.problem() is None
    assert afts3_strategies(world.data) == {STRATEGY: entry}

    # A day later, before that day's hook run
    world.write_band("US10", "2026-12-10 09:00:00")
    assert_refused(
        world.problem(new_york("2026-12-10 17:30")),
        "GAS_US band dated 2026-12-09 17:30:00",
        "US10 band dated 2026-12-10 09:00:00",
    )


def test_afts3_strategies_reads_the_entries_as_run_systems_does(world):
    world.set_control_config(
        run_systems={
            STRATEGY: world.hook_entry(frequency=60),
            OTHER_AFTS3_STRATEGY: world.hook_entry(),
            CLASSIC_STRATEGY: dict(object=CLASSIC, max_executions=1),
        },
        order_generator={STRATEGY: generator_entry()},
    )

    strategies = afts3_strategies(world.data)
    assert strategies == {
        STRATEGY: world.hook_entry(frequency=60),
        OTHER_AFTS3_STRATEGY: world.hook_entry(),
    }
    # A copy: the caller cannot change what the next read returns
    strategies[STRATEGY]["afts3_root"] = "/elsewhere"
    assert afts3_strategies(world.data)[STRATEGY]["afts3_root"] == str(world.afts3_root)

    # The arguments the hook gets are those pysystemtrade's run_systems passes it
    # (object, max_executions and frequency are the run process's)
    hook_class, kwargs = get_class_object_and_other_arguments(
        world.data, STRATEGY, "run_systems"
    )
    assert hook_class is run_system_afts3.runSystemAFTS3
    assert "frequency" not in kwargs
    assert band_age.hook_arguments(afts3_strategies(world.data)[STRATEGY]) == kwargs


@pytest.mark.parametrize("stale", [OTHER_AFTS3_STRATEGY, STRATEGY])
def test_every_afts3_strategy_is_checked(world, stale):
    # afts3_other sorts first: each of the two is the stale one in turn
    fresh = STRATEGY if stale == OTHER_AFTS3_STRATEGY else OTHER_AFTS3_STRATEGY
    world.set_control_config(
        run_systems={
            STRATEGY: world.hook_entry(),
            OTHER_AFTS3_STRATEGY: world.hook_entry(),
        },
        order_generator={
            STRATEGY: generator_entry(),
            OTHER_AFTS3_STRATEGY: generator_entry(),
        },
    )
    world.write_bands(FRESH_IN[NEW_YORK], strategy=fresh)
    world.write_bands("2026-12-08 17:30:00", strategy=stale, instruments=["GAS_US"])

    problem = assert_refused(
        world.problem(),
        "%s: GAS_US band dated 2026-12-08 17:30:00" % stale,
        "SP500_micro has no band",
        "US10 has no band",
    )
    assert "%s:" % fresh not in problem


def test_every_problem_is_named_with_what_to_do(world):
    world.write_band("GAS_US", "2026-12-08 17:30:00")
    world.write_band("SP500_micro", "2026-12-09 16:00:00")

    assert_refused(
        world.problem(),
        "%s: GAS_US band dated 2026-12-08 17:30:00, before the cutoff; "
        "SP500_micro band dated 2026-12-09 16:00:00, before the cutoff; "
        "US10 has no band (the cutoff of session 2026-12-09 at 17:00 "
        "America/New_York is 2026-12-09 17:00:00 in the stamp zone "
        "America/New_York" % STRATEGY,
        "run step 7",
        "docs/runbooks/pst-daily-cycle.md",
    )


def test_a_stale_band_held_outside_the_config_is_refused(world):
    # The order generator trades every band the strategy holds, not only the config's
    world.write_bands(FRESH_IN[NEW_YORK])
    world.write_band("MES_retired", "2026-12-08 17:30:00")
    assert_refused(world.problem(), "MES_retired band dated 2026-12-08 17:30:00")


def test_a_fresh_band_held_outside_the_config_passes(world):
    world.write_bands(FRESH_IN[NEW_YORK])
    world.write_band("MES_retired", FRESH_IN[NEW_YORK])
    assert world.problem() is None


def test_an_order_generator_strategy_without_a_run_systems_entry_is_refused(world):
    # Its bands are traded, but nothing says where they come from or when
    world.set_control_config(
        run_systems={STRATEGY: world.hook_entry()},
        order_generator={STRATEGY: generator_entry(), "unlisted": generator_entry()},
    )
    world.write_bands(FRESH_IN[NEW_YORK])

    assert_refused(
        world.problem(),
        "unlisted: in run_strategy_order_generator but not in run_systems",
    )


def test_no_afts3_strategy_passes(world):
    world.set_control_config(
        run_systems={CLASSIC_STRATEGY: dict(object=CLASSIC, max_executions=1)},
        order_generator={CLASSIC_STRATEGY: generator_entry()},
    )
    assert afts3_strategies(world.data) == {}
    assert world.problem() is None


# Fail closed: what cannot be read is a refusal, never a pass


@pytest.mark.parametrize(
    "config_text, fragment",
    [
        (None, "could not read the AFTS3 config"),
        ("instruments: {}\n", "has no 'instruments' mapping"),
        ("[unclosed\n", "could not read the AFTS3 config"),
    ],
    ids=["missing", "no-instruments", "not-yaml"],
)
def test_an_unreadable_afts3_config_is_refused(world, config_text, fragment):
    path = world.afts3_root / CONFIG
    if config_text is None:
        path.unlink()
    else:
        path.write_text(config_text)
    world.write_bands(FRESH_IN[NEW_YORK])

    assert_refused(world.problem(), "%s: could not check" % STRATEGY, fragment)


@pytest.mark.parametrize(
    "entry_change, fragment",
    [
        (dict(afts3_root="relative/afts3"), "is not an absolute path"),
        (dict(afts3_root=None), "afts3_root"),
        (dict(no_such_key=1), "no_such_key"),
        (dict(price_date_timezone="Mars/Olympus"), "is not a known time zone"),
        (dict(price_date_cutoff=1020), "is not a 24-hour time"),
    ],
    ids=["relative-root", "no-root", "unknown-key", "bad-zone", "bad-cutoff"],
)
def test_a_bad_strategy_entry_is_refused(world, entry_change, fragment):
    entry = world.hook_entry()
    for key, value in entry_change.items():
        if value is None:
            entry.pop(key)
        else:
            entry[key] = value
    world.set_control_config(
        run_systems={STRATEGY: entry}, order_generator={STRATEGY: generator_entry()}
    )
    world.write_bands(FRESH_IN[NEW_YORK])

    assert_refused(world.problem(), "%s: could not check" % STRATEGY, fragment)


def test_an_entry_that_is_not_a_mapping_is_refused(world):
    world.write_control_config(
        "process_configuration_methods:\n  run_systems:\n    %s:\n" % STRATEGY
    )
    assert_refused(
        world.problem(),
        "%s: its run_systems entry is not a mapping (None), %s"
        % (STRATEGY, CANNOT_TELL),
    )
    # Its own error, not the targets file's
    with pytest.raises(band_age.BandAgeError) as raised:
        afts3_strategies(world.data)
    assert not isinstance(raised.value, AFTS3TargetsError)


def test_a_control_config_that_cannot_be_read_is_refused(world, monkeypatch):
    def unreadable():
        raise Exception("Problem reading control config: disk error")

    monkeypatch.setattr(control_process, "get_control_config", unreadable)
    world.write_bands(FRESH_IN[NEW_YORK])

    assert_refused(
        world.problem(),
        "could not read the strategies of run_systems and "
        "run_strategy_order_generator (Exception: Problem reading control config",
    )


def test_an_unparseable_private_control_config_lists_no_strategy_to_trade(world):
    # pysystemtrade reads it as missing (get_private_config_as_dict prints that it is
    # 'missing or misconfigured') and runs on the defaults, which list no strategy for
    # either process: nothing to check, and nothing for the order generator to trade
    world.write_control_config("process_configuration_methods: [unclosed\n")
    world.write_bands("2026-12-08 17:30:00")

    assert get_list_of_strategies_for_process(world.data, "run_systems") == []
    assert (
        get_list_of_strategies_for_process(world.data, "run_strategy_order_generator")
        == []
    )
    assert world.problem() is None


def test_an_unreadable_band_is_refused(world):
    world.data.db_optimal_position = BandsOnly(
        dict(
            GAS_US=buffered(naive(FRESH_IN[NEW_YORK])),
            SP500_micro=OSError("parquet file truncated"),
            US10=buffered(naive(FRESH_IN[NEW_YORK])),
        )
    )
    assert_refused(
        world.problem(),
        "SP500_micro band could not be read (OSError: parquet file truncated)",
    )


def test_a_band_list_that_cannot_be_read_is_refused(world):
    world.data.db_optimal_position = BandsOnly(
        {}, list_error=OSError("store not mounted")
    )
    assert_refused(
        world.problem(),
        "%s: could not check" % STRATEGY,
        "OSError: store not mounted",
    )


def test_a_band_that_is_not_buffered_is_refused(world):
    world.write_bands(FRESH_IN[NEW_YORK], instruments=["GAS_US", "SP500_micro"])
    world.write_band(
        "US10", simpleOptimalPosition(date=naive(FRESH_IN[NEW_YORK]), position=1.0)
    )
    assert_refused(
        world.problem(),
        "US10 band is a simpleOptimalPosition, not a bufferedOptimalPositions",
    )


@pytest.mark.parametrize(
    "date",
    [
        None,
        pd.NaT,
        datetime.datetime(2026, 12, 9, 17, 30, tzinfo=NEW_YORK),
        pd.Timestamp("2026-12-09 17:30", tz="UTC"),
        datetime.date(2026, 12, 10),
        "2026-12-09 17:30:00",
    ],
    ids=repr,
)
def test_a_band_without_a_usable_date_is_refused(world, date):
    world.data.db_optimal_position = BandsOnly(
        dict(
            GAS_US=buffered(naive(FRESH_IN[NEW_YORK])),
            SP500_micro=buffered(date),
            US10=buffered(naive(FRESH_IN[NEW_YORK])),
        )
    )
    assert_refused(
        world.problem(),
        "SP500_micro band date %r is not a time without a zone" % (date,),
    )


def test_a_clock_without_a_zone_is_refused(world):
    world.write_bands(FRESH_IN[NEW_YORK])
    assert_refused(
        world.problem(datetime.datetime(2026, 12, 9, 19, 0)), "has no time zone"
    )


def test_a_stamp_zone_that_cannot_be_read_is_refused(world, monkeypatch):
    def broken():
        raise OSError("no /etc/localtime")

    monkeypatch.setattr(run_system_afts3, "stamp_zone", broken)
    world.write_bands(FRESH_IN[NEW_YORK])
    assert_refused(world.problem(), "OSError: no /etc/localtime")


def test_the_check_adds_only_the_band_store_and_process_control(world):
    # What a real dataBlob opens for the check: run_guarded closes it afterwards
    world.write_bands(FRESH_IN[NEW_YORK])
    assert world.problem() is None
    assert set(world.data.added) == {
        "parquetOptimalPositionData",
        "mongoControlProcessData",
    }
    assert world.data.closed == 0


def test_the_process_names_are_pysystemtrade_s():
    from sysproduction import update_strategy_orders, update_system_backtests

    assert band_age.RUN_SYSTEMS == update_system_backtests.process_name
    assert band_age.ORDER_GENERATOR == update_strategy_orders.process_name
