"""
Tests for the stack handler that repeats the paper-account guard (FR-I12, spec section
6.7). No test connects to IB or MongoDB: every dataBlob is a fake (its add_class_object
records the class and builds nothing), process control is pysystemtrade's in-memory
controlProcessData behind the real dataControlProcess and diagControlProcess, the control
config is the pin's defaults merged with a dict by pysystemtrade's own merge, the stack
handler is a fake that records the methods it runs, and the clock and the loop's sleep
are fakes that advance one minute per pass. upstream's processToRun runs the day, and
socket connections are blocked in every test.
"""

import copy
import datetime
import math
import socket
import types
import zoneinfo
from pathlib import Path

import pytest
import yaml

from syscontrol import run_process, timer_functions
from syscore.constants import arg_not_supplied
from sysdata.config.configdata import Config
from sysdata.config.fill_config_dict_with_defaults import fill_config_dict_with_defaults
from sysdata.production.process_control_data import controlProcessData
from sysexecution.stack_handler.stack_handler import stackHandler
from sysproduction import run_stack_handler as upstream
from sysproduction.data import control_process

from afts3_bridge import (
    guarded_stack_handler,
    paper_guard,
    run_guarded,
    run_system_afts3,
)
from afts3_bridge.guarded_stack_handler import (
    GUARD_METHOD,
    GuardedStackHandlerError,
    paperGuardedStackHandler,
)
from afts3_bridge.paper_guard import PaperAccountError
from afts3_bridge.tests.test_paper_guard import LIVE_LIKE, PAPER, FakeData, FakeLog

# pysystemtrade's own defaults, where its loader finds them, and the bridge's example
PIN_CONTROL_CONFIG = Path(run_process.__file__).parent / "control_config.yaml"
EXAMPLE = (
    Path(guarded_stack_handler.__file__).parent
    / "examples"
    / "private_control_config.yaml.example"
)
NOTICE = (
    "Derived from pysystemtrade (https://github.com/pst-group/pysystemtrade), "
    "GPL-3.0. Modified by septem9907 for AFTS3."
)

PROCESS = "run_stack_handler"
# sysproduction/run_stack_handler.py at the pin: the stack handler's methods, in order
PIN_METHODS = [
    "check_external_position_break",
    "spawn_children_from_new_instrument_orders",
    "generate_force_roll_orders",
    "create_broker_orders_from_contract_orders",
    "process_fills_stack",
    "handle_completed_orders",
    "safe_stack_removal",
    "refresh_additional_sampling_all_instruments",
]
SENDS_ORDERS = "create_broker_orders_from_contract_orders"
# Runs when the process ends (run_on_completion_only at the pin) and cancels every
# unfilled broker order
CANCELS_ORDERS = "safe_stack_removal"
# The methods due on every pass after the first (frequency 0, max_executions -1)
EVERY_PASS = [
    "check_external_position_break",
    "spawn_children_from_new_instrument_orders",
    "create_broker_orders_from_contract_orders",
    "process_fills_stack",
    "handle_completed_orders",
]
# The example's guard frequency, in minutes
GUARD_EVERY = 5
# The day: one pass a minute from 09:01 to 09:29, then the stop time at 09:30
START = datetime.datetime(2026, 12, 8, 9, 0)
DAY_MINUTES = 30
GUARD_RUNS = ["09:01", "09:06", "09:11", "09:16", "09:21", "09:26"]
# The session is refused from 09:08: the guard sees it at 09:11
REFUSED_FROM = START + datetime.timedelta(minutes=8)
REFUSED_AT = "09:11"
END = "09:30"
REFUSAL = (
    "Paper-account guard refused: not a paper account by the rule (prefixes DU): "
    "U0******"
)
STOPPED = "run_stack_handler stopped sending: "
STOP_SET = "process control set to STOP"
ENDED = "run_stack_handler ended after the paper-account guard refused: "
STOP_EVENT = "STOP " + PROCESS
PAUSE_EVENT = "PAUSE " + PROCESS
CLOSE_EVENT = "close " + PROCESS
# The guard on a plain day: every 5 minutes, then right before the clean-up
GUARD_RUNS_AND_CLEAN_UP = GUARD_RUNS + [END]


def example_methods() -> dict:
    example = yaml.load(EXAMPLE.read_text(), Loader=yaml.FullLoader)
    return example["process_configuration_methods"]


def minute(when: datetime.datetime) -> str:
    return when.strftime("%H:%M")


class FakeGatewayIB:
    """The part of ib_async.IB the real guard reads: the session's accounts, by clock"""

    def __init__(self, world):
        self._world = world

    def managedAccounts(self):
        world = self._world
        if world.refused_from is not None and world.clock >= world.refused_from:
            return list(world.accounts_after)
        return [PAPER]


