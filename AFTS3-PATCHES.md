# AFTS3 patches

This file lists every change of the owner's fork against upstream pysystemtrade
(https://github.com/pst-group/pysystemtrade), with its commit and reason. The changes
connect pysystemtrade production to AFTS3 (https://github.com/septem9907/afts3, spec
`docs/spec/spec-pysystemtrade-integration.md`, plan `docs/plan/plan-pysystemtrade-integration.md`).

- Upstream base (the pin): `e70f2c886ed9470f1f076f4021ae2bb7d66b7c31` on `develop`.
- Topic branch: `feature-afts3-bridge`.
- The changes are additive: a new top-level package `afts3_bridge/` and this file. No
  upstream file is modified.
- The owner reviews and commits every change; nothing is pushed upstream or offered
  as a pull request.
- Tests: upstream's plain `pytest` does not run the bridge tests, because the
  `testpaths` in `pyproject.toml` do not include `afts3_bridge`. Run them by path from
  the checkout root: `.venv/bin/python -m pytest afts3_bridge/tests -q`. They connect
  to neither IB nor MongoDB. Run them before moving the pin, since they characterise the
  pysystemtrade API the bridge uses.

## Committed

| Commit | Files | Reason |
|---|---|---|
| — | — | Nothing committed yet. |

## Pending

### AFTS3 plan Task 20: guarded entry point for the order processes

Status: uncommitted — awaiting the owner's review and commit.

Reason: the scheduled and runbook processes that create or send orders
(`update_strategy_orders`, `run_strategy_order_generator`, `run_stack_handler`) have no
paper-account guard of their own. Each builds its own `dataBlob` and connects with the
`ib_port` and `broker_account` it reads from private config. When pysystemtrade cannot
find that config, it falls back to `ib_port: 4001` (`sysdata/config/private_config.py`,
`sysdata/config/defaults.yaml`), IB's live default. The daily runbook ran the guard as
a separate command in the same shell, a check the process itself never saw.
`python -m afts3_bridge.run_guarded <process>` starts the process only after the guard
has passed in the same Python process:

1. `--help`, a usage error or a process not in `GUARDED_PROCESSES` exits 1 and starts
   nothing.
2. The guard (`require_paper_account`) runs on its own `dataBlob` (log name
   `AFTS3-Run-Guarded`). That blob is closed whatever the verdict, which releases the
   guard's IB client id before the process takes its own. A failed close prints a
   warning and does not change the verdict.
3. On a refusal, or when the `dataBlob` cannot be set up, it prints `FAIL: …` and exits
   1: the process is neither imported nor run. Any other error from the guard
   propagates after the close (a traceback, exit status 1).
4. On a pass it resolves the process function with `syscore.objects.resolve_function`.
   A path that resolves to no function (`resolve_function` returns `None` for a missing
   attribute) prints `FAIL: <path> does not resolve to a function (…): nothing started`
   and exits 1. Otherwise it prints `PASS: the Gateway session is on paper accounts
   only; starting <process>` and calls the process function in this Python process.
   The process therefore has the guard's environment (`PYSYS_PRIVATE_CONFIG_DIR`,
   working directory) and reads its private config (`ib_port`, `broker_account`) from
   where the guard read it.
   An interactive process (`update_strategy_orders`) keeps its menu on the terminal.
   Exit status 0 when the process returns; its exceptions propagate.

Residual: the guard runs once, at the start. A Gateway session that changes while the
process runs is not seen: the stack handler runs all day, through Gateway restarts and
re-logins. Nor is an edit of the private config after the start (each new `dataBlob`
reads it again). After a Gateway restart or re-login, run
`python -m afts3_bridge.check_paper_account` again, and stop the stack handler if it
fails. pysystemtrade's interactive tools are not guarded either: in
`interactive_order_stack`, menus 12 ("Create (and try to execute...) IB broker orders")
and 16 ("Cash FX trade") send orders to IB and 15 ("Manual trade") creates orders for
execution, so the AFTS3 daily-cycle runbook uses only its menus 0 (View) and 4 (Delete
and clean).

