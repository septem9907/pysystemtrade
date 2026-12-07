"""
Tests for the paper-account guard (FR-I12). No test connects to IB or MongoDB: the
Gateway session, the log and the dataBlob around them are fakes; the config is a real
pysystemtrade Config.
"""

import pytest

from sysdata.config.configdata import Config

from afts3_bridge import check_paper_account, paper_guard
from afts3_bridge.paper_guard import (
    PaperAccountError,
    is_paper_account,
    paper_account_problem,
    require_paper_account,
)

# Placeholder ids in IB's forms (paper "DU...", live "U..."); not real accounts
PAPER = "DU0000001"
PAPER_2 = "DU0000002"
LIVE_LIKE = "U0000001"


class FakeIB:
    """The part of ib_async.IB the guard reads"""

    def __init__(self, accounts, error=None):
        self._accounts = list(accounts)
        self._error = error

    def managedAccounts(self):
        if self._error is not None:
            raise self._error
        return list(self._accounts)


class FakeConnection:
    """Stands in for sysbrokers.IB.ib_connection.connectionIB"""

    def __init__(self, ib):
        self.ib = ib


class FakeLog:
    def __init__(self):
        self.messages = []

    def _record(self, level, msg, *args, **kwargs):
        self.messages.append((level, msg % args if args else msg))

    def debug(self, msg, *args, **kwargs):
        self._record("debug", msg, *args)

    def info(self, msg, *args, **kwargs):
        self._record("info", msg, *args)

    def warning(self, msg, *args, **kwargs):
        self._record("warning", msg, *args)

    def error(self, msg, *args, **kwargs):
        self._record("error", msg, *args)

    def critical(self, msg, *args, **kwargs):
        self._record("critical", msg, *args)

    def criticals(self):
        return [msg for level, msg in self.messages if level == "critical"]


class FakeData:
    """
    The parts of sysdata.data_blob.dataBlob the guard and the script use. Like
    dataBlob.ib_conn, a connection is kept once made and tried again after a failure.
    """

    def __init__(self, broker_account, managed=(), read_error=None, conn_error=None):
        config_dict = (
            {} if broker_account is None else dict(broker_account=broker_account)
        )
        self.config = Config(config_dict)
        self.log = FakeLog()
        self._ib = FakeIB(managed, error=read_error)
        self._conn_error = conn_error
        self._conn = None
        self.connection_attempts = 0
        self.closed = False

    @property
    def ib_conn(self):
        if self._conn is None:
            self.connection_attempts += 1
            if self._conn_error is not None:
                raise self._conn_error
            self._conn = FakeConnection(self._ib)
        return self._conn

    def close(self):
        self.closed = True


PASS_LINE = "PASS: the Gateway session is on paper accounts only"


@pytest.fixture
def paper_rule(monkeypatch):
    # The expected form of an individual paper account id, still to be confirmed
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))


@pytest.fixture
def unconfirmed_rule(monkeypatch):
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ())


def assert_refused(data: FakeData, *fragments: str) -> str:
    with pytest.raises(PaperAccountError) as excinfo:
        require_paper_account(data)
    message = str(excinfo.value)
    for fragment in fragments:
        assert fragment in message
    assert data.log.criticals() == [message]
    return message


def test_guard_accepts_paper(paper_rule):
    assert is_paper_account(PAPER)
    assert paper_account_problem(PAPER, [PAPER]) is None
    assert paper_account_problem(PAPER, [PAPER_2, PAPER]) is None

    data = FakeData(PAPER, [PAPER, PAPER_2])
    assert require_paper_account(data) is None
    assert data.log.criticals() == []


def test_guard_refuses_live_like_id(paper_rule):
    assert not is_paper_account(LIVE_LIKE)
    assert "not a paper account" in paper_account_problem(LIVE_LIKE, [LIVE_LIKE])

    message = assert_refused(FakeData(LIVE_LIKE, [LIVE_LIKE]), "not a paper account")
    # The reason reaches the log (file, email): it must not carry the account id
    assert LIVE_LIKE not in message