class FakeConnection:
    def __init__(self, ib):
        self.ib = ib


class FakeBlob:
    """
    A dataBlob: a log, a config, add_class_object (recorded, so nothing connects),
    process control in the world's in-memory store and, for the real guard, an IB
    connection to the world's fake Gateway session
    """

    def __init__(self, world, log_name: str):
        self.world = world
        self.log_name = log_name
        self.log = FakeLog()
        self.config = Config(dict(broker_account=PAPER))
        self.db_control_process = world.store
        self.added = []
        self.ib_connections = 0
        self.closed = False

    def add_class_object(self, class_object, use_prefix=arg_not_supplied):
        self.added.append(class_object.__name__)

    @property
    def ib_conn(self):
        self.ib_connections += 1
        return FakeConnection(FakeGatewayIB(self.world))

    def close(self):
        self.closed = True
        self.world.record("close " + self.log_name)


class FakeStackHandler:
    """Stands in for stackHandler: each method records itself with the clock"""

    def __init__(self, data: FakeBlob):
        self.data = data
        data.world.handlers.append(self)


def _recording(name: str):
    def method(self, **kwargs):
        world = self.data.world
        world.record(name)
        action = world.actions.get((world.minute(), name))
        if action is not None:
            action()

    method.__name__ = name
    return method


for _name in PIN_METHODS:
    setattr(FakeStackHandler, _name, _recording(_name))


class RecordingStore(controlProcessData):
    """pysystemtrade's in-memory process control, recording each status change"""

    def __init__(self, world, stop_error=None):
        super().__init__(log=FakeLog())
        self._world = world
        self._stop_error = stop_error

    def change_status_to_pause(self, process_name: str):
        self._world.record("PAUSE " + process_name)
        super().change_status_to_pause(process_name)

    def change_status_to_stop(self, process_name: str):
        self._world.record("STOP " + process_name)
        if self._stop_error is not None:
            raise self._stop_error
        super().change_status_to_stop(process_name)

    def change_status_to_go(self, process_name: str):
        self._world.record("GO " + process_name)
        super().change_status_to_go(process_name)


class World:
    """
    One trading day of the stack handler with fakes: the guard (unless the real one
    is used) refuses from refused_from, by raising guard_error if given or a
    PaperAccountError after logging it as critical, as the real guard does
    """

    def __init__(
        self,
        methods=arg_not_supplied,
        refused_from=None,
        guard_error=None,
        accounts_after=(),
        stop_error=None,
        status=None,
    ):
        self.clock = START
        self.end = START + datetime.timedelta(minutes=DAY_MINUTES)
        self.methods = example_methods() if methods is arg_not_supplied else methods
        self.refused_from = refused_from
        self.guard_error = guard_error
        self.accounts_after = accounts_after
        self.store = RecordingStore(self, stop_error=stop_error)
        if status is not None:
            # As a former process or the owner left it, before this start
            getattr(controlProcessData, "change_status_to_" + status)(
                self.store, PROCESS
            )
        self.events = []
        self.blobs = []
        self.handlers = []
        self.guarded_data = []
        # (HH:MM, method) -> what the fake handler also does then; HH:MM -> what
        # happens at the start of that minute (before its pass)
        self.actions = {}
        self.at = {}
        self.sleeps = 0

    def minute(self) -> str:
        return minute(self.clock)

    def record(self, what: str):
        self.events.append((self.minute(), what))

    def data_blob(self, log_name: str = "", **kwargs) -> FakeBlob:
        blob = FakeBlob(self, log_name)
        self.blobs.append(blob)
        return blob

    def control_config(self) -> Config:
        # As get_control_config merges the private control config with the pin's
        defaults = yaml.load(PIN_CONTROL_CONFIG.read_text(), Loader=yaml.FullLoader)
        private = dict(process_configuration_methods=copy.deepcopy(self.methods))
        return Config(fill_config_dict_with_defaults(private, defaults))

    def guard(self, data):
        # Stands in for paper_guard.require_paper_account
        self.guarded_data.append(data)
        self.record("guard")
        if self.refused_from is None or self.clock < self.refused_from:
            return
        if self.guard_error is not None:
            raise self.guard_error
        data.log.critical(REFUSAL)
        raise PaperAccountError(REFUSAL)

    def sleep(self, seconds):
        self.sleeps += 1
        if self.sleeps > 1000:
            raise AssertionError("the day did not end")
        self.clock += datetime.timedelta(minutes=1)
        action = self.at.get(self.minute())
        if action is not None:
            action()

    def datetime_module(self):
        world = self

        class clockDatetime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return world.clock

        return types.SimpleNamespace(datetime=clockDatetime)

    def blob(self, log_name: str) -> FakeBlob:
        (blob,) = [blob for blob in self.blobs if blob.log_name == log_name]
        return blob

    def handler_events(self) -> list:
        return [event for event in self.events if event[1] in PIN_METHODS]

    def control(self):
        return self.store.get_control_for_process_name(PROCESS)

    def all_messages(self) -> list:
        return [msg for blob in self.blobs for _, msg in blob.log.messages]


