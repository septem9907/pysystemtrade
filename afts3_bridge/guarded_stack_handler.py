"""Derived from pysystemtrade (https://github.com/pst-group/pysystemtrade), GPL-3.0. Modified by septem9907 for AFTS3.

The stack handler with the paper-account guard (FR-I12) repeated while it runs

Started only through the guarded entry point, which runs its checks once, at the start,
on a dataBlob of its own:

    python -m afts3_bridge.run_guarded run_stack_handler

This is sysproduction.run_stack_handler's process with one more timer method, first in
the list: afts3_paper_guard runs the guard on the stack handler's own dataBlob, the IB
connection it sends orders and cancellations through. The other methods are upstream's
list, in its order, so a change there reaches this process. The guard runs:

- on the first pass, before any other method;
- then every <frequency> minutes (0 to 60; process_configuration_methods:
  run_stack_handler: afts3_paper_guard in the private control config, see
  afts3_bridge/examples/private_control_config.yaml.example), while the process is not
  paused: PAUSE skips it like every other method;
- and immediately before each method that runs on completion only (safe_stack_removal
  at the pin, which cancels the unfilled broker orders), since pysystemtrade runs those
  when the process ends whatever its status.

A refusal (a PaperAccountError, or any other exception from the guard: a guard that
cannot run refuses) stops sending for the rest of the process. Every stack-handler
method refuses from then on, the methods on completion included. In the same method, so
before the next method runs, the guard sets process-control STOP for run_stack_handler,
which processToRun checks before each method, so the process ends at once; then it logs
critical. When run_process returns after a refusal, run_stack_handler raises, so that
run_guarded exits 1. STOP stays set: a new start is refused until the owner sets the
process back to Go (AFTS3 runbook pst-daily-cycle, step 11). A later pass does not
resume.

Refuses to start (GuardedStackHandlerError, logged as critical, nothing started) when
run_stack_handler's process-control status is not GO (under PAUSE the guard would never
run, and STOP is what a refusal leaves), when the control config would not repeat the
guard (it needs max_executions -1, a frequency of 0 to 60 minutes, and not
run_on_completion_only; a method missing from the control config runs once), and when
upstream's list is not the methods of one stack handler.

Residuals: the guard runs between methods, never inside one. A method running when the
session changes finishes first (create_broker_orders_from_contract_orders with a
blocking algo manages an order for up to ten minutes and may modify or cancel it), so a
change is seen up to <frequency> minutes plus the longest method later; while the owner
has the process paused, not until the methods on completion. The guard reads the
accounts ib_async holds for the connection, sent by the Gateway at connect and cleared
when ib_async processes the connection's close; whether a Gateway restart reaches the
guard that way before another method fails on the closed connection is not measured.
Orders already working at IB when the guard refuses stay working.
"""

import math
from typing import Callable, Sequence

from syscontrol.run_process import processToRun
from syscontrol.timer_functions import INFINITE_EXECUTIONS, listOfTimerFunctions
from syscontrol.timer_parameters import timerClassParameters
from sysdata.data_blob import dataBlob
from sysobjects.production.process_control import go_status
from sysproduction import run_stack_handler as upstream_stack_handler
from sysproduction.data.control_process import dataControlProcess, diagControlProcess

from afts3_bridge.paper_guard import PaperAccountError, require_paper_account

PROCESS_NAME = "run_stack_handler"
GUARD_METHOD = "afts3_paper_guard"
MAX_GUARD_FREQUENCY_MINUTES = 60
RESUME = "AFTS3 runbook pst-daily-cycle, step 11"