def test_guard_refuses_configured_not_managed(paper_rule):
    assert "not among" in paper_account_problem(PAPER, [PAPER_2])

    message = assert_refused(FakeData(PAPER, [PAPER_2]), "not among")
    assert PAPER not in message
    assert PAPER_2 not in message


def test_guard_refuses_no_accounts(paper_rule):
    assert "no accounts" in paper_account_problem(PAPER, [])

    assert_refused(FakeData(PAPER, []), "no accounts")


def test_guard_refuses_when_the_accounts_cannot_be_read(paper_rule):
    assert_refused(
        FakeData(PAPER, [PAPER], read_error=RuntimeError("Gateway went away")),
        "Gateway went away",
    )
    assert_refused(
        FakeData(PAPER, [PAPER], conn_error=ConnectionRefusedError("refused")),
        "ConnectionRefusedError",
    )


def test_guard_refuses_when_the_accounts_cannot_be_checked(paper_rule):
    # A malformed session list makes the check itself fail: still a logged refusal
    assert_refused(FakeData(PAPER, [PAPER, None]), "could not check the accounts")


def test_guard_refuses_mixed_accounts(paper_rule):
    assert "not a paper account" in paper_account_problem(PAPER, [PAPER, LIVE_LIKE])

    message = assert_refused(FakeData(PAPER, [PAPER, LIVE_LIKE]), "not a paper account")
    assert LIVE_LIKE not in message


def test_guard_refuses_missing_config(paper_rule):
    assert "broker_account is not set" in paper_account_problem(None, [PAPER])
    assert "broker_account is not set" in paper_account_problem("", [PAPER])

    # pysystemtrade's Config raises missingData for an absent element
    assert_refused(FakeData(None, [PAPER]), "broker_account is not set")


def test_guard_refuses_every_id_until_the_rule_is_confirmed(unconfirmed_rule):
    assert not is_paper_account(PAPER)

    problem = paper_account_problem(PAPER, [PAPER])
    assert problem is not None
    assert "unconfirmed" in problem
    assert "check_paper_account" in problem
    assert "--show" in problem
    # The expected form, and a warning not to take the rule from a live login
    assert "DU... for an individual paper account" in problem
    assert "never take the rule from" in problem

    assert_refused(FakeData(PAPER, [PAPER]), "unconfirmed", "--show")


def test_the_shipped_rule_is_well_formed_and_refuses_live_ids():
    """
    Reads the rule as shipped, so Step 1 of the plan changes only the constant
    PAPER_ACCOUNT_PREFIXES: before it the rule is empty, after it this test checks
    the confirmed rule is a tuple of non-empty strings that a live-like id fails.
    """
    rule = paper_guard.PAPER_ACCOUNT_PREFIXES
    assert isinstance(rule, tuple)
    assert all(isinstance(prefix, str) and len(prefix) > 0 for prefix in rule)
    assert not is_paper_account(LIVE_LIKE)
    assert paper_account_problem(LIVE_LIKE, [LIVE_LIKE]) is not None


def test_a_string_rule_is_refused(monkeypatch):
    # ("DU") is this same string, not a tuple: its letters would match any U... id
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", "DU")
    assert not is_paper_account(LIVE_LIKE)
    assert not is_paper_account(PAPER)

    problem = paper_account_problem(LIVE_LIKE, [LIVE_LIKE])
    assert "malformed" in problem
    assert "type str, length 2;" in problem

    assert_refused(FakeData(LIVE_LIKE, [LIVE_LIKE]), "malformed", "type str, length 2;")


@pytest.mark.parametrize("rule", [("",), ("DU", ""), ["DU"], ("DU", 1), None], ids=repr)
def test_other_malformed_rules_are_refused(monkeypatch, rule):
    # A blank entry, a list or a non-string must never widen what counts as paper
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", rule)
    assert not is_paper_account(LIVE_LIKE)
    assert not is_paper_account(PAPER)
    assert "malformed" in paper_account_problem(PAPER, [PAPER])

    assert_refused(FakeData(PAPER, [PAPER]), "malformed")


