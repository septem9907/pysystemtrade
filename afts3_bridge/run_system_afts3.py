"""Derived from pysystemtrade (https://github.com/pst-group/pysystemtrade), GPL-3.0. Modified by septem9907 for AFTS3.

run_systems hook for a strategy whose positions come from AFTS3 (FR-I10)

Configured per strategy in private control config in place of runSystemClassic (see
afts3_bridge/examples). run_backtest:

1. the paper-account guard;
2. strategy capital and base currency, as runSystemClassic gets them (USD only);
3. the AFTS3 config's instruments; pysystemtrade must hold no optimal position for
   this strategy outside them, since the order generator trades every one it holds;
   with the freshness keys, the stamp zone: price_stamp_timezone in the private
   config must name a known zone with the process's local UTC offset at the time now
   and at 00:00 UTC of every day 400 days either side;
4. 'afts3 pst positions' in the AFTS3 checkout, writing a targets file;
5. the file is checked against pysystemtrade's own data: the strategy's instruments,
   each price date and price equal to the latest daily adjusted price, the capital,
   and the SHA-256 of the config; then the stamp zone again, at each instrument's last
   adjusted-price stamp read in price_stamp_timezone, so a stamp from the other side
   of a daylight-saving change is checked at its own offset; then each last stamp
   against the wall clock, which catches a store stale for every instrument
   (price_date_timezone, price_date_cutoff, max_price_age_business_days);
6. the file is kept in the strategy's backtest directory (audit trail);
7. one bufferedOptimalPositions per instrument, written as updated_buffered_positions
   does.

Any failure is logged as critical and raised; before step 7 nothing is written. If a
failure follows step 6, the kept file is renamed *_afts3_targets.partial.json. No
backtest is stored, so pysystemtrade's backtest tools and strategy report do not work
for this strategy (afts3_bridge.report replaces the report). The dataBlob, which
pysystemtrade creates for this object alone, is closed at the end of every run.
"""

import datetime
import math
import os
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Sequence

import numpy as np
import pandas as pd
from dateutil import tz

from syscore.exceptions import missingData
from syscore.fileutils import get_resolved_pathname
from syscore.pandas.frequency import resample_prices_to_business_day_index
from sysdata.config.configdata import Config
from sysdata.data_blob import dataBlob
from sysobjects.production.optimal_positions import bufferedOptimalPositions
from sysobjects.production.tradeable_object import instrumentStrategy
from sysproduction.data.backtest import (
    ensure_backtest_directory_exists,
    get_backtest_directory_for_strategy,
)
from sysproduction.data.capital import dataCapital
from sysproduction.data.contracts import dataContracts
from sysproduction.data.currency_data import dataCurrency
from sysproduction.data.optimal_positions import dataOptimalPositions
from sysproduction.data.prices import diagPrices

from afts3_bridge.paper_guard import PaperAccountError, require_paper_account
from afts3_bridge.targets import (
    BASE_CURRENCY,
    PRICE_STAMP_TIMEZONE,
    AFTS3TargetsError,
    audit_file_name,
    business_days,
    check_price_stamps_fresh,
    check_targets_capital,
    check_targets_config_sha256,
    check_targets_prices,
    expected_session_date,
    expected_stamp_date,
    max_price_age,
    partial_audit_file_name,
    price_date_cutoff_time,
    price_date_zone,
    read_hook_strategy_config,
    read_targets_file,
    run_targets_command,
    stamp_instants,
    stamp_zone_check_instants,
    stamp_zone_problem,
    stamp_zone_refusal,
    targets_command,
    validate_targets_for_strategy,
)

TEMP_TARGETS_FILENAME = "afts3_targets.json"