NOT_STARTED = "run_stack_handler not started"
STOPPED_SENDING = (
    "run_stack_handler stopped sending: %s. No stack-handler method runs again in "
    "this process, so no broker order and no cancellation goes through this session "
    "(orders already working at IB stay working); %s. Resume by hand only: " + RESUME
)
METHOD_REFUSED = (
    "%s not run: run_stack_handler stopped sending (%s); stop this process and "
    "resume by hand only: " + RESUME
)
ENDED_REFUSED = (
    "run_stack_handler ended after the paper-account guard refused: %s. Resume by "
    "hand only: " + RESUME
)
NOT_GO = (
    "run_stack_handler's process-control status is %s, not GO: under PAUSE the "
    "paper-account guard would not run while the clean-up on completion would, and "
    "STOP is what a guard refusal leaves. Set it to Go only as the AFTS3 runbook "
    "pst-daily-cycle says (steps 10 and 11). " + NOT_STARTED
)
STATUS_UNREADABLE = (
    "could not read run_stack_handler's process-control status (%s: %s). " + NOT_STARTED
)
SCHEDULE_PROBLEM = (
    "Paper-account guard not scheduled to repeat: process_configuration_methods: "
    "run_stack_handler: " + GUARD_METHOD + " in the control config gives frequency "
    "%r, max_executions %r, run_on_completion_only %r; it needs max_executions -1 "
    "(every pass until the process ends), a frequency of 0 to "
    + str(MAX_GUARD_FREQUENCY_MINUTES)
    + " minutes and no run_on_completion_only (afts3_bridge/examples/"
    "private_control_config.yaml.example). " + NOT_STARTED
)


class GuardedStackHandlerError(Exception):
    pass


def run_stack_handler() -> None:
    process_name = PROCESS_NAME
    data = dataBlob(log_name=process_name)
    try:
        # Before processToRun, which cannot even log some of the values refused here
        _require_guard_schedule(
            diagControlProcess(data).get_method_timer_parameters(
                process_name, GUARD_METHOD
            )
        )
        _require_go_status(data)
        list_of_timer_names_and_functions = (
            get_list_of_timer_functions_for_stack_handler()
        )
        guarded = _the_guarded_stack_handler(list_of_timer_names_and_functions)
        price_process = processToRun(
            process_name, data, list_of_timer_names_and_functions
        )
        # and on the timer that runs
        _require_guard_schedule(_guard_timer_parameters(price_process))
        guarded.guard_before_methods(_methods_on_completion_only(price_process))
    except GuardedStackHandlerError as e:
        # critical log will send email
        data.log.critical(str(e))
        raise

    price_process.run_process()

    if guarded.refusal is not None:
        # The refusal was logged as critical when it happened; this makes the exit
        # status say so too
        raise GuardedStackHandlerError(ENDED_REFUSED % guarded.refusal)


def get_list_of_timer_functions_for_stack_handler() -> list:
    # upstream's list, so a method added or removed there runs here too
    upstream_list = (
        upstream_stack_handler.get_list_of_timer_functions_for_stack_handler()
    )
    method_names = [method_name for method_name, _ in upstream_list]
    stack_handler = _the_stack_handler(upstream_list)
    guarded = paperGuardedStackHandler(stack_handler, method_names)

    list_of_timer_names_and_functions = [(GUARD_METHOD, guarded)] + [
        (method_name, guarded) for method_name in method_names
    ]

    return list_of_timer_names_and_functions