@pytest.mark.parametrize(
    "rule, fragments",
    [
        (LIVE_LIKE, ["malformed", "type str, length 8;"]),
        (
            (LIVE_LIKE, ""),
            ["malformed", "type tuple, length 2 (str of length 8, str of length 0);"],
        ),
        ([LIVE_LIKE], ["malformed", "type list, length 1 (str of length 8);"]),
        ((LIVE_LIKE, None), ["malformed", "(str of length 8, NoneType);"]),
        ((LIVE_LIKE,), ["not a paper account by the rule (prefixes U0******)"]),
    ],
    ids=repr,
)
def test_rule_problem_does_not_print_the_value(monkeypatch, capsys, rule, fragments):
    # A live id typed into the rule by mistake must not reach the log (file, email)
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", rule)

    problem = paper_account_problem(PAPER, [PAPER])
    message = assert_refused(FakeData(PAPER, [PAPER]), *fragments)
    assert (
        check_paper_account.main([], data_factory=lambda: FakeData(PAPER, [PAPER])) == 1
    )
    out = capsys.readouterr().out
    for text in (problem, message, out):
        for fragment in fragments:
            assert fragment in text
        assert LIVE_LIKE not in text
        assert LIVE_LIKE[1:] not in text


def test_check_paper_account_exit_codes(paper_rule, capsys, monkeypatch):
    passing = FakeData(PAPER, [PAPER])
    assert check_paper_account.main([], data_factory=lambda: passing) == 0
    assert passing.closed
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == PASS_LINE
    assert PAPER not in out

    failing = FakeData(LIVE_LIKE, [LIVE_LIKE])
    assert check_paper_account.main([], data_factory=lambda: failing) == 1
    assert failing.closed
    out = capsys.readouterr().out
    assert out.splitlines()[-1].startswith("FAIL: ")
    assert "not a paper account" in out
    assert PASS_LINE not in out

    showing = FakeData(PAPER, [PAPER, PAPER_2])
    assert check_paper_account.main(["--show"], data_factory=lambda: showing) == 0
    shown = capsys.readouterr().out
    assert PAPER in shown and PAPER_2 in shown
    assert shown.splitlines()[-1] == PASS_LINE
    assert showing.closed

    def broken_factory():
        raise RuntimeError("no MongoDB")

    assert check_paper_account.main([], data_factory=broken_factory) == 1
    assert "no MongoDB" in capsys.readouterr().out

    # Step 1 of the plan: --show still lists the ids while the rule is unconfirmed
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ())
    unconfirmed = FakeData(PAPER, [PAPER])
    assert check_paper_account.main(["--show"], data_factory=lambda: unconfirmed) == 1
    out = capsys.readouterr().out
    assert PAPER in out
    assert "unconfirmed" in out
    assert unconfirmed.closed


def test_check_paper_account_show_connects_once(paper_rule, capsys):
    # Each attempt by dataBlob is several IB connections, each logged as critical
    unreachable = FakeData(PAPER, [PAPER], conn_error=ConnectionRefusedError("refused"))
    assert check_paper_account.main(["--show"], data_factory=lambda: unreachable) == 1
    assert unreachable.connection_attempts == 1
    assert len(unreachable.log.criticals()) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[-1].startswith("FAIL: ")
    assert "could not read the accounts" in out
    assert unreachable.closed


@pytest.mark.parametrize("argv", [["--help"], ["--no-such-option"]], ids=repr)
def test_check_paper_account_exits_1_unless_the_guard_ran_and_passed(
    paper_rule, capsys, argv
):
    # Exit 0 means only that the guard passed: help and usage errors exit 1
    built = []

    def factory():
        built.append(True)
        return FakeData(PAPER, [PAPER])

    assert check_paper_account.main(argv, data_factory=factory) == 1
    assert built == []
    assert PASS_LINE not in capsys.readouterr().out