@pytest.fixture(autouse=True)
def no_connections(monkeypatch):
    def blocked(self, address, *args, **kwargs):
        raise AssertionError("a test tried to connect to %r" % (address,))

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)

    # Never a real dataBlob: a world replaces these with its fakes
    def no_data_blob(*args, **kwargs):
        raise AssertionError("a real dataBlob was built")

    monkeypatch.setattr(upstream, "dataBlob", no_data_blob)
    monkeypatch.setattr(guarded_stack_handler, "dataBlob", no_data_blob)


@pytest.fixture
def make_world(monkeypatch):
    def make(real_guard: bool = False, **kwargs) -> World:
        world = World(**kwargs)
        monkeypatch.setattr(upstream, "dataBlob", world.data_blob)
        monkeypatch.setattr(upstream, "stackHandler", FakeStackHandler)
        monkeypatch.setattr(guarded_stack_handler, "dataBlob", world.data_blob)
        if not real_guard:
            monkeypatch.setattr(
                guarded_stack_handler, "require_paper_account", world.guard
            )
        monkeypatch.setattr(control_process, "get_control_config", world.control_config)
        monkeypatch.setattr(
            control_process.diagControlProcess,
            "is_it_time_to_run",
            lambda self, process_name: True,
        )
        monkeypatch.setattr(
            control_process.diagControlProcess,
            "is_it_time_to_stop",
            lambda self, process_name: world.clock >= world.end,
        )
        monkeypatch.setattr(
            run_process, "time", types.SimpleNamespace(sleep=world.sleep)
        )
        monkeypatch.setattr(timer_functions, "datetime", world.datetime_module())
        return world

    return make


def run_guarded_day(world: World):
    guarded_stack_handler.run_stack_handler()


def run_refused_day(world: World) -> str:
    # A day the guard refused ends with an exception, so run_guarded exits 1
    with pytest.raises(GuardedStackHandlerError) as ended:
        guarded_stack_handler.run_stack_handler()
    assert str(ended.value).startswith(ENDED)
    assert "step 11" in str(ended.value)
    return str(ended.value)


def events_after(world: World, event) -> list:
    return world.events[world.events.index(event) + 1 :]


# The timer list


def test_the_timer_list_is_pysystemtrade_s_at_the_pin_after_the_guard(make_world):
    world = make_world()
    # upstream's own list, as the pin builds it: a change upstream fails here
    upstream_names = [
        name for name, _ in upstream.get_list_of_timer_functions_for_stack_handler()
    ]
    assert upstream_names == PIN_METHODS
    world.blobs.clear()
    world.handlers.clear()

    timers = guarded_stack_handler.get_list_of_timer_functions_for_stack_handler()

    # Built from upstream's list (one stack handler on its own dataBlob), the guard first
    assert [name for name, _ in timers] == [GUARD_METHOD] + PIN_METHODS
    (handler,) = world.handlers
    (handler_blob,) = world.blobs
    assert handler_blob.log_name == "stack_handler"
    guarded = timers[0][1]
    assert isinstance(guarded, paperGuardedStackHandler)
    assert all(timer_object is guarded for _, timer_object in timers)
    # processToRun reads object.data.log: the stack handler's own
    assert guarded.data is handler.data is handler_blob
    assert GUARD_METHOD == "afts3_paper_guard"


def test_the_timer_list_follows_upstream_s_list(make_world, monkeypatch):
    world = make_world()
    handler = FakeStackHandler(world.data_blob(log_name="stack_handler"))
    monkeypatch.setattr(
        upstream,
        "get_list_of_timer_functions_for_stack_handler",
        lambda: [(SENDS_ORDERS, handler), (CANCELS_ORDERS, handler)],
    )

    timers = guarded_stack_handler.get_list_of_timer_functions_for_stack_handler()

    assert [name for name, _ in timers] == [GUARD_METHOD, SENDS_ORDERS, CANCELS_ORDERS]


