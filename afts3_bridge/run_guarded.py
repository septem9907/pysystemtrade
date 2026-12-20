"""
Start a pysystemtrade process only after its checks pass: the stamp zone, the
paper-account guard (FR-I12) and, for the processes that trade the bands run_systems
wrote, the band-age check and the position check

    python -m afts3_bridge.run_guarded <process>

<process> is update_historical_prices, the price update that writes the price stamps,
or update_strategy_orders, run_strategy_order_generator or run_stack_handler, the
scheduled and runbook processes that create or send orders. run_stack_handler starts
the bridge's afts3_bridge.guarded_stack_handler.run_stack_handler: pysystemtrade's stack
handler with the guard repeated on the handler's own connection (first, every
<frequency> minutes while not paused, and before the clean-up on completion). Run from
the pysystemtrade checkout with the Gateway and MongoDB running.

The steps, each stopping the run on a refusal: the stamp zone (price_stamp_timezone in
the private config must name a known zone whose UTC offset is the local zone's,
run_system_afts3.stamp_zone, at the time now and at 00:00 UTC of every day 400 days
either side, targets.stamp_zone_check_instants; config only, before any connection); the
paper-account guard; then, for update_strategy_orders and run_strategy_order_generator
only, the band-age check (afts3_bridge.band_age: every AFTS3 band written at or after
its session's cutoff, since the order generator trades the last band however old) and
then the position check (afts3_bridge.position_integrity: every strategy and contract
position file good, and the two sums equal for each instrument, since pysystemtrade
reads a damaged position file as 0 and can record a fill on one side only; a fill
missing from both records passes, and shows only against the Gateway's positions);
then the process. The guard and the two checks each run on their own dataBlob, closed
before the next step, so that the guard's IB client id is released. On a pass the
process runs in this Python process, so it reads the private config (ib_port,
broker_account, parquet_store) and the control config from the same place the checks
did, and stamps prices in the zone the stamp-zone check saw. Until
PAPER_ACCOUNT_PREFIXES is confirmed the guard refuses every process,
update_historical_prices included.

Exits 1 without starting the process when a check refuses or its config or dataBlob
cannot be set up, when the process path does not resolve to a function, and on --help,
a usage error or an unknown process; 0 when the process returns; an exception from the
position check is a refusal too, one from another check (other than its refusal) or
from the process propagates; the bridge's stack handler raises after a day its guard
refused, so that day exits non-zero too. The
checks run once, at the start: a local zone that changes while a process runs is not
seen, nor a Gateway session that changes while update_historical_prices,
update_strategy_orders or run_strategy_order_generator runs. The stack handler, which
runs all day, repeats the guard on its own connection (guarded_stack_handler: it starts
only under process-control GO; a refusal sets STOP and ends it, sending nothing more;
its residuals: the guard runs between methods, not inside one, not while the owner has
the process paused except before the clean-up, and whether a Gateway restart reaches it
as an empty account list before another method fails on the closed connection is not
measured). Comparing the days around the time now refuses a local zone with
price_stamp_timezone's offset today but other daylight-saving rules (America/Panama for
America/New_York in winter); a zone that differs only for hours between those
midnights, around a daylight-saving change, passes. Nor are the bands and the positions
seen at trade time: run_strategy_order_generator waits for its start time (processToRun,
20:10 machine-local by default) and then trades the bands and the positions it finds, so
a launch before the session's cutoff passes on the previous session's bands even if that
session's step 7 is refused before the trade, and a position file damaged after the
launch is read as 0. Start it only after step 7 has written this session's bands, inside
its start window (a check at trade time is a Stage D item). update_strategy_orders
trades at once. The stack handler's rolls read the contract positions without the
position check. pysystemtrade's interactive tools are not
guarded: interactive_order_stack's menus 12 and 16 send orders to IB, 15 creates orders
for execution and 42 (the end-of-day process under menu 4) cancels the unfilled broker
orders through the tool's own connection, so the AFTS3 runbook allows only menu 0 and,
under menu 4, 40 and 41; interactive_manual_check_historical_prices downloads prices
from IB and writes stamps with neither the zone check nor the guard (the AFTS3 runbook
runs it only in the shell where the guarded update_historical_prices has just passed,
or with TZ=<price_stamp_timezone>). Nor are the bootstrap's seed_price_data_from_IB,
which writes stamps too, and pysystemtrade's scheduled run_daily_prices_updates
guarded.
"""

