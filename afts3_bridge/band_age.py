"""
Band-age check before the order generator trades the AFTS3 bands (spec section 6.7)

The order generator trades the last band run_systems wrote for each instrument, however
old. A refused or skipped hook run (daily-cycle step 7) writes no band, so the order
generator would trade the previous session's bands. run_guarded therefore starts
update_strategy_orders and run_strategy_order_generator only if stale_band_problem
finds nothing.

For each strategy whose run_systems object resolves, as run_systems resolves it, to the
AFTS3 hook or a subclass, the band of every instrument of its AFTS3 config, and of
every other instrument the strategy holds a band for, must be a
bufferedOptimalPositions dated at or after the cutoff of the expected session (the
last Monday to Friday whose cutoff, price_date_cutoff in price_date_timezone, the
hook's keys and defaults, had passed at the time now) and not after the time now. The
hook stamps a band with the naive machine-local time it was written, so both are read
in the stamp zone (run_system_afts3.stamp_zone). No holiday calendar: on an exchange
holiday the hook refuses, so this check does too until the next session.

Anything that cannot be read or checked refuses, and so does a run_systems object that
does not resolve to a class (run_systems cannot run it, so it writes no band). A
strategy whose object resolves to another class is not checked; one the order
generator trades without any run_systems entry is refused.

The check runs when the process starts. run_strategy_order_generator then waits for
its start time (processToRun) and trades hours later, on the bands it finds then: start
it only after step 7 has written this session's bands, inside its start window.
"""

import datetime
import inspect

import pandas as pd

from syscore.exceptions import missingData
from syscore.objects import resolve_function
from sysdata.data_blob import dataBlob
from sysobjects.production.optimal_positions import bufferedOptimalPositions
from sysobjects.production.tradeable_object import instrumentStrategy
from sysproduction.data.control_process import (
    get_list_of_strategies_for_process,
    get_strategy_class_object_config,
)
from sysproduction.data.optimal_positions import dataOptimalPositions

from afts3_bridge import run_system_afts3
from afts3_bridge.targets import (
    expected_session_date,
    price_date_cutoff_time,
    price_date_zone,
    read_hook_strategy_config,
)

# pysystemtrade's process names (sysproduction.update_system_backtests and
# sysproduction.update_strategy_orders)
RUN_SYSTEMS = "run_systems"
ORDER_GENERATOR = "run_strategy_order_generator"
# Keys of a run_systems entry that the run process uses and the strategy object never
# gets (syscontrol.strategy_tools.get_class_object_and_other_arguments)
RUN_PROCESS_KEYS = ("object", "max_executions", "frequency")

WHAT_TO_DO = (
    "The order generator trades each instrument's last band however old: run step 7 "
    "(update_system_backtests, the hook) after the session's cutoff and start this "
    "process again; never edit a band. See step 9 of the AFTS3 runbook "
    "docs/runbooks/pst-daily-cycle.md"
)


class BandAgeError(Exception):
    pass


def afts3_strategies(data: dataBlob) -> dict[str, dict]:
    """
    The strategies whose run_systems object resolves to the AFTS3 hook or a subclass,
    each with a copy of its entry, read as run_systems reads them (the control config,
    private one included). Raises BandAgeError, naming them, for entries that cannot be
    told apart from the hook's
    """
    hooks, problems = _run_systems_hooks(data)
    if len(problems) > 0:
        raise BandAgeError("; ".join(problems))

    return {strategy_name: dict(entry) for strategy_name, (_, entry) in hooks.items()}


def _run_systems_hooks(data: dataBlob) -> tuple[dict, list[str]]:
    # strategy name -> (hook class, entry) for the AFTS3 strategies, and a problem for
    # each entry whose object does not resolve to a class
    hooks = {}
    problems = []
    for strategy_name in get_list_of_strategies_for_process(data, RUN_SYSTEMS):
        entry = get_strategy_class_object_config(data, RUN_SYSTEMS, strategy_name)
        try:
            strategy_class = _resolved_class(entry)
        except BandAgeError as e:
            problems.append(
                "%s: %s, so the check cannot tell whether it writes AFTS3 bands"
                % (strategy_name, e)
            )
            continue
        if issubclass(strategy_class, run_system_afts3.runSystemAFTS3):
            hooks[strategy_name] = (strategy_class, entry)

    return hooks, problems


def _resolved_class(entry) -> type:
    # As syscontrol.strategy_tools.get_class_object_and_other_arguments resolves it:
    # resolve_function gives None for a missing name and raises for a missing module
    if not isinstance(entry, dict):
        raise BandAgeError("its %s entry is not a mapping (%r)" % (RUN_SYSTEMS, entry))
    if "object" not in entry:
        raise BandAgeError("its %s entry has no object" % RUN_SYSTEMS)

    path = entry["object"]
    try:
        resolved = resolve_function(path)
    except Exception as e:
        raise BandAgeError(
            "object %r does not resolve (%s: %s)" % (path, type(e).__name__, e)
        ) from e
    if not inspect.isclass(resolved):
        raise BandAgeError(
            "object %r does not resolve to a class (%r)" % (path, resolved)
        )

    return resolved


def hook_arguments(entry: dict) -> dict:
    """The keyword arguments run_systems passes the hook for this entry"""
    return {key: value for key, value in entry.items() if key not in RUN_PROCESS_KEYS}