@pytest.mark.parametrize(
    "names_and_objects, fragment",
    [
        ("two_handlers", "one stack handler"),
        ("guard_name", GUARD_METHOD),
        ("data_name", "'data'"),
        ("empty", "no method"),
    ],
)
def test_an_upstream_list_the_guard_cannot_wrap_refuses_to_start(
    make_world, monkeypatch, names_and_objects, fragment
):
    world = make_world()
    first = FakeStackHandler(world.data_blob(log_name="stack_handler"))
    second = FakeStackHandler(world.data_blob(log_name="stack_handler"))
    lists = dict(
        two_handlers=[(SENDS_ORDERS, first), (CANCELS_ORDERS, second)],
        guard_name=[(GUARD_METHOD, first), (SENDS_ORDERS, first)],
        data_name=[("data", first), (SENDS_ORDERS, first)],
        empty=[],
    )
    monkeypatch.setattr(
        upstream,
        "get_list_of_timer_functions_for_stack_handler",
        lambda: lists[names_and_objects],
    )
    world.events.clear()

    with pytest.raises(GuardedStackHandlerError) as refused:
        guarded_stack_handler.run_stack_handler()

    assert fragment in str(refused.value)
    assert world.events == []
    assert world.control().last_start_time is None
    assert world.blob(PROCESS).log.criticals() == [str(refused.value)]


# A day of trading


def test_the_guard_runs_every_n_minutes_and_before_the_clean_up_on_its_own_blob(
    make_world,
):
    world = make_world()
    run_guarded_day(world)

    # The process's dataBlob, then the stack handler's (upstream's list), nothing else
    assert [blob.log_name for blob in world.blobs] == [PROCESS, "stack_handler"]
    handler_blob = world.blob("stack_handler")
    guard_runs = [when for when, what in world.events if what == "guard"]
    assert guard_runs == GUARD_RUNS_AND_CLEAN_UP
    assert world.guarded_data == [handler_blob] * len(GUARD_RUNS_AND_CLEAN_UP)
    # First in each pass it runs in, before the order methods
    for when in GUARD_RUNS:
        assert [what for at, what in world.events if at == when][0] == "guard"
    # and right before the clean-up that cancels broker orders
    assert [what for at, what in world.events if at == END] == [
        "guard",
        CANCELS_ORDERS,
        CLOSE_EVENT,
    ]
    # The connection it trades through is never closed here; processToRun closes
    # only the process's own dataBlob, at the end of the day
    assert not handler_blob.closed
    assert world.blob(PROCESS).closed
    assert world.events[-1] == (END, "close " + PROCESS)


def test_a_pass_changes_nothing(make_world):
    plain = make_world()
    upstream.run_stack_handler()
    upstream_events = plain.handler_events()
    upstream_control = plain.control()
    # The plain day sends orders every pass and cancels at the end
    assert [when for when, what in upstream_events if what == SENDS_ORDERS] == [
        "09:%02d" % at for at in range(1, DAY_MINUTES)
    ]
    assert upstream_events[-1] == (END, CANCELS_ORDERS)

    world = make_world()
    run_guarded_day(world)

    assert world.handler_events() == upstream_events
    assert [what for _, what in world.events if what not in PIN_METHODS] == [
        "guard"
    ] * len(GUARD_RUNS_AND_CLEAN_UP) + [CLOSE_EVENT]
    control = world.control()
    assert (control.status, control.currently_running) == (
        upstream_control.status,
        upstream_control.currently_running,
    )
    assert control.last_end_time is not None
    for blob in world.blobs:
        assert blob.log.criticals() == []
        assert [msg for level, msg in blob.log.messages if level == "warning"] == []


REFUSALS = dict(
    argnames="world_kwargs, reason",
    argvalues=[
        (dict(), REFUSAL),
        (
            dict(guard_error=RuntimeError("socket closed")),
            "the paper-account guard could not run (RuntimeError: socket closed)",
        ),
        (
            dict(guard_error=KeyError("broker_account")),
            "the paper-account guard could not run (KeyError: 'broker_account')",
        ),
    ],
    ids=["refused", "unexpected_error", "key_error"],
)


@pytest.mark.parametrize(**REFUSALS)
def test_a_refusal_stops_sending(make_world, world_kwargs, reason):
    world = make_world(refused_from=REFUSED_FROM, **world_kwargs)
    ended = run_refused_day(world)

    # STOP is set by the guard itself, before the next method: the process ends at
    # once, without the clean-up that cancels broker orders
    assert events_after(world, (REFUSED_AT, "guard")) == [
        (REFUSED_AT, STOP_EVENT),
        (REFUSED_AT, CLOSE_EVENT),
    ]
    sent = [when for when, what in world.events if what == SENDS_ORDERS]
    assert sent == ["09:%02d" % at for at in range(1, 11)]
    assert CANCELS_ORDERS not in [what for _, what in world.events]
    assert (
        ended
        == ENDED + reason + ". Resume by hand only: " + guarded_stack_handler.RESUME
    )
    control = world.control()
    # STOP stays set, so neither this nor a scheduled start runs again by itself
    assert control.status == "STOP"
    # The process ends cleanly: process control marked finished
    assert not control.currently_running
    assert control.last_end_time is not None

    handler_blob = world.blob("stack_handler")
    criticals = handler_blob.log.criticals()
    stopped = [msg for msg in criticals if msg.startswith(STOPPED)]
    assert len(stopped) == 1
    assert stopped[0].startswith(STOPPED + reason)
    assert STOP_SET in stopped[0]
    assert "step 11" in stopped[0]
    if reason == REFUSAL:
        # The guard's own critical first, then the stop
        assert criticals == [REFUSAL, stopped[0]]
    else:
        assert criticals == stopped
    # The clean-up refused at the end of the day says so, once
    warnings = [msg for level, msg in handler_blob.log.messages if level == "warning"]
    assert len(warnings) == 1
    assert warnings[0].startswith(CANCELS_ORDERS + " not run: ")
    assert not handler_blob.closed
    assert LIVE_LIKE not in " ".join(world.all_messages())