class runSystemAFTS3(object):
    def __init__(
        self,
        data: dataBlob,
        strategy_name: str,
        afts3_config_filename: str,
        afts3_root: str,
        timeout_seconds: float = 120.0,
        # 17:00 New York ends the CME Globex day of MES, ZN and NG, after which that
        # session's daily price is complete
        price_date_timezone: str = "America/New_York",
        price_date_cutoff: str = "17:00",
        max_price_age_business_days: int = 0,
    ):
        self.data = data
        self.strategy_name = strategy_name
        self.afts3_config_filename = afts3_config_filename
        self.afts3_root = afts3_root
        # checked when the hook runs, so a bad value is logged as critical
        self.timeout_seconds = timeout_seconds
        self.price_date_timezone = price_date_timezone
        self.price_date_cutoff = price_date_cutoff
        self.max_price_age_business_days = max_price_age_business_days
        self._written = []
        self._audit_filename = None
        self._price_stamp_timezone = None

    ## DO NOT CHANGE THE NAME OF THIS FUNCTION; run_systems CALLS IT
    def run_backtest(self):
        self._written = []
        self._audit_filename = None
        self._price_stamp_timezone = None
        try:
            self._run_backtest()
        except PaperAccountError:
            # the guard has already logged its refusal as critical
            raise
        except Exception as e:
            # critical log will send email
            self.data.log.critical(
                "AFTS3 hook for strategy %s failed (%s: %s); optimal positions "
                "written before the failure: %s; targets file: %s"
                % (
                    self.strategy_name,
                    type(e).__name__,
                    e,
                    ", ".join(self._written) if len(self._written) > 0 else "none",
                    self._mark_targets_file_partial(),
                )
            )
            raise
        finally:
            self._close_data()

    def _run_backtest(self):
        data = self.data
        require_paper_account(data)

        capital = self._get_capital_in_base_currency()
        timeout_seconds = self._get_timeout_seconds()
        max_age = self._check_freshness_config()
        strategy_config = self._get_strategy_config()
        instruments = strategy_config.instruments
        data_optimal_positions = dataOptimalPositions(data)
        self._check_no_optimal_positions_outside(data_optimal_positions, instruments)
        store = get_resolved_pathname(data.parquet_root_directory)

        with tempfile.TemporaryDirectory(prefix="afts3_targets_") as temp_dir:
            out = str(Path(temp_dir, TEMP_TARGETS_FILENAME))
            command = targets_command(
                self.afts3_root, self.afts3_config_filename, store, capital, out
            )
            data.log.debug("Running AFTS3: %s" % shlex.join(command))
            run_targets_command(
                command, afts3_root=self.afts3_root, timeout_seconds=timeout_seconds
            )

            try:
                doc = read_targets_file(out)
            except AFTS3TargetsError as e:
                raise AFTS3TargetsError(
                    "%s, after %s exited 0" % (e, shlex.join(command))
                ) from e
            latest_daily_prices, last_stamps = self._get_latest_prices(instruments)
            validate_targets_for_strategy(
                doc,
                instruments=instruments,
                latest_price_dates={
                    code: price_date
                    for code, (price_date, _) in latest_daily_prices.items()
                },
            )
            check_targets_prices(
                doc,
                latest_prices={
                    code: price for code, (_, price) in latest_daily_prices.items()
                },
            )
            check_targets_capital(doc, capital)
            check_targets_config_sha256(doc, strategy_config.sha256)
            self._check_prices_fresh(last_stamps, max_age)

            # Everything that can fail before writing is done before the first write
            position_entries = self._get_position_entries(doc, instruments)
            self._keep_targets_file(out, doc)

        self._write_positions(data_optimal_positions, position_entries)
        data.log.info(
            "AFTS3 buffered positions written for %s: %d instruments from %s"
            % (self.strategy_name, len(self._written), self._audit_filename)
        )

    def _get_capital_in_base_currency(self) -> float:
        # as runSystemClassic._get_currency_and_capital, but only USD is supported
        try:
            capital = dataCapital(self.data).get_current_capital_for_strategy(
                self.strategy_name
            )
        except missingData:
            raise AFTS3TargetsError(
                "Capital data is missing for %s: can't run AFTS3" % self.strategy_name
            ) from None

        base_currency = dataCurrency(self.data).get_base_currency()
        if base_currency != BASE_CURRENCY:
            raise AFTS3TargetsError(
                "base currency %s is not %s, the only one the AFTS3 bridge supports"
                % (base_currency, BASE_CURRENCY)
            )

        capital = float(capital)
        if not np.isfinite(capital) or capital <= 0:
            raise AFTS3TargetsError(
                "capital %r for %s is not a positive number"
                % (capital, self.strategy_name)
            )

        self.data.log.debug("Using capital of %s %.2f" % (base_currency, capital))

        return capital

    def _get_timeout_seconds(self) -> float:
        # an infinite timeout would let a hung AFTS3 hang run_systems
        timeout_seconds = self.timeout_seconds
        try:
            if isinstance(timeout_seconds, bool):
                raise ValueError
            timeout_seconds = float(timeout_seconds)
        except (TypeError, ValueError):
            timeout_seconds = math.nan
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise AFTS3TargetsError(
                "timeout_seconds %r is not a positive number of seconds"
                % (self.timeout_seconds,)
            )

        return timeout_seconds

    def _check_freshness_config(self) -> int:
        # all three keys are checked here, so a bad value stops the run before AFTS3
        # runs; returns the age allowed
        price_date_zone(self.price_date_timezone)
        price_date_cutoff_time(self.price_date_cutoff)
        max_age = max_price_age(self.max_price_age_business_days)
        # The process's zone against price_stamp_timezone at the time now and the
        # days around it; again at the last stamps once they are read
        self._price_stamp_timezone = require_stamp_zone(
            lambda: self.data.config, stamp_zone_check_instants(utc_now())
        )
        if max_age > 0:
            # on every run, so an override left in place is seen on fresh days too,
            # before it passes stale prices on a day the update is missed
            self.data.log.warning(
                "AFTS3 hook for strategy %s: max_price_age_business_days is %d, not "
                "0, so this run accepts adjusted-price stamps up to %s older than "
                "expected. It is the override for one run after a missed cycle: set "
                "it back to 0 after that run"
                % (self.strategy_name, max_age, business_days(max_age))
            )

        return max_age

    def _check_prices_fresh(self, last_stamps: dict, max_age: int):
        self._check_stamp_zone_at_stamps(last_stamps)
        # The date and price checks compare the file with the store AFTS3 read, so
        # only the clock shows a store that is stale for every instrument
        now = utc_now()
        zone = stamp_zone()
        session = expected_session_date(
            now, self.price_date_timezone, self.price_date_cutoff
        )
        expected = expected_stamp_date(
            session, self.price_date_timezone, self.price_date_cutoff, zone
        )
        basis = (
            "The expected stamp date %s is the date, in the stamp zone %s, of the %s "
            "%s cutoff of session %s, the last Monday to Friday whose cutoff had "
            "passed at %s (price_date_cutoff, price_date_timezone; no holiday "
            "calendar). pysystemtrade stamps IB's hourly bars in the machine's local "
            "time and daily bars at 23:00 of the session date"
            % (
                expected.isoformat(),
                stamp_zone_name(zone, session, self.price_date_timezone),
                self.price_date_cutoff,
                self.price_date_timezone,
                session.isoformat(),
                now.astimezone(price_date_zone(self.price_date_timezone)).strftime(
                    "%Y-%m-%d %H:%M %Z"
                ),
            )
        )
        try:
            ages = check_price_stamps_fresh(last_stamps, expected, max_age)
        except AFTS3TargetsError as e:
            raise AFTS3TargetsError(
                "%s. %s. The store does not reach the session: prices not updated, "
                "or no price for it (an exchange holiday has none, and nothing to "
                "trade). Limits at a 17:00 New York cutoff: the check compares dates "
                "only, so a run during the session, or after a session cut short, can "
                "pass: update prices and run after the close; a machine 7 h to under "
                "8 h ahead of New York refuses a fresh store, and a store of daily "
                "bars only is refused on a machine 7 h or more ahead (its last stamp "
                "is 23:00 of the session date), both loud. See step 7 of the AFTS3 "
                "runbook docs/runbooks/pst-daily-cycle.md" % (e, basis)
            ) from e

        # an override left in place would otherwise pass old prices silently
        old = [
            "%s %s" % (code, business_days(age))
            for code, age in ages.items()
            if age > 0
        ]
        if len(old) > 0:
            self.data.log.warning(
                "AFTS3 hook for strategy %s: max_price_age_business_days %d accepted "
                "prices older than expected: %s. %s. Set max_price_age_business_days "
                "back to 0 after this run"
                % (self.strategy_name, max_age, ", ".join(old), basis)
            )

    def _check_stamp_zone_at_stamps(self, last_stamps: dict):
        # Each stamp read in price_stamp_timezone: a stamp from the other side of a
        # daylight-saving change is checked at its own offset, not the time now's
        timezone = self._price_stamp_timezone
        instants = []
        for instrument_code, stamp in sorted(last_stamps.items()):
            try:
                instants += stamp_instants(stamp, timezone)
            except AFTS3TargetsError as e:
                raise AFTS3TargetsError(
                    stamp_zone_refusal("%s: %s" % (instrument_code, e))
                ) from e
        problem = stamp_zone_problem(timezone, stamp_zone(), instants)
        if problem is not None:
            raise AFTS3TargetsError(
                "%s (checked at the last adjusted-price stamps, read in "
                "price_stamp_timezone: %s)"
                % (
                    problem,
                    ", ".join(
                        "%s %s" % (code, stamp)
                        for code, stamp in sorted(last_stamps.items())
                    ),
                )
            )

    def _get_strategy_config(self):
        return read_hook_strategy_config(self.afts3_root, self.afts3_config_filename)

    def _check_no_optimal_positions_outside(
        self, data_optimal_positions: dataOptimalPositions, instruments: list[str]
    ):
        # The order generator trades every instrument with an optimal position for
        # the strategy, however old, so a band left outside the config stays live
        held = data_optimal_positions.get_list_of_instruments_for_strategy_with_optimal_position(
            self.strategy_name
        )
        outside = sorted(set(held) - set(instruments))
        if len(outside) > 0:
            raise AFTS3TargetsError(
                "pysystemtrade holds optimal positions for strategy %s for "
                "instruments not in the AFTS3 config %s: %s. The order generator "
                "keeps trading the last band of each. To retire an instrument, "
                "follow 'Retiring an instrument' in the AFTS3 runbook "
                "docs/runbooks/pst-daily-cycle.md. Put it back in the config first "
                "and close its position through the usual cycle (steps 7, 9 and 10). "
                "Then, in one sitting, take it out of the config again and move its "
                "optimal-position file out of the store, running neither step 7 nor "
                "step 9 between taking it out and moving the file. To keep trading "
                "it, put it back in the config"
                % (self.strategy_name, self.afts3_config_filename, ", ".join(outside))
            )

    def _get_latest_prices(self, instruments: list[str]) -> tuple:
        # (latest daily price per instrument, last adjusted-price stamp per instrument)
        diag_prices = diagPrices(self.data)
        latest_daily_prices = {}
        last_stamps = {}
        for instrument_code in instruments:
            adjusted_prices = diag_prices.get_adjusted_prices(instrument_code)
            try:
                latest_daily_prices[instrument_code] = latest_daily_price(
                    adjusted_prices
                )
                last_stamps[instrument_code] = last_price_stamp(adjusted_prices)
            except AFTS3TargetsError as e:
                raise AFTS3TargetsError("%s: %s" % (instrument_code, e)) from e

        return latest_daily_prices, last_stamps

    def _get_position_entries(self, doc: dict, instruments: list[str]) -> dict:
        diag_contracts = dataContracts(self.data)
        now = datetime.datetime.now()
        position_entries = {}
        for instrument_code in instruments:
            target = doc["instruments"][instrument_code]
            position_entries[instrument_code] = bufferedOptimalPositions(
                date=now,
                lower_position=float(target["lower"]),
                upper_position=float(target["upper"]),
                reference_price=float(target["price"]),
                reference_contract=self._get_priced_contract_id(
                    diag_contracts, instrument_code
                ),
            )

        return position_entries

    def _get_priced_contract_id(
        self, diag_contracts: dataContracts, instrument_code: str
    ) -> str:
        # upstream can raise missingData with no message, so name the instrument
        try:
            return diag_contracts.get_priced_contract_id(instrument_code)
        except Exception as e:
            raise AFTS3TargetsError(
                "%s: could not get the priced contract (%s: %s)"
                % (instrument_code, type(e).__name__, e)
            ) from e

    def _keep_targets_file(self, temp_filename: str, doc: dict):
        ensure_backtest_directory_exists(self.strategy_name)
        directory = get_backtest_directory_for_strategy(self.strategy_name)
        audit_filename = str(Path(directory, audit_file_name(doc)))
        # "x": an existing file, from an earlier run, is never replaced
        with open(temp_filename, "rb") as source:
            with open(audit_filename, "xb") as audit_file:
                self._audit_filename = audit_filename
                shutil.copyfileobj(source, audit_file)
        self.data.log.debug("Kept AFTS3 targets file as %s" % audit_filename)

    def _mark_targets_file_partial(self) -> str:
        audit_filename = self._audit_filename
        if audit_filename is None:
            return "not kept"

        partial_filename = partial_audit_file_name(audit_filename)
        try:
            os.replace(audit_filename, partial_filename)
        except OSError as e:
            return "%s (could not rename it %s: %s)" % (
                audit_filename,
                partial_filename,
                e,
            )

        return "kept as %s" % partial_filename

    def _write_positions(
        self, data_optimal_positions: dataOptimalPositions, position_entries: dict
    ):
        for instrument_code, position_entry in position_entries.items():
            instrument_strategy = instrumentStrategy(
                instrument_code=instrument_code, strategy_name=self.strategy_name
            )
            data_optimal_positions.update_optimal_position_for_instrument_strategy(
                instrument_strategy=instrument_strategy, position_entry=position_entry
            )
            self._written.append(instrument_code)
            # method="temp": the instrument tag must not stick to later messages
            self.data.log.debug(
                "New buffered positions %.3f %.3f"
                % (position_entry.lower_position, position_entry.upper_position),
                instrument_code=instrument_code,
                method="temp",
            )

    def _close_data(self):
        # Releases the IB connection and client id the guard opened; a failure here
        # must not change the run's outcome
        try:
            self.data.close()
        except Exception as e:
            self.data.log.warning(
                "Closing the AFTS3 hook's data failed (%s: %s)" % (type(e).__name__, e)
            )