class paperGuardedStackHandler(object):
    """
    The stack handler's methods, run only while the paper-account guard has not
    refused, and the guard itself, on the stack handler's own dataBlob
    """

    def __init__(self, stack_handler, method_names: Sequence[str]):
        self._stack_handler = stack_handler
        self._method_names = list(method_names)
        self._refusal = None
        self._reported = set()
        self._guard_first = set()
        for method_name in method_names:
            if method_name.startswith("_") or hasattr(type(self), method_name):
                raise GuardedStackHandlerError(
                    "upstream's run_stack_handler lists a method named %r, which "
                    "the guarded stack handler cannot wrap. %s"
                    % (method_name, NOT_STARTED)
                )
            setattr(self, method_name, self._refused_once_refused(method_name))

    @property
    def data(self) -> dataBlob:
        # The IB connection the stack handler sends orders and cancellations through
        return self._stack_handler.data

    @property
    def refusal(self) -> str | None:
        return self._refusal

    def guard_before_methods(self, method_names: Sequence[str]):
        not_wrapped = [name for name in method_names if name not in self._method_names]
        if len(not_wrapped) > 0:
            raise GuardedStackHandlerError(
                "the guard cannot run before %s: not a stack-handler method it "
                "wraps. %s" % (", ".join(not_wrapped), NOT_STARTED)
            )
        self._guard_first = set(method_names)

    def afts3_paper_guard(self):
        if self._refusal is not None:
            # Refused for the rest of the process: a later pass does not resume
            return

        try:
            require_paper_account(self.data)
        except PaperAccountError as e:
            self._stop_sending(str(e))
        except Exception as e:
            # A guard that cannot run refuses
            self._stop_sending(
                "the paper-account guard could not run (%s: %s)" % (type(e).__name__, e)
            )

    def _stop_sending(self, reason: str):
        # Before anything that can fail
        self._refusal = reason
        try:
            dataControlProcess(self.data).change_status_to_stop(PROCESS_NAME)
            stopped = "process control set to STOP"
        except Exception as e:
            stopped = "process control could not be set to STOP (%s: %s)" % (
                type(e).__name__,
                e,
            )

        # critical log will send email
        self.data.log.critical(STOPPED_SENDING % (reason, stopped))

    def _refused_once_refused(self, method_name: str) -> Callable:
        method = getattr(self._stack_handler, method_name)

        def guarded_method(*args, **kwargs):
            if self._refusal is None and method_name in self._guard_first:
                # Runs when the process ends, even under PAUSE, when the guard's own
                # timer may not have run for hours
                self.afts3_paper_guard()
            if self._refusal is not None:
                self._report_refused(method_name)
                return None
            return method(*args, **kwargs)

        guarded_method.__name__ = method_name
        return guarded_method

    def _report_refused(self, method_name: str):
        # Once per method: processToRun calls it on every pass
        if method_name in self._reported:
            return
        self._reported.add(method_name)
        self.data.log.warning(METHOD_REFUSED % (method_name, self._refusal))


def _require_go_status(data: dataBlob):
    try:
        status = (
            diagControlProcess(data).get_control_for_process_name(PROCESS_NAME).status
        )
    except Exception as e:
        raise GuardedStackHandlerError(STATUS_UNREADABLE % (type(e).__name__, e))

    if status != go_status:
        raise GuardedStackHandlerError(NOT_GO % status)


def _the_stack_handler(upstream_list: list):
    if len(upstream_list) == 0:
        raise GuardedStackHandlerError(
            "upstream's run_stack_handler lists no method: the stack handler would "
            "run nothing but the guard. %s" % NOT_STARTED
        )

    timer_objects = []
    for _, timer_object in upstream_list:
        if not any(timer_object is seen for seen in timer_objects):
            timer_objects.append(timer_object)
    if len(timer_objects) != 1:
        raise GuardedStackHandlerError(
            "upstream's run_stack_handler lists the methods of %d objects, not one "
            "stack handler's: the guard could not tell which connection to check. %s"
            % (len(timer_objects), NOT_STARTED)
        )

    return timer_objects[0]


def _the_guarded_stack_handler(
    list_of_timer_names_and_functions: list,
) -> paperGuardedStackHandler:
    (guarded,) = [
        timer_object
        for method_name, timer_object in list_of_timer_names_and_functions
        if method_name == GUARD_METHOD
    ]
    return guarded


def _guard_timer_parameters(price_process: processToRun) -> timerClassParameters:
    list_of_timer_functions: listOfTimerFunctions = (
        price_process.list_of_timer_functions
    )
    (guard_timer,) = [
        timer for timer in list_of_timer_functions if timer.method_name == GUARD_METHOD
    ]
    return guard_timer.parameters


def _methods_on_completion_only(price_process: processToRun) -> list:
    # As the control config marks them, so a method upstream marks later is guarded too
    return [
        timer.method_name
        for timer in price_process.list_of_timer_functions
        if timer.run_on_completion_only
    ]


def _require_guard_schedule(parameters: timerClassParameters):
    frequency = parameters.frequency_minutes
    max_executions = parameters.max_executions
    run_on_completion_only = parameters.run_on_completion_only
    repeats = (
        max_executions == INFINITE_EXECUTIONS
        and not run_on_completion_only
        and _is_minutes(frequency)
    )
    if not repeats:
        raise GuardedStackHandlerError(
            SCHEDULE_PROBLEM % (frequency, max_executions, run_on_completion_only)
        )


def _is_minutes(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value <= MAX_GUARD_FREQUENCY_MINUTES
    )