def test_a_refusal_at_the_first_guard_run_sends_nothing(make_world):
    world = make_world(refused_from=START)
    run_refused_day(world)

    assert world.handler_events() == []
    assert world.events == [
        ("09:01", "guard"),
        ("09:01", STOP_EVENT),
        ("09:01", CLOSE_EVENT),
    ]


def test_a_failed_stop_write_still_stops_sending(make_world):
    world = make_world(refused_from=REFUSED_FROM, stop_error=RuntimeError("no MongoDB"))
    run_refused_day(world)

    # processToRun still calls the methods (no STOP): each one refuses, the clean-up
    # at the end of the day too, with no guard run before it
    assert events_after(world, (REFUSED_AT, "guard")) == [
        (REFUSED_AT, STOP_EVENT),
        (END, CLOSE_EVENT),
    ]
    assert world.control().status == "GO"
    handler_blob = world.blob("stack_handler")
    (stopped,) = [m for m in handler_blob.log.criticals() if m.startswith(STOPPED)]
    assert (
        "process control could not be set to STOP (RuntimeError: no MongoDB)" in stopped
    )
    # Each refused method says so once, however many passes call it
    warnings = [msg for level, msg in handler_blob.log.messages if level == "warning"]
    refused = sorted(msg.split(" not run: ")[0] for msg in warnings)
    assert refused == sorted(EVERY_PASS + [CANCELS_ORDERS])


def test_a_later_pass_does_not_resume(make_world):
    # With the STOP write failed, the refused handler runs on; the session is back on
    # paper and the owner sets Go: it still sends nothing, and the guard does not run
    # again
    world = make_world(refused_from=REFUSED_FROM, stop_error=RuntimeError("no MongoDB"))
    world.at["09:15"] = lambda: setattr(world, "refused_from", None)
    world.at["09:20"] = lambda: world.store.change_status_to_go(PROCESS)
    run_refused_day(world)

    assert events_after(world, (REFUSED_AT, "guard")) == [
        (REFUSED_AT, STOP_EVENT),
        ("09:20", "GO " + PROCESS),
        (END, CLOSE_EVENT),
    ]
    assert world.guarded_data == [world.blob("stack_handler")] * 3


@pytest.mark.parametrize(
    "accounts_after, fragments",
    [
        # A Gateway restart or re-login closes the API connection: ib_async clears
        # the accounts it holds
        ([], ["the Gateway session reports no accounts"]),
        (
            [LIVE_LIKE],
            ["configured broker_account DU******* is not among", "U0******"],
        ),
    ],
    ids=["connection_closed", "live_session"],
)
def test_the_real_guard_on_the_stack_handler_s_connection(
    make_world, monkeypatch, accounts_after, fragments
):
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    world = make_world(
        real_guard=True, refused_from=REFUSED_FROM, accounts_after=accounts_after
    )
    run_refused_day(world)

    sent = [when for when, what in world.events if what == SENDS_ORDERS]
    assert sent[-1] == "09:10"
    assert world.events[-2:] == [(REFUSED_AT, STOP_EVENT), (REFUSED_AT, CLOSE_EVENT)]
    assert world.handler_events()[-1][0] == "09:10"
    handler_blob = world.blob("stack_handler")
    # The guard read the stack handler's connection, never another
    assert handler_blob.ib_connections == 3
    assert world.blob(PROCESS).ib_connections == 0
    passed = [m for level, m in handler_blob.log.messages if "guard passed" in m]
    assert len(passed) == 2
    refused, stopped = handler_blob.log.criticals()
    assert refused.startswith("Paper-account guard refused: ")
    assert stopped.startswith(STOPPED + refused)
    for fragment in fragments:
        assert fragment in refused
    everything = " ".join(world.all_messages())
    assert PAPER not in everything
    assert LIVE_LIKE not in everything


# Process-control status: the start, PAUSE and STOP