import argparse
import sys
from typing import Callable, Sequence

from syscore.constants import arg_not_supplied
from syscore.objects import resolve_function
from sysdata.config.configdata import Config
from sysdata.config.production_config import get_production_config
from sysdata.data_blob import dataBlob
from syslogging.logger import get_logger

from afts3_bridge import run_system_afts3
from afts3_bridge.band_age import stale_band_problem
from afts3_bridge.check_paper_account import _close
from afts3_bridge.paper_guard import PaperAccountError, require_paper_account
from afts3_bridge.position_integrity import (
    REFUSAL,
    position_files,
    position_integrity_problem,
)
from afts3_bridge.targets import AFTS3TargetsError, stamp_zone_check_instants

# The scheduled and runbook pysystemtrade processes that write the price stamps or
# create or send orders; the stack handler, which sends orders all day, is the
# bridge's, which repeats the guard while it runs
GUARDED_PROCESSES: dict[str, str] = {
    "update_historical_prices": "sysproduction.update_historical_prices.update_historical_prices",
    "update_strategy_orders": "sysproduction.update_strategy_orders.update_strategy_orders",
    "run_strategy_order_generator": "sysproduction.run_strategy_order_generator.run_strategy_order_generator",
    "run_stack_handler": "afts3_bridge.guarded_stack_handler.run_stack_handler",
}

# The processes that trade from the recorded positions to the optimal positions
# run_systems wrote, so both the band-age check and the position check run for them; the
# stack handler only sends orders already on the stack, and the price update trades
# nothing
BAND_AGE_PROCESSES: tuple[str, ...] = (
    "update_strategy_orders",
    "run_strategy_order_generator",
)


GUARD_LOG_NAME = "AFTS3-Run-Guarded"
POSITION_LOG_NAME = "AFTS3-Position-Check"


def guard_data_blob() -> dataBlob:
    return dataBlob(log_name=GUARD_LOG_NAME)


def band_age_data_blob() -> dataBlob:
    return dataBlob(log_name="AFTS3-Band-Age")


def position_data_blob() -> dataBlob:
    return dataBlob(log_name=POSITION_LOG_NAME)


def main(
    argv: Sequence[str] = arg_not_supplied,
    data_factory: Callable[[], dataBlob] = guard_data_blob,
    resolve: Callable[[str], Callable[[], object]] = resolve_function,
    band_age_data_factory: Callable[[], dataBlob] = band_age_data_blob,
    position_data_factory: Callable[[], dataBlob] = position_data_blob,
    config_factory: Callable[[], Config] = get_production_config,
) -> int:
    if argv is arg_not_supplied:
        argv = sys.argv[1:]
    try:
        args = _parse_args(argv)
    except SystemExit:
        # Exit 0 must mean the checks passed and the process ran: --help and usage
        # errors exit 1
        return 1

    # Each step returns why the process must not start, or None. The stamp zone
    # needs the config only, so a refusal there opens no IB connection
    zone_name, refusal = _stamp_zone_step(config_factory)
    if refusal is None:
        refusal = _paper_guard_step(data_factory)
    creates_orders = args.process in BAND_AGE_PROCESSES
    positions_passed = None
    if refusal is None and creates_orders:
        refusal = _band_age_step(band_age_data_factory)
    if refusal is None and creates_orders:
        positions_passed, refusal = _position_step(position_data_factory)
    if refusal is not None:
        print("FAIL: %s" % refusal)
        return 1

    path = GUARDED_PROCESSES[args.process]
    process = resolve(path)
    if not callable(process):
        # resolve_function returns None for a missing attribute: never print PASS
        # "starting" for a process that cannot start
        print(
            "FAIL: %s does not resolve to a function (%r): nothing started"
            % (path, process)
        )
        return 1

    passed = "the local time zone matches price_stamp_timezone %s" % zone_name
    if creates_orders:
        passed += (
            ", the Gateway session is on paper accounts only, no AFTS3 band is older "
            "than its session's cutoff%s" % positions_passed
        )
    else:
        passed += " and the Gateway session is on paper accounts only"
    # Flushed, so the line comes before the process's own output in a piped log
    print("PASS: %s; starting %s" % (passed, args.process), flush=True)
    process()
    return 0


