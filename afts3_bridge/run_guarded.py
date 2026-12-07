"""
Start a pysystemtrade order process only after the paper-account guard passes (FR-I12)

    python -m afts3_bridge.run_guarded <process>

<process> is update_strategy_orders, run_strategy_order_generator or
run_stack_handler, the scheduled and runbook processes that create or send orders.
Run from the pysystemtrade checkout with the Gateway and MongoDB running.

The guard runs on its own dataBlob, closed before the process starts so that its IB
client id is released. On a pass the process runs in this Python process, so it reads
the private config (ib_port, broker_account) from the same place the guard did.

Exits 1 without starting the process when the guard refuses or its dataBlob cannot be
set up, when the process path does not resolve to a function, and on --help, a usage
error or an unknown process; 0 when the process returns; an exception from the
process propagates. The guard runs once, at the start: a Gateway session that
changes while the process runs is not seen. pysystemtrade's interactive tools are
not guarded: interactive_order_stack's menus 12 and 16 send orders to IB and 15
creates orders for execution.
"""

import argparse
import sys
from typing import Callable, Sequence

from syscore.constants import arg_not_supplied
from syscore.objects import resolve_function
from sysdata.data_blob import dataBlob

from afts3_bridge.check_paper_account import _close
from afts3_bridge.paper_guard import PaperAccountError, require_paper_account

# The scheduled and runbook pysystemtrade processes that create or send orders
GUARDED_PROCESSES: dict[str, str] = {
    "update_strategy_orders": "sysproduction.update_strategy_orders.update_strategy_orders",
    "run_strategy_order_generator": "sysproduction.run_strategy_order_generator.run_strategy_order_generator",
    "run_stack_handler": "sysproduction.run_stack_handler.run_stack_handler",
}


def guard_data_blob() -> dataBlob:
    return dataBlob(log_name="AFTS3-Run-Guarded")


def main(
    argv: Sequence[str] = arg_not_supplied,
    data_factory: Callable[[], dataBlob] = guard_data_blob,
    resolve: Callable[[str], Callable[[], object]] = resolve_function,
) -> int:
    if argv is arg_not_supplied:
        argv = sys.argv[1:]
    try:
        args = _parse_args(argv)
    except SystemExit:
        # Exit 0 must mean the guard passed and the process ran: --help and usage
        # errors exit 1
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
        require_paper_account(data)
    except PaperAccountError as e:
        print("FAIL: %s" % e)
        return 1
    finally:
        # Releases the guard's IB client id before the process takes its own
        _close(data)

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

    # Flushed, so the line comes before the process's own output in a piped log
    print(
        "PASS: the Gateway session is on paper accounts only; starting %s"
        % args.process,
        flush=True,
    )
    process()
    return 0


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m afts3_bridge.run_guarded",
        description="Run the paper-account guard, then the pysystemtrade process. "
        "Exit 0 only when the guard passed and the process returned; 1 otherwise, "
        "including --help and usage errors.",
    )
    parser.add_argument(
        "process",
        choices=list(GUARDED_PROCESSES),
        help="the order process to start once the guard has passed",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