def stale_band_problem(data: dataBlob, now: datetime.datetime) -> str | None:
    """
    Why the order generator must not trade the AFTS3 bands at the time now (aware),
    naming each strategy, instrument, band date and cutoff; None when every band is
    fresh
    """
    try:
        hooks, entry_problems = _run_systems_hooks(data)
        unchecked = _order_generator_strategies_outside_run_systems(data)
    except Exception as e:
        return (
            "Band-age check refused: could not read the strategies of %s and %s "
            "(%s: %s). %s"
            % (RUN_SYSTEMS, ORDER_GENERATOR, type(e).__name__, e, WHAT_TO_DO)
        )

    problems = entry_problems + [
        "%s: in %s but not in %s, so the age of its bands cannot be checked"
        % (strategy_name, ORDER_GENERATOR, RUN_SYSTEMS)
        for strategy_name in unchecked
    ]
    for strategy_name, (hook_class, entry) in sorted(hooks.items()):
        problem = _strategy_problem(data, strategy_name, hook_class, entry, now)
        if problem is not None:
            problems.append(problem)

    if len(problems) == 0:
        return None

    return "Band-age check refused: %s. %s" % ("; ".join(problems), WHAT_TO_DO)


def _order_generator_strategies_outside_run_systems(data: dataBlob) -> list[str]:
    in_run_systems = set(get_list_of_strategies_for_process(data, RUN_SYSTEMS))
    return sorted(
        set(get_list_of_strategies_for_process(data, ORDER_GENERATOR)) - in_run_systems
    )


def _strategy_problem(
    data: dataBlob,
    strategy_name: str,
    hook_class: type,
    entry: dict,
    now: datetime.datetime,
) -> str | None:
    try:
        # The hook built as run_systems builds it, so its defaults and its rules for
        # afts3_root and the AFTS3 config apply here too
        hook = hook_class(data, strategy_name, **hook_arguments(entry))
        instruments = read_hook_strategy_config(
            hook.afts3_root, hook.afts3_config_filename
        ).instruments
        timezone = hook.price_date_timezone
        cutoff = hook.price_date_cutoff
        session = expected_session_date(now, timezone, cutoff)
        zone = run_system_afts3.stamp_zone()
        now_in_stamp_zone = now.astimezone(zone).replace(tzinfo=None)
        cutoff_in_stamp_zone = (
            datetime.datetime.combine(
                session,
                price_date_cutoff_time(cutoff),
                tzinfo=price_date_zone(timezone),
            )
            .astimezone(zone)
            .replace(tzinfo=None)
        )
        cutoff_basis = (
            "the cutoff of session %s at %s %s is %s in the stamp zone %s"
            % (
                session.isoformat(),
                cutoff,
                timezone,
                cutoff_in_stamp_zone,
                run_system_afts3.stamp_zone_name(zone, session, timezone),
            )
        )
        data_optimal_positions = dataOptimalPositions(data)
        held = data_optimal_positions.get_list_of_instruments_for_strategy_with_optimal_position(
            strategy_name
        )
    except Exception as e:
        return "%s: could not check (%s: %s)" % (strategy_name, type(e).__name__, e)

    problems = []
    # The order generator trades every band the strategy holds, not only the config's
    for instrument_code in sorted(set(instruments) | set(held)):
        problem = _band_problem(
            data_optimal_positions,
            instrumentStrategy(
                strategy_name=strategy_name, instrument_code=instrument_code
            ),
            cutoff_in_stamp_zone,
            now_in_stamp_zone,
        )
        if problem is not None:
            problems.append(problem)

    if len(problems) == 0:
        return None

    return "%s: %s (%s)" % (strategy_name, "; ".join(problems), cutoff_basis)


def _band_problem(
    data_optimal_positions: dataOptimalPositions,
    instrument_strategy: instrumentStrategy,
    cutoff_in_stamp_zone: datetime.datetime,
    now_in_stamp_zone: datetime.datetime,
) -> str | None:
    instrument_code = instrument_strategy.instrument_code
    try:
        band = (
            data_optimal_positions.get_current_optimal_position_for_instrument_strategy(
                instrument_strategy
            )
        )
    except missingData:
        return "%s has no band" % instrument_code
    except Exception as e:
        return "%s band could not be read (%s: %s)" % (
            instrument_code,
            type(e).__name__,
            e,
        )

    if not isinstance(band, bufferedOptimalPositions):
        return "%s band is a %s, not a bufferedOptimalPositions" % (
            instrument_code,
            type(band).__name__,
        )

    # The hook writes datetime.datetime.now(): naive, machine-local. pandas' NaT is a
    # datetime too
    date = band.date
    if (
        not isinstance(date, datetime.datetime)
        or pd.isna(date)
        or date.tzinfo is not None
    ):
        return "%s band date %r is not a time without a zone, as the hook writes it" % (
            instrument_code,
            date,
        )

    if date < cutoff_in_stamp_zone:
        return "%s band dated %s, before the cutoff" % (instrument_code, date)

    # Only a clock set back, or a stamp zone moved west, since it was written
    if date > now_in_stamp_zone:
        return "%s band dated %s, after the time now %s in the stamp zone" % (
            instrument_code,
            date,
            now_in_stamp_zone,
        )

    return None