@pytest.mark.parametrize("status", ["pause", "stop", "no_run"])
def test_a_start_under_any_status_but_go_is_refused(make_world, monkeypatch, status):
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    # Under PAUSE the guard would never run while the clean-up still would; a STOP is
    # what a refusal leaves; the session is live all day
    world = make_world(
        real_guard=True, refused_from=START, accounts_after=[LIVE_LIKE], status=status
    )

    with pytest.raises(GuardedStackHandlerError) as refused:
        guarded_stack_handler.run_stack_handler()

    shown = dict(pause="PAUSE", stop="STOP", no_run="NO-RUN")[status]
    message = str(refused.value)
    assert message.startswith(
        "run_stack_handler's process-control status is %s, not GO" % shown
    )
    assert message.endswith("run_stack_handler not started")
    # Refused before the stack handler and its connection exist: nothing ran
    assert [blob.log_name for blob in world.blobs] == [PROCESS]
    assert world.blob(PROCESS).ib_connections == 0
    assert world.events == []
    assert world.control().last_start_time is None
    assert world.blob(PROCESS).log.criticals() == [message]


def test_a_status_that_cannot_be_read_refuses_to_start(make_world, monkeypatch):
    world = make_world()

    def unreadable(process_name):
        raise RuntimeError("no MongoDB")

    monkeypatch.setattr(world.store, "get_control_for_process_name", unreadable)

    with pytest.raises(GuardedStackHandlerError) as refused:
        guarded_stack_handler.run_stack_handler()

    assert str(refused.value).startswith(
        "could not read run_stack_handler's process-control status (RuntimeError: "
        "no MongoDB)"
    )
    assert world.events == []
    assert [blob.log_name for blob in world.blobs] == [PROCESS]


@pytest.mark.parametrize(
    "session_live, at_end",
    [
        (True, ["guard", STOP_EVENT, CLOSE_EVENT]),
        (False, ["guard", CANCELS_ORDERS, CLOSE_EVENT]),
    ],
    ids=["refused", "passed"],
)
def test_paused_before_the_first_pass_the_clean_up_waits_for_a_guard_run(
    make_world, session_live, at_end
):
    # PAUSE set after the start check, before the first pass: no method and no guard
    # runs all day, but the clean-up runs when the day ends, after a guard run
    world = make_world(refused_from=START if session_live else None)
    world.at["09:01"] = lambda: world.store.change_status_to_pause(PROCESS)
    if session_live:
        run_refused_day(world)
    else:
        run_guarded_day(world)

    assert world.events[0] == ("09:01", PAUSE_EVENT)
    assert [what for at, what in world.events if at == END] == at_end
    assert world.events == [("09:01", PAUSE_EVENT)] + [(END, what) for what in at_end]
    assert world.guarded_data == [world.blob("stack_handler")]


def test_paused_by_the_owner_then_stopped_the_clean_up_is_guarded(
    make_world, monkeypatch
):
    # The owner pauses at 09:05, the session is refused from 09:08 and the owner
    # stops at 09:20: the guard runs on the handler's connection before the clean-up
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    world = make_world(
        real_guard=True, refused_from=REFUSED_FROM, accounts_after=[LIVE_LIKE]
    )
    world.at["09:05"] = lambda: world.store.change_status_to_pause(PROCESS)
    world.at["09:20"] = lambda: world.store.change_status_to_stop(PROCESS)
    run_refused_day(world)

    assert [event for event in world.events if event[0] >= "09:05"] == [
        ("09:05", PAUSE_EVENT),
        ("09:20", STOP_EVENT),
        ("09:20", STOP_EVENT),
        ("09:20", CLOSE_EVENT),
    ]
    assert CANCELS_ORDERS not in [what for _, what in world.events]
    handler_blob = world.blob("stack_handler")
    # Read at 09:01, then right before the clean-up
    assert handler_blob.ib_connections == 2
    refused, stopped = handler_blob.log.criticals()
    assert refused.startswith("Paper-account guard refused: ")
    assert stopped.startswith(STOPPED + refused)
    assert LIVE_LIKE not in " ".join(world.all_messages())


def test_the_guard_runs_before_every_method_that_runs_on_completion(make_world):
    # Which methods run on completion comes from the control config, not a name
    methods = example_methods()
    methods[PROCESS]["handle_completed_orders"] = dict(run_on_completion_only=True)
    world = make_world(methods=methods)
    run_guarded_day(world)

    assert "handle_completed_orders" not in [
        what for at, what in world.events if at < END
    ]
    assert [what for at, what in world.events if at == END] == [
        "guard",
        "handle_completed_orders",
        "guard",
        CANCELS_ORDERS,
        CLOSE_EVENT,
    ]