def _stamp_zone_step(config_factory: Callable[[], Config]) -> tuple:
    # (price_stamp_timezone, None) on a pass, (None, why) on a refusal
    try:
        # The hook's clock, so a test sets one clock for every step
        zone_name = run_system_afts3.require_stamp_zone(
            config_factory, stamp_zone_check_instants(run_system_afts3.utc_now())
        )
    except AFTS3TargetsError as e:
        refusal = str(e)
        # critical log will send email; there is no dataBlob yet
        get_logger(GUARD_LOG_NAME).critical(refusal)
        return None, refusal

    return zone_name, None


def _paper_guard_step(data_factory: Callable[[], dataBlob]) -> str | None:
    try:
        data = data_factory()
    except Exception as e:
        return "could not set up pysystemtrade's data (%s: %s)" % (
            type(e).__name__,
            e,
        )

    try:
        require_paper_account(data)
    except PaperAccountError as e:
        return str(e)
    finally:
        # Releases the guard's IB client id before the process takes its own
        _close(data)

    return None


def _band_age_step(data_factory: Callable[[], dataBlob]) -> str | None:
    try:
        data = data_factory()
    except Exception as e:
        return (
            "could not set up pysystemtrade's data for the band-age check (%s: %s)"
            % (type(e).__name__, e)
        )

    try:
        # The hook's clock, so a test sets one clock for both
        problem = stale_band_problem(data, run_system_afts3.utc_now())
        if problem is not None:
            # critical log will send email
            data.log.critical(problem)
    finally:
        _close(data)

    return problem


def _position_step(data_factory: Callable[[], dataBlob]) -> tuple:
    # (the end of the PASS line, None) on a pass, (None, why) on a refusal
    try:
        data = data_factory()
    except Exception as e:
        refusal = (
            "could not set up pysystemtrade's data for the position check (%s: %s)"
            % (type(e).__name__, e)
        )
        # critical log will send email; there is no dataBlob
        get_logger(POSITION_LOG_NAME).critical(refusal)
        return None, refusal

    passed = None
    try:
        try:
            problem = position_integrity_problem(data)
            if problem is None:
                passed = _positions_passed(data)
        except Exception as e:
            # The check refuses on its own errors: an error in the check itself must
            # not start the process either
            problem = REFUSAL % ("the check failed (%s: %s)" % (type(e).__name__, e))
        if problem is not None:
            # critical log will send email
            data.log.critical(problem)
    finally:
        _close(data)

    return passed, problem


def _positions_passed(data: dataBlob) -> str:
    # Position folders that are lost look like the first cycle, so a pass without a
    # file must not read like a check of the files
    if len(position_files(data)) == 0:
        return " and there is no position file yet (first cycle)"

    return ", every position file can be read and strategy and contract positions agree"


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m afts3_bridge.run_guarded",
        description="Check the stamp zone (price_stamp_timezone) and run the "
        "paper-account guard and, for the processes that trade the AFTS3 bands, the "
        "band-age check and the position check, then the pysystemtrade process. Exit 0 "
        "only when the checks passed and the process returned; 1 otherwise, including "
        "--help and usage errors.",
    )
    parser.add_argument(
        "process",
        choices=list(GUARDED_PROCESSES),
        help="the process to start once the checks have passed: the price update "
        "or an order process",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
