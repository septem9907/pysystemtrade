"""
Paper-account guard for the AFTS3 bridge (FR-I12)

pysystemtrade passes broker_account to ib.connect but never checks what kind of
account it is. Before optimal positions are written, or any order process starts,
the guard asks the Gateway session itself which accounts it manages and refuses
unless the configured broker_account is one of them and every one is a paper account.

Refusal reasons are logged (file, email), so they never carry a full account id;
check_paper_account --show prints the ids on the terminal.
"""

from typing import NoReturn, Sequence

from syscore.exceptions import missingData
from sysdata.data_blob import dataBlob

# How IB marks a paper account id: a tuple of prefixes, such as ("DU",). Empty until
# the owner confirms the form with the Gateway logged in to the paper account, so
# until then every id is refused.
PAPER_ACCOUNT_PREFIXES: tuple[str, ...] = ()

CONFIRM_THE_RULE = (
    "the expected form is DU... for an individual paper account, to be confirmed: "
    "run 'python -m afts3_bridge.check_paper_account --show' with the Gateway "
    "logged in to the paper account and set PAPER_ACCOUNT_PREFIXES in "
    'afts3_bridge/paper_guard.py to the confirmed form, a tuple such as ("DU",). '
    "Ids of another form (U... is a live individual account) mean the Gateway is not "
    "on the paper account: log out and stop, never take the rule from them"
)


class PaperAccountError(Exception):
    pass


def is_paper_account(account_id: str) -> bool:
    if _rule_problem() is not None:
        return False

    return any(account_id.startswith(prefix) for prefix in PAPER_ACCOUNT_PREFIXES)


def paper_account_problem(configured: str | None, managed: Sequence[str]) -> str | None:
    """
    Why trading must not go ahead, or None when the session is on paper accounts only
    """
    rule_problem = _rule_problem()
    if rule_problem is not None:
        return rule_problem

    if configured is None or configured == "":
        return "broker_account is not set in the private config"

    if len(managed) == 0:
        return "the Gateway session reports no accounts"

    if configured not in managed:
        return "configured broker_account %s is not among the session's accounts %s" % (
            _masked(configured),
            _masked_list(managed),
        )

    if len(PAPER_ACCOUNT_PREFIXES) == 0:
        return "the paper-account rule is unconfirmed (no prefixes): %s" % (
            CONFIRM_THE_RULE
        )

    not_paper = [
        account_id for account_id in managed if not is_paper_account(account_id)
    ]
    if len(not_paper) > 0:
        return "not a paper account by the rule (prefixes %s): %s" % (
            _masked_list(PAPER_ACCOUNT_PREFIXES),
            _masked_list(not_paper),
        )

    return None


def require_paper_account(data: dataBlob) -> None:
    """
    Raise PaperAccountError, after logging it as critical, unless the IB Gateway
    session belongs to paper accounts only. Any error reading or checking refuses.
    """
    try:
        configured = _configured_broker_account(data)
        managed = managed_accounts(data)
    except Exception as e:
        refuse_unreadable_accounts(data, e)

    try:
        problem = paper_account_problem(configured, managed)
    except Exception as e:
        problem = "could not check the accounts (%s)" % _describe(e)

    if problem is not None:
        _refuse(data, problem)

    data.log.debug("Paper-account guard passed: %d paper account(s)" % len(managed))


def managed_accounts(data: dataBlob) -> list[str]:
    """The account ids the Gateway session manages; connects through data.ib_conn"""
    return list(data.ib_conn.ib.managedAccounts())


def refuse_unreadable_accounts(data: dataBlob, error: Exception) -> NoReturn:
    _refuse(data, "could not read the accounts (%s)" % _describe(error))


def _refuse(data: dataBlob, problem: str) -> NoReturn:
    message = "Paper-account guard refused: %s" % problem
    data.log.critical(message)
    raise PaperAccountError(message)


def _rule_problem() -> str | None:
    # A string such as ("DU") would be read letter by letter and match U... ids
    rule = PAPER_ACCOUNT_PREFIXES
    if isinstance(rule, tuple) and all(
        isinstance(prefix, str) and len(prefix) > 0 for prefix in rule
    ):
        return None

    return (
        "the paper-account rule is malformed: PAPER_ACCOUNT_PREFIXES has %s; "
        'it must be a tuple of non-empty strings such as ("DU",)' % _shape_of_rule(rule)
    )


def _shape_of_rule(rule) -> str:
    # Types and lengths only: a live id typed into the rule must not reach a log
    shape = "type %s" % type(rule).__name__
    length = _length(rule)
    if length is not None:
        shape += ", length %d" % length
    if isinstance(rule, (tuple, list)) and len(rule) > 0:
        shape += " (%s)" % ", ".join(_shape_of_prefix(prefix) for prefix in rule)
    return shape


def _shape_of_prefix(prefix) -> str:
    length = _length(prefix)
    if length is None:
        return type(prefix).__name__
    return "%s of length %d" % (type(prefix).__name__, length)


def _length(value) -> int | None:
    try:
        return len(value)
    except TypeError:
        return None


def _configured_broker_account(data: dataBlob) -> str | None:
    try:
        return data.config.get_element("broker_account")
    except missingData:
        return None


def _describe(error: Exception) -> str:
    return "%s: %s" % (type(error).__name__, error)


def _masked(account_id: str) -> str:
    # Keep the leading characters that tell the account type, hide the rest
    account_id = str(account_id)
    return account_id[:2] + "*" * max(len(account_id) - 2, 0)


def _masked_list(account_ids: Sequence[str]) -> str:
    return ", ".join(_masked(account_id) for account_id in account_ids)