def test_a_guard_error_before_the_clean_up_refuses_it(make_world):
    # The guard passes all day and fails right before the clean-up
    world = make_world(
        refused_from=START + datetime.timedelta(minutes=DAY_MINUTES),
        guard_error=RuntimeError("socket closed"),
    )
    run_refused_day(world)

    assert [what for at, what in world.events if at == END] == [
        "guard",
        STOP_EVENT,
        CLOSE_EVENT,
    ]
    assert CANCELS_ORDERS not in [what for _, what in world.events]
    (stopped,) = world.blob("stack_handler").log.criticals()
    assert stopped.startswith(
        STOPPED + "the paper-account guard could not run (RuntimeError: socket closed)"
    )


def test_run_guarded_exits_non_zero_after_a_refused_day(make_world, monkeypatch):
    # The whole entry point: the start checks pass on their own dataBlob, the
    # bridge's stack handler runs and its guard refuses at 09:11
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    new_york = zoneinfo.ZoneInfo("America/New_York")
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: new_york)
    world = make_world(refused_from=REFUSED_FROM)
    start_guard = FakeData(PAPER, [PAPER])

    with pytest.raises(GuardedStackHandlerError, match="^" + ENDED):
        run_guarded.main(
            ["run_stack_handler"],
            data_factory=lambda: start_guard,
            band_age_data_factory=no_band_age_check,
            position_data_factory=no_position_check,
            config_factory=lambda: Config(
                dict(price_stamp_timezone="America/New_York")
            ),
        )

    assert start_guard.closed
    assert world.events[-2:] == [(REFUSED_AT, STOP_EVENT), (REFUSED_AT, CLOSE_EVENT)]


def no_band_age_check():
    raise AssertionError("the stack handler is not checked for band age")


def no_position_check():
    raise AssertionError("the stack handler's positions are not checked")


# The guard's schedule


def diag_for(monkeypatch, methods: dict):
    # diagControlProcess on a fake dataBlob, reading the pin's defaults and methods
    world = World(methods=methods)
    monkeypatch.setattr(control_process, "get_control_config", world.control_config)
    return control_process.diagControlProcess(world.data_blob(log_name=PROCESS))


def test_the_example_control_config_repeats_the_guard(monkeypatch):
    example = example_methods()
    assert example[PROCESS] == {
        GUARD_METHOD: dict(frequency=GUARD_EVERY, max_executions=-1)
    }

    with_example = diag_for(monkeypatch, example)
    guard = with_example.get_method_timer_parameters(PROCESS, GUARD_METHOD)
    others = {
        method: with_example.get_method_timer_parameters(PROCESS, method)
        for method in PIN_METHODS
    }
    stop_time = with_example.get_stop_time(PROCESS)
    plain = diag_for(monkeypatch, {})

    assert (
        guard.frequency_minutes,
        guard.max_executions,
        guard.run_on_completion_only,
    ) == (GUARD_EVERY, -1, False)
    # The example's entry merges with pysystemtrade's: the other methods keep theirs
    for method in PIN_METHODS:
        assert others[method] == plain.get_method_timer_parameters(PROCESS, method)
    assert others[CANCELS_ORDERS].run_on_completion_only
    assert stop_time == plain.get_stop_time(PROCESS) == datetime.time(19, 45)


SCHEDULES = dict(
    argnames="entry, fragment",
    argvalues=[
        (None, "frequency 60, max_executions 1, run_on_completion_only False"),
        (dict(frequency=5), "max_executions 1"),
        (dict(frequency=5, max_executions=10), "max_executions 10"),
        (dict(frequency=5, max_executions=0), "max_executions 0"),
        (
            dict(frequency=5, max_executions=-1, run_on_completion_only=True),
            "run_on_completion_only True",
        ),
        (dict(frequency=-1, max_executions=-1), "frequency -1"),
        (dict(frequency="5", max_executions=-1), "frequency '5'"),
        (dict(frequency=True, max_executions=-1), "frequency True"),
        (dict(frequency=math.nan, max_executions=-1), "frequency nan"),
        (dict(frequency=None, max_executions=-1), "frequency None"),
        (dict(frequency=61, max_executions=-1), "frequency 61"),
        (dict(frequency=1440, max_executions=-1), "frequency 1440"),
    ],
    ids=[
        "no_entry",
        "once",
        "ten_times",
        "never",
        "on_completion",
        "negative",
        "string",
        "bool",
        "nan",
        "none",
        "over_an_hour",
        "once_a_day",
    ],
)


@pytest.mark.parametrize(**SCHEDULES)
def test_a_guard_that_would_not_repeat_refuses_to_start(make_world, entry, fragment):
    methods = example_methods()
    if entry is None:
        del methods[PROCESS][GUARD_METHOD]
    else:
        methods[PROCESS][GUARD_METHOD] = entry
    world = make_world(methods=methods)

    with pytest.raises(GuardedStackHandlerError) as refused:
        guarded_stack_handler.run_stack_handler()

    message = str(refused.value)
    assert fragment in message
    assert "process_configuration_methods" in message
    assert "a frequency of 0 to 60 minutes" in message
    # Nothing ran, the guard included, and the process never started
    assert world.events == []
    assert world.control().last_start_time is None
    assert not world.control().currently_running
    assert world.blob(PROCESS).log.criticals() == [message]


