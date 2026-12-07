"""
Check that the IB Gateway session belongs to a paper account (FR-I12)

    python -m afts3_bridge.check_paper_account [--show]

Run from the pysystemtrade checkout with the Gateway and MongoDB running. Exits 0
only when the paper-account guard ran and passed; 1 otherwise, including --help and
usage errors. --show also prints the account ids the Gateway session manages, on
this terminal only.
"""

import argparse
import sys
from typing import Callable, Sequence

from syscore.constants import arg_not_supplied
from sysdata.data_blob import dataBlob

from afts3_bridge.paper_guard import (
    PaperAccountError,
    managed_accounts,
    refuse_unreadable_accounts,
    require_paper_account,
)


def production_data_blob() -> dataBlob:
    return dataBlob(log_name="AFTS3-Check-Paper-Account")


def main(
    argv: Sequence[str] = arg_not_supplied,
    data_factory: Callable[[], dataBlob] = production_data_blob,
) -> int:
    if argv is arg_not_supplied:
        argv = sys.argv[1:]
    try:
        args = _parse_args(argv)
    except SystemExit:
        # Exit 0 must mean the guard passed, so --help and usage errors exit 1
        return 1

    try:
        data = data_factory()
    except Exception as e:
        print(
            "FAIL: could not set up pysystemtrade's data (%s: %s)"
            % (type(e).__name__, e)
        )
        return 1

    try:
        if args.show:
            _show_managed_accounts(data)
        require_paper_account(data)
    except PaperAccountError as e:
        print("FAIL: %s" % e)
        return 1
    finally:
        _close(data)

    print("PASS: the Gateway session is on paper accounts only")
    return 0


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m afts3_bridge.check_paper_account",
        description="Exit 0 only when the IB Gateway session is on paper accounts "
        "only; 1 otherwise, including --help and usage errors.",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="print the account ids the Gateway session manages",
    )
    return parser.parse_args(argv)


def _show_managed_accounts(data: dataBlob):
    try:
        managed = managed_accounts(data)
    except Exception as e:
        # Refuse now: the guard would repeat dataBlob's whole connection retry loop
        refuse_unreadable_accounts(data, e)

    print("Managed accounts (%d):" % len(managed))
    for account_id in managed:
        print("  %s" % account_id)


def _close(data: dataBlob):
    # Releasing the IB connection must not change the guard's verdict
    try:
        data.close()
    except Exception as e:
        print(
            "Warning: closing pysystemtrade's data failed (%s: %s)"
            % (type(e).__name__, e),
            file=sys.stderr,
        )


if __name__ == "__main__":
    sys.exit(main())
