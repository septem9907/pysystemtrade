"""
Tests for the guarded entry point of the order processes (FR-I12). No test connects
to IB or MongoDB: the guard's dataBlob, the guard and the resolver are fakes, and the
test that resolves the real paths at the pin blocks every socket connection.
"""

import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

from syscore.objects import resolve_function

from afts3_bridge import paper_guard, run_guarded
from afts3_bridge.paper_guard import PaperAccountError
from afts3_bridge.tests.test_paper_guard import LIVE_LIKE, PAPER, FakeData

CHECKOUT_ROOT = Path(__file__).resolve().parents[2]

# The scheduled and runbook processes that create or send orders, with their
# functions at the pin
EXPECTED_PROCESSES = {
    "update_strategy_orders": "sysproduction.update_strategy_orders.update_strategy_orders",
    "run_strategy_order_generator": "sysproduction.run_strategy_order_generator.run_strategy_order_generator",
    "run_stack_handler": "sysproduction.run_stack_handler.run_stack_handler",
}
PROCESS_NAMES = sorted(EXPECTED_PROCESSES)

PASS_START = "PASS: the Gateway session is on paper accounts only; starting "
REFUSAL = (
    "Paper-account guard refused: not a paper account by the rule (prefixes DU): "
    "U*******"
)


class FakeBlob:
    """The guard's dataBlob: main only builds it, hands it to the guard and closes it"""

    def __init__(self, world, close_error=None):
        self._world = world
        self._close_error = close_error
        self.closed = False

    def close(self):
        self._world.events.append("close")
        if self._close_error is not None:
            raise self._close_error
        self.closed = True


class World:
    """The fakes main is given, recording in order what main does with them"""

    def __init__(
        self, refuse=False, guard_error=None, close_error=None, process_error=None
    ):
        self.events = []
        self.blob = FakeBlob(self, close_error=close_error)
        self.blob_closed_when_the_process_ran = None
        self._refuse = refuse
        self._guard_error = guard_error
        self._process_error = process_error

    def data_factory(self):
        self.events.append("factory")
        return self.blob

    def guard(self, data):
        assert data is self.blob
        self.events.append("guard")
        if self._guard_error is not None:
            raise self._guard_error
        if self._refuse:
            raise PaperAccountError(REFUSAL)

    def resolve(self, path):
        self.events.append(("resolve", path))
        return self.process

    def process(self):
        self.events.append("process")
        self.blob_closed_when_the_process_ran = self.blob.closed
        print("process output")
        if self._process_error is not None:
            raise self._process_error


@pytest.fixture
def make_world(monkeypatch):
    def make(**kwargs) -> World:
        world = World(**kwargs)
        monkeypatch.setattr(run_guarded, "require_paper_account", world.guard)
        return world

    return make


def run(world: World, argv) -> int:
    return run_guarded.main(
        argv, data_factory=world.data_factory, resolve=world.resolve
    )


@pytest.mark.parametrize("process", PROCESS_NAMES)
def test_guarded_refuses_and_runs_nothing(make_world, capsys, process):
    world = make_world(refuse=True)
    assert run(world, [process]) == 1

    # Neither resolved nor run; the guard's blob is still closed
    assert world.events == ["factory", "guard", "close"]
    out = capsys.readouterr().out
    assert out.splitlines() == ["FAIL: " + REFUSAL]
    assert "PASS" not in out
    assert "process output" not in out


@pytest.mark.parametrize("process", PROCESS_NAMES)
def test_guarded_runs_the_process_after_a_pass(make_world, capsys, process):
    world = make_world()
    assert run(world, [process]) == 0

    assert world.events == [
        "factory",
        "guard",
        "close",
        ("resolve", EXPECTED_PROCESSES[process]),
        "process",
    ]
    assert capsys.readouterr().out.splitlines() == [
        PASS_START + process,
        "process output",
    ]


@pytest.mark.parametrize("resolved", [None, "not a function"], ids=repr)
def test_guarded_a_path_that_resolves_to_no_function_runs_nothing(
    make_world, capsys, resolved
):
    # resolve_function returns None for a missing attribute: PASS "starting" must not
    # be printed before a TypeError
    world = make_world()
    world.process = resolved
    assert run(world, ["run_stack_handler"]) == 1

    path = EXPECTED_PROCESSES["run_stack_handler"]
    assert world.events == ["factory", "guard", "close", ("resolve", path)]
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "FAIL: %s does not resolve to a function (%r): nothing started"
        % (path, resolved)
    ]


def test_guarded_lets_the_process_exceptions_propagate(make_world, capsys):
    world = make_world(process_error=RuntimeError("stack handler stopped"))
    with pytest.raises(RuntimeError, match="stack handler stopped"):
        run(world, ["run_stack_handler"])

    assert world.events[-1] == "process"
    assert capsys.readouterr().out.splitlines()[0] == PASS_START + "run_stack_handler"


def test_guarded_closes_the_guard_blob_before_the_process(make_world, capsys):
    # The close releases the guard's IB client id before the process takes its own
    world = make_world()
    assert run(world, ["run_stack_handler"]) == 0
    assert world.blob_closed_when_the_process_ran is True

    # A failed close does not change the guard's verdict: a warning, then the process
    world = make_world(close_error=RuntimeError("client id not released"))
    assert run(world, ["run_stack_handler"]) == 0
    assert world.events[-3:] == [
        "close",
        ("resolve", EXPECTED_PROCESSES["run_stack_handler"]),
        "process",
    ]
    captured = capsys.readouterr()
    assert "client id not released" in captured.err
    assert PASS_START + "run_stack_handler" in captured.out.splitlines()