def utc_now() -> datetime.datetime:
    # the freshness check's clock, a function of its own so tests can set it
    return datetime.datetime.now(datetime.timezone.utc)


def stamp_zone() -> datetime.tzinfo:
    # The zone pysystemtrade's IB client stamps intraday bars in before it strips the
    # zone (_adjust_ib_time_to_local); a function of its own so tests can set it
    return tz.tzlocal()


def configured_price_stamp_timezone(config: Config):
    # None when the key is missing: pysystemtrade's defaults have none, so it must be
    # set in the private config
    try:
        return config.get_element(PRICE_STAMP_TIMEZONE)
    except missingData:
        return None


def require_stamp_zone(
    get_config: Callable[[], Config], instants: Sequence[datetime.datetime]
) -> str:
    """
    The private config's price_stamp_timezone, once the process's local zone
    (stamp_zone) has its UTC offset at every one of instants (aware). Raises
    AFTS3TargetsError with the stamp-zone check's refusal otherwise, and when the
    config or the local zone cannot be read
    """
    try:
        configured = configured_price_stamp_timezone(get_config())
    except Exception as e:
        problem = stamp_zone_refusal(
            "could not read %s from pysystemtrade's config (%s: %s)"
            % (PRICE_STAMP_TIMEZONE, type(e).__name__, e)
        )
        raise AFTS3TargetsError(problem) from e
    try:
        local_zone = stamp_zone()
    except Exception as e:
        problem = stamp_zone_refusal(
            "could not read the process's local zone (%s: %s)" % (type(e).__name__, e)
        )
        raise AFTS3TargetsError(problem) from e

    problem = stamp_zone_problem(configured, local_zone, instants)
    if problem is not None:
        raise AFTS3TargetsError(problem)

    return configured