Also in this change (a deferred review finding): a refusal never prints the value of
`PAPER_ACCOUNT_PREFIXES`. A malformed rule is described by its type and length (for a
tuple or list, also each element's type and length), and the prefixes in a `not a
paper account by the rule` refusal are masked like account ids (the first two
characters kept). So a live account id typed into the rule by mistake does not reach
the log or an email.

| File | Change |
|---|---|
| `afts3_bridge/run_guarded.py` | New: `GUARDED_PROCESSES` (process name to pysystemtrade function path), `guard_data_blob`, `main(argv, data_factory, resolve) -> int`, `python -m afts3_bridge.run_guarded <process>`. Reuses `check_paper_account._close`. A path that resolves to no function exits 1 before the PASS line. |
| `afts3_bridge/tests/test_run_guarded.py` | New: a refusal runs nothing; a pass runs each process after the guard and the close; the close comes first and a failed close keeps the verdict; process and unexpected guard errors propagate; the real guard on a fake Gateway session; unknown processes, `--help` and usage errors exit 1; a setup failure exits 1; a path that resolves to `None` or to an object that is not a function exits 1 with no PASS line; `main`'s defaults are `guard_data_blob` and `resolve_function`; each path resolves at the pin in a fresh interpreter with every socket connection blocked (none is attempted, no client thread starts). |
| `afts3_bridge/paper_guard.py` | `_rule_problem` describes the rule by `_shape_of_rule` (types and lengths only); `paper_account_problem` masks the prefixes. |
| `afts3_bridge/tests/test_paper_guard.py` | `test_a_string_rule_is_refused` checks the type and length instead of the value; new `test_rule_problem_does_not_print_the_value` (malformed rules and a well-formed rule holding a live-like id: the id is in neither the reason, the critical log nor the script's output). |
| `AFTS3-PATCHES.md` | This section. |

### AFTS3 plan Task 18: wall-clock freshness check in the hook

Status: uncommitted — awaiting the owner's review and commit.

Reason: the hook's date and price checks compare the targets file with the store that
AFTS3 read. They catch a store that changed between AFTS3's read and the hook's, but
not a store that is stale for every instrument: prices not updated, or a NaN-only last
day for every instrument. In that case AFTS3 and the hook agree on the previous
business day, and the targets for yesterday's prices were accepted silently. The hook
now also checks the store against the wall clock, after the `config_sha256` check and
before the file is kept or anything is written:

- the expected session S is the date in `price_date_timezone` if it is Monday to Friday
  and `price_date_cutoff` has passed, otherwise the last Monday to Friday before it;
- the expected stamp date is the date of S's cutoff in the stamp zone, the machine's
  local zone as `sysbrokers/IB/client/ib_price_client.py` reads it (`tz.tzlocal()`).
  pysystemtrade stamps IB's hourly bars in that zone, the zone stripped, and daily bars
  at 23:00 of the session date;
- the hook refuses, logged as critical, when any instrument's last finite **raw**
  adjusted-price stamp (before any business-day binning) is dated more than
  `max_price_age_business_days` business days before the expected stamp date (Monday to
  Friday, `numpy.busday_count`). A later stamp passes. An accepted age above 0 is logged
  as a warning naming the instruments, their ages and the override; and while
  `max_price_age_business_days` is above 0, every run logs a warning naming its value,
  so an override left in place shows on fresh days too.

Why the raw stamp and not `price_date`: on a machine 8 h or more ahead of New York (this
Mac, `Asia/Singapore`: 12–13 h) a session's afternoon bars carry the next local date, so
the business-day bin `price_date` is the day after the New York session from Monday to
Thursday, and a check of it would pass a store one session stale. The binning is
pysystemtrade's own and is not changed.

Limits, at the 17:00 New York cutoff (the critical states them too):
- dates only: a run during the session, or after a session cut short, can pass; update
  prices and run after the close;
- a machine 7 h to under 8 h ahead of New York refuses a fresh store (loud): its last
  hourly bar, 16:00 New York, still carries the session date there, the cutoff the next;
- a store of daily bars only is refused on a machine 7 h or more ahead of New York (its
  last stamp is 23:00 of the session date), a refusal and never a pass.

New control-config keys of the `run_systems` entry, checked before AFTS3 runs:

| Key | Default | Meaning |
|---|---|---|
| `price_date_timezone` | `America/New_York` | IANA time zone of the cutoff. |
| `price_date_cutoff` | `"17:00"` | `HH:MM`, 24-hour, as a quoted string: unquoted, YAML reads `17:00` as the number 1020, which is refused. 17:00 New York ends the CME Globex day of MES, ZN and NG. |
| `max_price_age_business_days` | `0` | A whole number, 0 or more. A bool, a float such as `1.0` or `1.5`, a quoted `"1"` and a negative number are refused. Set it to `1` for one run after a missed cycle, then back to `0`. |

No holiday calendar: on an exchange holiday there is no new price, so the hook refuses
until the next session's price is in the store, when there is nothing new to trade.
The daily runbook's `check_fresh.py` stays as the earlier check, run before capital and
systems.

| File | Change |
|---|---|
| `afts3_bridge/targets.py` | `expected_session_date(now, timezone, cutoff) -> datetime.date`; `expected_stamp_date(session, timezone, cutoff, stamp_zone) -> datetime.date`; `check_price_stamps_fresh(last_stamps, expected, max_age_business_days) -> dict` (the ages); the value checks `price_date_zone`, `price_date_cutoff_time`, `max_price_age`; `business_days`. |
| `afts3_bridge/run_system_afts3.py` | `runSystemAFTS3.__init__` takes the three keys; `_check_freshness_config` checks them next to the timeout, and warns on every run while `max_price_age_business_days` is above 0; `_get_latest_prices` reads each instrument's latest daily price and last raw stamp; `_check_prices_fresh` runs after `check_targets_config_sha256`, its critical naming each last stamp, the expected stamp date, the session, the time zone, the cutoff, the stamp zone and the check's limits, and its warning naming any age accepted by the override. Module functions `utc_now` (the clock), `stamp_zone` (`tz.tzlocal()`), `stamp_zone_name`, `last_price_stamp`. |
| `afts3_bridge/examples/private_control_config.yaml.example` | Shows the three keys with their defaults, the cutoff quoted. |
| `afts3_bridge/tests/test_freshness.py` | New: the expected session (cutoff, weekend, Monday, daylight saving, refusals), the expected stamp date (Singapore, New York and nearby zones, daylight saving) and the ages in business days. |
| `afts3_bridge/tests/test_run_system_afts3.py` | Every hook test sets the clock (`NOW_UTC`, Friday after the cutoff) and the stamp zone (New York) in the `world` fixture; new tests for a store stale for every instrument, sessions on each weekday stamped in Singapore and New York time (fresh passes, one session stale refused), a daily-only store, London, Athens and Moscow (5, 7 and 8 h ahead of New York: the limits, and that the critical states them), weekend runs, the one-day override and its warnings (on every run while it is above 0, none at 0), one bad value per key, and the zone and cutoff; the example test runs the hook with the example's keys. |

### AFTS3 plan Task 14: paper-account guard (FR-I12)

Status: uncommitted — awaiting the owner's review and commit.

Reason: pysystemtrade passes `broker_account` to `ib.connect` but never checks what kind
of account the Gateway session belongs to. The guard refuses unless the configured
`broker_account` is among the session's managed accounts and every managed account is a
paper account; the `run_systems` hook (Task 13) calls it first, and the daily-cycle
runbook runs it before any order process.

| File | Purpose |
|---|---|
| `afts3_bridge/__init__.py` | Package marker (setuptools `find` only discovers packages with one). |
| `afts3_bridge/paper_guard.py` | `is_paper_account`, `paper_account_problem`, `require_paper_account`, `managed_accounts`, `refuse_unreadable_accounts`, `PaperAccountError`. The rule `PAPER_ACCOUNT_PREFIXES` is empty (every id refused) until Step 1 confirms it; a rule that is not a tuple of non-empty strings is refused as malformed. |
| `afts3_bridge/check_paper_account.py` | `python -m afts3_bridge.check_paper_account [--show]`: exit 0 when the guard passes, 1 otherwise, including on `--help` and usage errors; `--show` prints the managed account ids. |
| `afts3_bridge/tests/__init__.py` | Test package marker. |
| `afts3_bridge/tests/test_paper_guard.py` | Guard and script tests with a fake Gateway session (no IB, no MongoDB). |
| `AFTS3-PATCHES.md` | This file. |

Open: plan Task 14 Step 1 (owner, once). This is a one-constant change: Step 1 edits
only `PAPER_ACCOUNT_PREFIXES` in `afts3_bridge/paper_guard.py`, and no other line of
code. The tests read the shipped rule.

1. With the Gateway logged in to the **paper** account, run
   `.venv/bin/python -m afts3_bridge.check_paper_account --show`.
2. Check the form of the ids it prints. The expected form is `DU…` for an individual
   paper account, to be confirmed. An id of another form, such as `U…` (a live
   individual account), means the Gateway is not on the paper account: log out and stop,
   and never take the rule from it.
3. Set `PAPER_ACCOUNT_PREFIXES` to the confirmed form, as a tuple with a trailing comma:
   `("DU",)`.
4. Run `.venv/bin/python -m pytest afts3_bridge/tests -q`. Upstream's plain `pytest` does
   not collect the bridge tests.
5. Commit the edit on `feature-afts3-bridge` with the paths named, as for the bridge
   commit below ("Committing the bridge"), then check `git show --stat HEAD` and
   `uv run afts3 pst check` in the AFTS3 checkout.
6. Record the observed form, never the id, in the plan and ADR-001.

### AFTS3 plan Task 13: the `run_systems` hook `runSystemAFTS3` (FR-I10)

Status: uncommitted — awaiting the owner's review and commit.

Reason: an AFTS3 strategy's target positions are computed by AFTS3, not by a
pysystemtrade `System`. The hook takes `runSystemClassic`'s place in private control
config. Its `run_backtest` works in this order:

1. runs the paper-account guard;
2. reads the strategy capital, USD base currency only;
3. reads the AFTS3 config's instruments, and refuses if pysystemtrade holds an optimal
   position for this strategy for an instrument outside them. The order generator trades
   every instrument with an entry, however old, so a band left behind would stay live.
   To retire an instrument, close its position while it is still in the config, then
   take it out of the config and move its optimal-position file out of the store in
   one sitting (no delete exists at the pin; the AFTS3 daily-cycle runbook gives the
   procedure);
4. runs `uv run --project <afts3_root> afts3 pst positions …` with `cwd=afts3_root`,
   the absolute Parquet store path the dataBlob uses, the capital, a temporary output
   file and a timeout (finite, positive);
5. checks the targets file (schema `afts3.targets/1`) against pysystemtrade's own data:
   - the strategy's instruments exactly;
   - finite numbers, with `lower ≤ upper`;
   - each `price_date` equal to pysystemtrade's latest daily adjusted-price date, and
     each `price` equal to that day's adjusted price (relative tolerance 1e-9);
   - the capital passed;
   - `config_sha256` equal to the SHA-256 of the config file the hook read;
6. keeps the file in the strategy's backtest directory (audit trail), created
   exclusively, so an existing file is never replaced;
7. only then writes one `bufferedOptimalPositions` per instrument through
   `dataOptimalPositions`, as `updated_buffered_positions` does.

Any failure is logged as critical and raised, and nothing is written. If a failure
follows step 6, for example a write failing partway, the critical log names:
- the instruments already written;
- the kept file, renamed `…_afts3_targets.partial.json`, so the report never shows it as
  the band.

No backtest pickle is stored.

The hook closes its dataBlob at the end of every run. pysystemtrade creates that blob
for the hook alone (`syscontrol/strategy_tools.py:62`), and closing it releases the IB
connection and client id that the guard opened. Keep `max_executions: 1`: a second
execution in the same process would reuse the closed connection, and the guard would
refuse it ("the Gateway session reports no accounts").

| File | Purpose |
|---|---|
| `afts3_bridge/run_system_afts3.py` | `runSystemAFTS3(data, strategy_name, afts3_config_filename, afts3_root, timeout_seconds=120.0, price_date_timezone="America/New_York", price_date_cutoff="17:00", max_price_age_business_days=0)` with `run_backtest()` (the last three keys: Task 18); `latest_daily_price` and `latest_price_date` (pysystemtrade's business-day bins: a weekend stamp counts for the Friday). Carries the derived-code notice: it adapts lines of `run_system_classic.py`. |
| `afts3_bridge/targets.py` | `AFTS3TargetsError`, `targets_command`, `run_targets_command`, `read_targets_file`, `read_strategy_config` (the AFTS3 config's `instruments` keys, read as YAML, and the file's SHA-256; AFTS3 is never imported), `validate_targets_for_strategy`, `check_targets_prices`, `check_targets_capital`, `check_targets_config_sha256`, `audit_file_name`, `partial_audit_file_name`. |
| `afts3_bridge/report.py` | `report_afts3(data, backtest) -> list` (pysystemtrade's reporting-function signature), `afts3_report_items(data, strategy_name) -> list`, `python -m afts3_bridge.report <strategy_name>`: the newest targets file and the band per instrument; an unreadable file gives an error line. Carries the derived-code notice. |
| `afts3_bridge/examples/private_config.yaml.example` | Template private-config entries: `parquet_store`, `base_currency`, strategy weight, the `strategy_list` entry, and a commented `reports:` block without `strategy_report`. Placeholders only. |
| `afts3_bridge/examples/private_control_config.yaml.example` | Template control-config entries: `run_systems` → `runSystemAFTS3`, `run_strategy_order_generator` → `orderGeneratorForBufferedPositions`. Placeholders only. |
| `afts3_bridge/tests/test_run_system_afts3.py` | Characterisation tests of the hook, the targets file checks, the report and the examples. pysystemtrade's own position, instrument, price, backtest-directory and report objects are used; the data layers, the guard and the AFTS3 subprocess are fakes (no IB, no MongoDB, no AFTS3). |

The refusal for optimal positions outside the AFTS3 config now points to the runbook procedure (`docs/runbooks/pst-daily-cycle.md`, "Retiring an instrument") instead of a delete, which does not exist at the pin. It says to put the instrument back in the config first and close its position through the usual cycle (steps 7, 9 and 10), then, in one sitting, take it out of the config and move its file, with no step 7 or step 9 between those two. Status: uncommitted — awaiting the owner's review and commit.

Known limitation (the strategy report): pysystemtrade's strategy report cannot report
an AFTS3 strategy at the pin. `get_output_for_single_strategy`
(`sysproduction/reporting/strategies_report.py:57-67`) loads the most recent stored
backtest before it calls the reporting function. With none stored,
`dataBacktest.get_most_recent_backtest` (`sysproduction/data/backtest.py:72-77`) raises
`IndexError`. `get_strategies_report_output` catches only `FileNotFoundError`
(`strategies_report.py:51`), so the ALL-strategies report, and with it `run_reports`,
stops. The strategy stays in `strategy_list`, which the backups, P&L and status reports
use. The example private config leaves `strategy_report` out of a `reports:` block, and
the AFTS3 report is printed with `python -m afts3_bridge.report <strategy_name>`.

Open: plan Task 13 Step 5 (owner):
- re-install the editable sibling (`uv pip install -e ".[parquet,dev]"`);
- check the import from outside the checkout;
- review and commit on `feature-afts3-bridge`, with the paths named (below);
- record the commit in the table above (a later commit of the same form).

Committing the bridge. Name the paths after `--`:

```bash
git add afts3_bridge AFTS3-PATCHES.md && git commit -m "…" -- afts3_bridge AFTS3-PATCHES.md
git show --stat HEAD     # only afts3_bridge/… and AFTS3-PATCHES.md
```

then, in the AFTS3 checkout, `uv run afts3 pst check` must print `pinned: yes`. Why:
a plain `git commit` records everything already staged, not only what `git add` just
added, and `git commit -a` records every modified tracked file. This checkout carries
changes that are not the bridge (when this was written, a staged deletion of
`CLAUDE.md` and a modified `.gitignore`). AFTS3's pin check refuses a HEAD whose commits
since the pin change any file outside `afts3_bridge/` and `AFTS3-PATCHES.md`, naming
the file, so `afts3 pst check`, `afts3 pst positions` and with it this hook would all
stop. `git commit -- <paths>` records only those paths and leaves every other staged
or modified file as it was. If `git show --stat HEAD` lists another file, run no cycle
until a new commit restores that file as it is at the pin.

The hook needs `uv` on the `PATH` of the process that runs `update_system_backtests`.