def test_guarded_an_unexpected_guard_error_runs_nothing(make_world, capsys):
    world = make_world(guard_error=RuntimeError("log handler failed"))
    with pytest.raises(RuntimeError, match="log handler failed"):
        run(world, ["run_stack_handler"])

    assert world.events == ["factory", "guard", "close"]
    assert "PASS" not in capsys.readouterr().out


def test_guarded_uses_the_paper_account_guard(monkeypatch, capsys):
    # The real guard on a fake Gateway session: refused, then passed
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    resolved = []

    def resolve(path):
        resolved.append(path)
        return lambda: None

    live = FakeData(LIVE_LIKE, [LIVE_LIKE])
    assert (
        run_guarded.main(
            ["run_stack_handler"], data_factory=lambda: live, resolve=resolve
        )
        == 1
    )
    assert resolved == []
    assert live.closed
    assert len(live.log.criticals()) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[-1].startswith("FAIL: Paper-account guard refused: ")
    assert LIVE_LIKE not in out

    paper = FakeData(PAPER, [PAPER])
    assert (
        run_guarded.main(
            ["run_stack_handler"], data_factory=lambda: paper, resolve=resolve
        )
        == 0
    )
    assert resolved == [EXPECTED_PROCESSES["run_stack_handler"]]
    assert paper.closed
    assert capsys.readouterr().out.splitlines() == [PASS_START + "run_stack_handler"]


@pytest.mark.parametrize(
    "argv",
    [
        ["update_system_backtests"],
        ["interactive_order_stack"],
        ["Run_Stack_Handler"],
        ["sysproduction.run_stack_handler.run_stack_handler"],
    ],
    ids=repr,
)
def test_guarded_unknown_process_exits_1(make_world, capsys, argv):
    world = make_world()
    assert run(world, argv) == 1

    assert world.events == []
    captured = capsys.readouterr()
    assert "invalid choice" in captured.err
    assert "PASS" not in captured.out


@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["-h"],
        ["run_stack_handler", "--help"],
        [],
        ["run_stack_handler", "update_strategy_orders"],
        ["--no-such-option", "run_stack_handler"],
    ],
    ids=repr,
)
def test_guarded_help_exits_1(make_world, capsys, argv):
    # Exit 0 must mean the guard passed and the process ran: help and usage errors exit 1
    world = make_world()
    assert run(world, argv) == 1

    assert world.events == []
    captured = capsys.readouterr()
    assert "PASS" not in captured.out
    if "--help" in argv or "-h" in argv:
        for process in PROCESS_NAMES:
            assert process in captured.out


def test_guarded_setup_failure_exits_1(make_world, capsys):
    world = make_world()

    def broken_factory():
        world.events.append("factory")
        raise RuntimeError("no MongoDB")

    assert (
        run_guarded.main(
            ["run_stack_handler"], data_factory=broken_factory, resolve=world.resolve
        )
        == 1
    )
    assert world.events == ["factory"]
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "FAIL: could not set up pysystemtrade's data (RuntimeError: no MongoDB)"
    ]


# Run in a fresh interpreter, so every import happens here with sockets blocked
RESOLVE_PROBE = r"""
import inspect, json, socket, threading

attempts = []


def blocked(self, address, *args, **kwargs):
    attempts.append(repr(address))
    raise OSError("connection blocked by the test")


socket.socket.connect = blocked
socket.socket.connect_ex = blocked

from syscore.objects import resolve_function
from afts3_bridge.run_guarded import GUARDED_PROCESSES

resolved = {}
for name, path in GUARDED_PROCESSES.items():
    function = resolve_function(path)
    required = [
        parameter.name
        for parameter in inspect.signature(function).parameters.values()
        if parameter.default is parameter.empty
        and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
    ]
    resolved[name] = dict(
        path="%s.%s" % (function.__module__, function.__qualname__),
        required=required,
    )

threads = [thread.name for thread in threading.enumerate()]
print(json.dumps(dict(resolved=resolved, attempts=attempts, threads=threads)))
"""


def test_guarded_processes_resolve_at_the_pin():
    assert run_guarded.GUARDED_PROCESSES == EXPECTED_PROCESSES
    main_parameters = inspect.signature(run_guarded.main).parameters
    assert main_parameters["resolve"].default is resolve_function
    # The guard runs on a dataBlob of its own, not one a caller passes in
    assert main_parameters["data_factory"].default is run_guarded.guard_data_blob

    done = subprocess.run(
        [sys.executable, "-c", RESOLVE_PROBE],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    probe = json.loads(done.stdout.splitlines()[-1])

    # Each name resolves to its own function, which main calls without arguments
    assert probe["resolved"] == {
        name: dict(path=path, required=[]) for name, path in EXPECTED_PROCESSES.items()
    }
    for name, path in EXPECTED_PROCESSES.items():
        assert path.rsplit(".", 1)[1] == name

    # Importing the process modules opens no connection and starts no client thread
    assert probe["attempts"] == []
    assert probe["threads"] == ["MainThread"]
