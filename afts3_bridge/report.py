"""Derived from pysystemtrade (https://github.com/pst-group/pysystemtrade), GPL-3.0. Modified by septem9907 for AFTS3.

Strategy report for an AFTS3 strategy: the newest targets file and the band per
instrument (spec S13 C3)

    python -m afts3_bridge.report <strategy_name>

report_afts3 has the signature pysystemtrade's strategy report calls
(strategy_list.<strategy>.reporting_code.function). At the pin that report never
reaches it: get_output_for_single_strategy (sysproduction/reporting/strategies_report.py:57-67)
first loads the most recent stored backtest, and with none stored
dataBacktest.get_most_recent_backtest (sysproduction/data/backtest.py:72-77) raises
IndexError, which only FileNotFoundError is caught around (strategies_report.py:51). The
hook stores no backtest, so the report is printed with the command above instead.

A file the hook renamed *_afts3_targets.partial.json, after a failure, is not shown.
"""

import argparse
import sys
from pathlib import Path
from typing import Callable, Sequence

import pandas as pd

from syscore.constants import arg_not_supplied
from sysdata.data_blob import dataBlob
from sysproduction.data.backtest import get_backtest_directory_for_strategy
from sysproduction.reporting.reporting_functions import (
    body_text,
    header,
    parse_report_results,
    table,
)

from afts3_bridge.targets import (
    AUDIT_FILE_SUFFIX,
    NUMBER_FIELDS,
    AFTS3TargetsError,
    read_targets_file,
)

DETAIL_KEYS = (
    "created_utc",
    "capital",
    "base_currency",
    "strategy_config",
    "config_sha256",
    "afts3_commit",
    "pysystemtrade_commit",
)


def report_afts3(data: dataBlob, backtest) -> list:
    # Called by pysystemtrade as reporting_function(data, backtest); only the
    # strategy name is used, as there is no stored backtest
    return afts3_report_items(data, backtest.strategy_name)


def afts3_report_items(data: dataBlob, strategy_name: str) -> list:
    directory = get_backtest_directory_for_strategy(strategy_name)
    targets_filename = newest_targets_file(directory)
    if targets_filename is None:
        return [
            header("AFTS3 strategy report for %s" % strategy_name),
            body_text("No AFTS3 targets file in %s" % directory),
            body_text("End of report for %s" % strategy_name),
        ]

    format_output = [
        header(
            "AFTS3 strategy report for %s, targets file %s"
            % (strategy_name, Path(targets_filename).name)
        )
    ]
    try:
        doc = read_targets_file(targets_filename)
        details = "\n".join("%s: %s" % (key, doc.get(key)) for key in DETAIL_KEYS)
        format_output.append(body_text("%s\n" % details))
        format_output.append(
            table("Targets and buffer band per instrument", targets_table(doc))
        )
    except (AFTS3TargetsError, AttributeError, KeyError, TypeError, ValueError) as e:
        format_output.append(body_text("Could not read %s: %s" % (targets_filename, e)))

    format_output.append(body_text("End of report for %s" % strategy_name))

    return format_output


def newest_targets_file(directory: str):
    # File names start with created_utc as YYYYMMDD_HHMMSS, so they sort by time
    targets_files = sorted(Path(directory).glob("*" + AUDIT_FILE_SUFFIX))
    if len(targets_files) == 0:
        return None

    return str(targets_files[-1])


def targets_table(doc: dict) -> pd.DataFrame:
    columns = ("price_date",) + NUMBER_FIELDS
    instruments = doc["instruments"]
    return pd.DataFrame(
        [
            [instruments[code].get(column) for column in columns]
            for code in sorted(instruments)
        ],
        index=sorted(instruments),
        columns=columns,
    )


def production_data_blob() -> dataBlob:
    return dataBlob(log_name="AFTS3-Report")


def main(
    argv: Sequence[str] = arg_not_supplied,
    data_factory: Callable[[], dataBlob] = production_data_blob,
) -> int:
    if argv is arg_not_supplied:
        argv = sys.argv[1:]
    parser = argparse.ArgumentParser(
        prog="python -m afts3_bridge.report",
        description="Print the AFTS3 targets and band per instrument of a strategy.",
    )
    parser.add_argument("strategy_name")
    args = parser.parse_args(argv)

    data = data_factory()
    try:
        report_items = afts3_report_items(data, args.strategy_name)
        print(parse_report_results(data, report_items).text)
    finally:
        data.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