@pytest.mark.parametrize(
    "frequency, guard_runs",
    [
        (0, ["09:%02d" % at for at in range(1, DAY_MINUTES)] + [END]),
        (60, ["09:01", END]),
    ],
    ids=["every_pass", "hourly"],
)
def test_frequencies_from_0_to_60_minutes_are_accepted(
    make_world, frequency, guard_runs
):
    methods = example_methods()
    methods[PROCESS][GUARD_METHOD] = dict(frequency=frequency, max_executions=-1)
    world = make_world(methods=methods)
    run_guarded_day(world)

    assert [when for when, what in world.events if what == "guard"] == guard_runs


# The wrapped methods


def test_the_wrapped_methods_are_the_stack_handler_s():
    calls = []

    class handler:
        data = "the stack handler's dataBlob"

        def process_fills_stack(self, **kwargs):
            calls.append(kwargs)
            return "result"

    guarded = paperGuardedStackHandler(handler(), ["process_fills_stack"])

    assert guarded.data == "the stack handler's dataBlob"
    assert guarded.process_fills_stack(a=1) == "result"
    assert calls == [dict(a=1)]
    assert guarded.refusal is None
    with pytest.raises(AttributeError):
        guarded.create_broker_orders_from_contract_orders
    # The guard runs before methods it wraps only
    with pytest.raises(GuardedStackHandlerError, match="safe_stack_removal"):
        guarded.guard_before_methods(["safe_stack_removal"])


# Upstream's behaviour the stop relies on (task 27, step 1)


def test_upstream_pause_skips_methods_but_not_the_clean_up(make_world):
    world = make_world()
    world.at["09:05"] = lambda: world.store.change_status_to_pause(PROCESS)
    upstream.run_stack_handler()

    # No method from 09:05, but the clean-up that cancels broker orders still runs
    # when the day ends
    assert world.handler_events()[-2][0] == "09:04"
    assert world.handler_events()[-1] == (END, CANCELS_ORDERS)


def test_upstream_refuses_a_start_under_stop_but_not_under_pause(make_world):
    stopped = make_world(status="stop")
    upstream.run_stack_handler()
    assert stopped.events == []
    assert stopped.control().last_start_time is None

    # Under PAUSE it starts, runs no method all day, and cleans up at the end
    paused = make_world(status="pause")
    upstream.run_stack_handler()
    assert paused.handler_events() == [(END, CANCELS_ORDERS)]


def test_upstream_stop_runs_the_clean_up(make_world):
    world = make_world()
    world.at["09:05"] = lambda: world.store.change_status_to_stop(PROCESS)
    upstream.run_stack_handler()

    assert world.handler_events()[-2][0] == "09:04"
    assert world.handler_events()[-1] == ("09:05", CANCELS_ORDERS)


def test_upstream_a_method_that_raises_ends_the_process_without_the_clean_up(
    make_world,
):
    world = make_world()

    def boom():
        raise RuntimeError("boom")

    world.actions[("09:05", "spawn_children_from_new_instrument_orders")] = boom

    with pytest.raises(RuntimeError, match="boom"):
        upstream.run_stack_handler()

    assert world.handler_events()[-1] == (
        "09:05",
        "spawn_children_from_new_instrument_orders",
    )
    assert CANCELS_ORDERS not in [what for _, what in world.events]
    # Left marked running: a restart is refused as already running
    assert world.control().currently_running


def test_upstream_s_clean_up_cancels_broker_orders_when_the_process_ends():
    defaults = yaml.load(PIN_CONTROL_CONFIG.read_text(), Loader=yaml.FullLoader)
    methods = defaults["process_configuration_methods"][PROCESS]
    assert methods[CANCELS_ORDERS] == dict(run_on_completion_only=True)
    assert sorted(methods) == sorted(PIN_METHODS)

    calls = []
    handler = object.__new__(stackHandler)
    handler._log = FakeLog()
    handler.cancel_and_confirm_all_broker_orders = lambda **kwargs: calls.append(
        ("cancel", kwargs)
    )
    handler.process_fills_stack = lambda: calls.append(("fills", {}))
    handler.handle_completed_orders = lambda **kwargs: calls.append(("completed", {}))
    handler.remove_all_deactivated_orders_from_stack = lambda: calls.append(
        ("remove", {})
    )

    handler.safe_stack_removal()

    assert calls[0] == ("cancel", dict(log_critical_on_timeout=True))


def test_the_module_carries_the_notice():
    first_line = Path(guarded_stack_handler.__file__).read_text().splitlines()[0]
    assert first_line == '"""' + NOTICE