def stamp_zone_name(
    zone: datetime.tzinfo, session: datetime.date, timezone: str
) -> str:
    # eg 'machine-local (+08, UTC+0800)': the abbreviation and offset that day
    at = datetime.datetime.combine(
        session, datetime.time(12), tzinfo=price_date_zone(timezone)
    ).astimezone(zone)
    return "%s (%s, UTC%s)" % (
        getattr(zone, "key", None) or "machine-local",
        at.tzname(),
        at.strftime("%z"),
    )


def latest_daily_price(adjusted_prices: pd.Series) -> tuple:
    """
    pysystemtrade's last daily adjusted price, as (date, price): business-day bins as
    in resample_prices_to_business_day_index, so a weekend stamp counts for the Friday
    """
    prices = pd.Series(adjusted_prices, dtype="float64")
    if len(prices) == 0:
        raise AFTS3TargetsError("pysystemtrade has no adjusted prices")
    if not isinstance(prices.index, pd.DatetimeIndex):
        raise AFTS3TargetsError("adjusted prices are not indexed by date")

    prices = prices[np.isfinite(prices.values)]
    daily_prices = resample_prices_to_business_day_index(prices).dropna()
    if len(daily_prices) == 0:
        raise AFTS3TargetsError("pysystemtrade has no finite adjusted price")

    return daily_prices.index[-1].date(), float(daily_prices.iloc[-1])


def latest_price_date(adjusted_prices: pd.Series) -> datetime.date:
    return latest_daily_price(adjusted_prices)[0]


def last_price_stamp(adjusted_prices: pd.Series) -> pd.Timestamp:
    """
    The stamp of pysystemtrade's last finite adjusted price, as stored: no business-day
    bins, so its date is the one the bar carries in the stamp zone
    """
    prices = pd.Series(adjusted_prices, dtype="float64")
    if not isinstance(prices.index, pd.DatetimeIndex):
        raise AFTS3TargetsError("adjusted prices are not indexed by date")
    finite = prices[np.isfinite(prices.values)]
    if len(finite) == 0:
        raise AFTS3TargetsError("pysystemtrade has no finite adjusted price")

    return finite.index.max()
