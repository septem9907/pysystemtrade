# AFTS3 patches

This file lists every change of the owner's fork against upstream pysystemtrade
(https://github.com/pst-group/pysystemtrade), with its commit and reason. The changes
connect pysystemtrade production to AFTS3 (https://github.com/septem9907/afts3, spec
`docs/spec/spec-pysystemtrade-integration.md`, plan `docs/plan/plan-pysystemtrade-integration.md`).

- Upstream base (the pin): `e70f2c886ed9470f1f076f4021ae2bb7d66b7c31` on `develop`.
- Topic branch: `feature-afts3-bridge`.
- The changes are additive: a new top-level package `afts3_bridge/` and this file. No
  upstream file is modified.
- Every change is committed by the owner or at the owner's request, with the pathspec
  form; agents never push or merge here, and nothing is pushed upstream or offered as a
  pull request.
- Tests: upstream's plain `pytest` does not run the bridge tests, because the
  `testpaths` in `pyproject.toml` do not include `afts3_bridge`. Run them by path from
  the checkout root: `.venv/bin/python -m pytest afts3_bridge/tests -q`. They connect
  to neither IB nor MongoDB. Run them before moving the pin, since they characterise the
  pysystemtrade API the bridge uses.

## Committed

| Commit | Files | Reason |
|---|---|---|
| `f2b3bc78` (2026-12-07, on `feature-afts3-bridge`: "Add afts3_bridge: AFTS3 run_systems hook, paper-account guard, guarded order processes") | `AFTS3-PATCHES.md`, `afts3_bridge/__init__.py`, `afts3_bridge/check_paper_account.py`, `afts3_bridge/examples/private_config.yaml.example`, `afts3_bridge/examples/private_control_config.yaml.example`, `afts3_bridge/paper_guard.py`, `afts3_bridge/report.py`, `afts3_bridge/run_guarded.py`, `afts3_bridge/run_system_afts3.py`, `afts3_bridge/targets.py`, `afts3_bridge/tests/__init__.py`, `afts3_bridge/tests/test_freshness.py`, `afts3_bridge/tests/test_paper_guard.py`, `afts3_bridge/tests/test_run_guarded.py`, `afts3_bridge/tests/test_run_system_afts3.py` | AFTS3 plan Tasks 13, 14, 18, 19 and 20, the sections under "Committed in f2b3bc78" below: the `run_systems` hook, the paper-account guard, the hook's freshness check, its refusal wording for optimal positions outside the AFTS3 config, and the guarded entry point for the order processes. |
| `d01e00ca` (2026-12-09, on `feature-afts3-bridge`: "afts3_bridge: band-age refusal, one stamp zone, periodic stack-handler guard"; committed at the owner's request with the pathspec form) | `AFTS3-PATCHES.md`, `afts3_bridge/band_age.py`, `afts3_bridge/examples/private_config.yaml.example`, `afts3_bridge/examples/private_control_config.yaml.example`, `afts3_bridge/guarded_stack_handler.py`, `afts3_bridge/run_guarded.py`, `afts3_bridge/run_system_afts3.py`, `afts3_bridge/targets.py`, `afts3_bridge/tests/test_band_age.py`, `afts3_bridge/tests/test_guarded_stack_handler.py`, `afts3_bridge/tests/test_run_guarded.py`, `afts3_bridge/tests/test_run_system_afts3.py`, `afts3_bridge/tests/test_stamp_zone.py`, `afts3_bridge/tests/test_stamp_zone_characterisation.py` | AFTS3 plan Tasks 24 to 27 and the documentation fixes of the AFTS3 final fix wave, the sections under "Committed in d01e00ca" below: the stamp-zone characterisation test, the band-age refusal before order generation, one stamp zone (`price_stamp_timezone`) for the price update and the hook, and the periodic paper-account guard inside the stack handler. |
| `d267ebb7` (2026-12-20, on `feature-afts3-bridge`: "afts3_bridge: position check before order generation"; committed at the owner's request with the pathspec form) | `AFTS3-PATCHES.md`, `afts3_bridge/position_integrity.py`, `afts3_bridge/run_guarded.py`, `afts3_bridge/tests/test_guarded_stack_handler.py`, `afts3_bridge/tests/test_position_integrity.py`, `afts3_bridge/tests/test_run_guarded.py` | AFTS3 plan Task 30, the section under "Committed in d267ebb7" below: the position check before order generation. |

## Committed in d267ebb7

AFTS3 plan Task 30, committed on 2026-12-20 with the pathspec form under "Committing the bridge"
below.

### AFTS3 plan Task 30: position check before order generation

Status: committed in `d267ebb7` (2026-12-20).

Reason: the order generator trades the difference between a band and the recorded strategy
position, and pysystemtrade can take a wrong position for a right one without an error. The
Parquet position classes turn any read error into `missingData`
(`sysdata/parquet/parquet_historic_strategy_positions.py:72-73`,
`parquet_historic_contract_positions.py:62-63`), and the current position of missing data is 0
(`sysdata/production/historic_strategy_positions.py:38-39`, `historic_contract_positions.py:31-32`):
a file of 7 contracts cut in half reads as 0, and the order generator would trade up to the band
from 0, on top of the 7. A fill stamped before the last recorded one, as in the hour a clock change
repeats, is lost: the contract's record raises (`historic_contract_positions.py:189-194`), and the
strategy's update logs the error and drops the fill (`historic_strategy_positions.py:61-65`). When
only one record has the fill, the two disagree. pysystemtrade can compare them, but its check for it
in the stack handler (`check_internal_position_break`,
`sysexecution/stack_handler/checks.py:18-27`) is never called, and the reconcile report, which prints
the comparison, stops nothing. When neither has it, they agree (Residuals). `python -m
afts3_bridge.run_guarded` now runs a position check for `update_strategy_orders` and
`run_strategy_order_generator`, after the band-age check passes and before the process is resolved;
`run_stack_handler` and `update_historical_prices` are not checked.

1. The check runs on a `dataBlob` of its own (log name `AFTS3-Position-Check`), closed whatever the
   verdict. It reads the Parquet store; `diagPositions`, through which the two records are compared,
   also adds `mongoRollStateData` (MongoDB), which the check does not read.
2. First every file of the `strategy_positions` and `contract_positions` collections, its
   instrument traded or not, through `ParquetAccess`, past the position classes that turn an error
   into 0. Refused, each named by its key and collection:
   - a name pysystemtrade does not read back as that file: `ParquetAccess` lists a file under its
     name up to the first dot (`syscore/fileutils.py:294-299`), and the position classes make the
     name again from the strategy and instrument, or the contract (`US10#202703` is read from
     `US10#20270300`), so the position in the file counts as none;
   - a file that does not open;
   - columns other than the one, `position`, that pysystemtrade writes: it reads the first column
     whatever that holds;
   - no rows: pysystemtrade deletes a file with its last row, so it writes none;
   - a last row that is not dated after all the others: pysystemtrade takes the last row, not the
     latest date;
   - a last row dated after the time now (`run_system_afts3.utc_now()` in `stamp_zone()`, read after
     each file) or in a time zone: pysystemtrade records a fill only with a naive local stamp later
     than the last one, so the next fill would be lost;
   - a last value that is not a whole number: NaN, an infinity, a bool, text, a fraction.

   The history above the last row is not judged (an old NaN, two rows out of order): the order
   generator reads the last row only. A last row of 0, which pysystemtrade keeps for a closed
   instrument and a rolled contract, passes. The folders are listed directly: pysystemtrade's list
   of a folder that cannot be read is empty, without an error.
3. Then, only when every file is good,
   `diagPositions(data).get_list_of_breaks_between_contract_and_strategy_positions()`: for each
   instrument, the sum over the strategies against the sum over the contracts. Every instrument
   that disagrees is named with both sums.
4. A refusal prints `FAIL: Position check refused: …` (one line; the reason ends with what to do: run
   no further step, set a running stack handler to Pause and not to STOP, keep every position file,
   compare with the Gateway's positions, ask; AFTS3 runbook step 9), is logged as critical once, exits 1 and starts nothing. An error while checking refuses too, also
   one the check itself does not catch; a `dataBlob` that cannot be set up prints `FAIL: could not
   set up pysystemtrade's data for the position check (…)`, with one critical. A failed close prints
   a warning and keeps the verdict.
5. On a pass the PASS line for the two processes reads `PASS: the local time zone matches
   price_stamp_timezone <zone>, the Gateway session is on paper accounts only, no AFTS3 band is
   older than its session's cutoff, every position file can be read and strategy and contract
   positions agree; starting <process>`. No position file at all passes, as on the first cycle, and
   the line then ends `… no AFTS3 band is older than its session's cutoff and there is no position
   file yet (first cycle); starting <process>`, so that lost position folders do not read like a good
   check.

Residuals:

- The check compares pysystemtrade's two records with each other, not with the Gateway, so an error
  both share passes: the files of an instrument gone from both collections, the same wrong fill in
  both, and the ordinary lost fill. Measured with pysystemtrade's `stackHandlerForFills`: a fill is
  stored on the contract order, then written to the contract's record, then to the strategy's
  (`sysexecution/stack_handler/fills.py:157-182`). In the hour a clock change repeats, a fill of a
  contract whose own last stamp is later raises in the contract's record and ends the stack handler
  before the strategy's is tried. From a position of 1 and a fill of 3 both records stay at 1 while 4
  are held. The check refuses while the clock is behind that stamp and passes after it. If the
  handler is started again after the hour the strategy becomes 4 and the check refuses; if it is
  started again inside the hour, both lose the fill for good. It shows only against the Gateway: the
  handler's `Break for …`, which locks the instrument, or pysystemtrade's reconcile report. A fill of
  another contract in that hour is recorded for the contract only, and refused.
- Two errors that cancel in one sum pass.
- The check runs when the process starts, like the band-age check, so a file damaged between the
  launch of `run_strategy_order_generator` and its trade is not seen (a check at trade time is a
  Stage D item).
- A roll traded leg by leg disagrees after its first leg. If the second is not filled before the
  handler's end-of-day clean-up, pysystemtrade does not create it again
  (`sysexecution/stack_handler/roll_orders.py:34-40, 94-98`): the refusal stays until the position is
  corrected by hand.
- A stack handler that is still running can cause a refusal that is gone a moment later (the
  contract's record is written just before the strategy's, and files are written in place).
- STOP on a running handler, and its stop time, run `safe_stack_removal`, which processes the waiting
  fills into the records (`sysexecution/stack_handler/stack_handler.py:23-47`). Measured, position 1
  and a fill of 3 waiting: with the last row after the time now both records stay at 1 and the check
  passes after the hour (Pause, then Go after that time, records 4 in both); with the strategy file
  damaged, the file is replaced by a readable one that holds only 3. So the reason and the runbook say
  Pause, never STOP. Nothing in the bridge enforces it.
- The stack handler's rolls read the contract positions without the check.

| File | Change |
|---|---|
| `afts3_bridge/position_integrity.py` | New: `position_files(data) -> list[str]`, `unreadable_position_files(data) -> list[str]`, `position_integrity_problem(data) -> str \| None`; constants `POSITION_COLLECTIONS`, `POSITION_COLUMN`, `REFUSAL`. Written against pysystemtrade's API, no lines copied (no notice). |
| `afts3_bridge/run_guarded.py` | `position_data_blob`, `POSITION_LOG_NAME`, `main(…, position_data_factory=position_data_blob)` and the step `_position_step` after `_band_age_step`, for `BAND_AGE_PROCESSES`; the PASS line (with or without position files), the `--help` text and the docstring name the check. |
| `afts3_bridge/tests/test_position_integrity.py` | New: a store written by pysystemtrade's position classes in a temporary folder, read through pysystemtrade's own `dataBlob`, which refuses a MongoDB or IB class; sockets blocked; one fixed clock for the check and for pysystemtrade's stamps. No file, agreeing positions, closed positions, odd history, a last row dated now, a fill recorded during the check and other files in the folder pass; a truncated strategy or contract file (pysystemtrade reads it as 0, asserted), both files of an instrument damaged, a damaged file of an untraded instrument, an empty file, a read error of several lines given as one, no rows, each bad last value, each column layout, each last row that is not the latest, a last row after the time now (an open and a closed position, New York and Singapore stamp zones) or in a time zone, each name pysystemtrade does not read back, a folder that cannot be listed; strategy and contract positions that disagree, a missing file; in New York's repeated hour, through pysystemtrade's own fill code, a fill dropped for the strategy only (refused) and a fill missing from both records (passes: the limit); the comparison only after the files; errors while listing and comparing. |
| `afts3_bridge/tests/test_run_guarded.py` | The fakes gain the position step; new tests: a refusal runs nothing and logs one critical, an unexpected error refuses, a setup failure, a failed close, the PASS line without a position file, the two processes only, the order band age → positions → process, the real check through `main` with pysystemtrade's classes. Every test now fails if it builds a `dataBlob` through a default factory or opens a socket, and one test shows that it does. |
| `afts3_bridge/tests/test_guarded_stack_handler.py` | The whole-entry-point test passes a position factory that fails if it is called, like its band-age factory. |
| `AFTS3-PATCHES.md` | This section. |

Editing the committed `afts3_bridge/run_guarded.py`, `afts3_bridge/tests/test_run_guarded.py` and
`afts3_bridge/tests/test_guarded_stack_handler.py` makes AFTS3's pin check refuse this checkout (a
modified tracked `.py` file) until these changes are committed.

## Committed in d01e00ca

AFTS3 plan Tasks 24 to 27 and the documentation fixes of the AFTS3 final fix wave, committed
on 2026-12-09 with the pathspec form under "Committing the bridge" below.

### AFTS3 final fix wave after the whole-change review of Tasks 23a–28 (documentation only)

Status: committed in `d01e00ca` (2026-12-09).

Reason: the whole-change review of the Stage C hardening found no code problem and a few
documentation gaps. No code line changes.

| File | Change |
|---|---|
| `afts3_bridge/run_guarded.py` | Docstring only: the unguarded paths also include `interactive_order_stack` menu 42 (the end-of-day process, which cancels the unfilled broker orders through the tool's own connection; the AFTS3 runbook allows only menu 0 and, under menu 4, 40 and 41), `interactive_manual_check_historical_prices` (downloads from IB and writes stamps with neither the zone check nor the guard) and pysystemtrade's scheduled `run_daily_prices_updates`. |
| `AFTS3-PATCHES.md` | The bridge commit `f2b3bc78` recorded in the table above and in the status of the Task 13, 14, 18, 19 and 20 sections; this section; menu 42 among the unguarded menus (Tasks 20 and 27); the manual price check among the unguarded stamp writers and the stored stamps' `datetime.fromtimestamp` with its residual (Tasks 18 and 26); Task 25's PASS line as it reads now; Task 20's "the guard runs once" residual marked as superseded for the stack handler by Task 27; the Task 26 test rows. |

### AFTS3 plan Task 27: periodic paper-account guard inside the stack handler

Status: committed in `d01e00ca` (2026-12-09).

Reason: `run_guarded` ran the paper-account guard once, before the process, on a dataBlob of
its own. The stack handler runs all day, through Gateway restarts and re-logins, and is the
process that sends orders and cancellations to IB: a session that changed while it ran was
not seen. Now the guard runs inside the stack handler, on the handler's own connection (first,
every `<frequency>` minutes while not paused, and right before the clean-up on completion), and a
refusal stops everything the handler would send through that session.

Measured at the pin (`syscontrol/run_process.py`, `syscontrol/timer_functions.py`, with fakes):
`processToRun` checks STOP (`:128`) and PAUSE (`:132-134`, skip the method) before each method;
a method that raises ends the process (`:104-112` re-raise) with no further method and none of
the methods that run on completion, but leaves process control marked running for a dead
process. PAUSE and STOP do not stop the methods that run on completion: when the process ends
(stop time or STOP) `_finish` (`:144-148`) runs them (`timer_functions.py:321-323`, no PAUSE
check), and run_stack_handler's `safe_stack_removal` is one (`control_config.yaml:83-84`) and
cancels every unfilled broker order (`sysexecution/stack_handler/stack_handler.py:23-31`). PAUSE
also skips the guard, an ordinary timer, and does not block a start
(`sysobjects/production/process_control.py:253-267`; STOP does). So no process-control status
alone keeps cancellations off a refused or unchecked session: the stop is held in the bridge, the
guard runs before the clean-up too, and the handler starts only under GO.

1. New `afts3_bridge/guarded_stack_handler.py` (derived from `sysproduction/run_stack_handler.py`,
   NFR-I08 notice). `run_stack_handler()` is upstream's process: the process dataBlob,
   `processToRun("run_stack_handler", …)`, `run_process()`. Its timer list is upstream's
   `get_list_of_timer_functions_for_stack_handler()` (one `stackHandler` on its own
   `dataBlob(log_name="stack_handler")`), in upstream's order, after one more method,
   `afts3_paper_guard`, first; every method is wrapped in `paperGuardedStackHandler`, whose
   `data` is the stack handler's own dataBlob.
2. `afts3_paper_guard` runs `require_paper_account` on that dataBlob (never closing it): on the
   first pass, then every `<frequency>` minutes while the process is not paused, and, through
   the wrapper, immediately before each method that runs on completion only, as the control
   config marks them (`run_on_completion_only`; `safe_stack_removal` at the pin), since
   pysystemtrade runs those when the process ends whatever its status. A `PaperAccountError`,
   or any other exception (a guard that cannot run refuses), stops sending: first a latch for
   the rest of the process, under which every wrapped method, the methods on completion
   included, returns without running and logs a warning once; then process-control STOP for
   `run_stack_handler`, set before the next method runs, so the process ends at once and a
   later start is refused until the owner sets Go (a failed write is named, and the latch still
   holds); then a critical: `run_stack_handler stopped sending: <reason>. No stack-handler method
   runs again in this process, so no broker order and no cancellation goes through this session
   (orders already working at IB stay working); process control set to STOP. Resume by hand
   only: AFTS3 runbook pst-daily-cycle, step 11`. When `run_process` returns after a refusal,
   `run_stack_handler` raises `GuardedStackHandlerError` (`run_stack_handler ended after the
   paper-account guard refused: …`), so `run_guarded` exits non-zero. A later pass does not
   resume; once refused the guard does not run again.
3. It refuses to start (`GuardedStackHandlerError`, logged as critical, nothing started, no
   stack handler or IB connection built) when `run_stack_handler`'s process-control status is
   not GO (or cannot be read): under PAUSE no guard would run before the clean-up's own, and
   STOP is what a refusal leaves. It also refuses when the control config would not repeat the
   guard: `max_executions` other than -1, `run_on_completion_only`, or a frequency that is not a
   number of minutes from 0 to 60 (pysystemtrade runs a method missing from the control config
   once, every 60 minutes, so the entry is required; it is checked before `processToRun`, which
   crashes on a string, NaN or None frequency, and again on the timer that runs); and when
   upstream's list is empty, lists the methods of more than one object, or names a method the
   wrapper has.
4. `run_guarded`: `GUARDED_PROCESSES["run_stack_handler"]` is
   `afts3_bridge.guarded_stack_handler.run_stack_handler`; the start checks are unchanged
   (stamp zone, then the guard once on its own dataBlob, closed before the handler starts).
5. `private_control_config.yaml.example`: `run_stack_handler: afts3_paper_guard: {frequency: 5,
   max_executions: -1}`, which merges with pysystemtrade's own run_stack_handler methods; the
   comment gives the 0 to 60 range.

Residuals: the guard runs between methods, never inside one: a method running when the session
changes finishes first (`create_broker_orders_from_contract_orders` with the default blocking
algo manages an order for up to ten minutes and may modify or cancel it), so a change is seen
up to `<frequency>` minutes plus the longest method later; while the owner has the process
paused, no method runs and the guard waits for the clean-up's own run. The guard reads the
accounts `ib_async` holds for the connection (`IB.managedAccounts`, sent by the Gateway at
connect, cleared when ib_async processes the connection's close): a Gateway restart or re-login
is expected to be refused ("reports no accounts"), but no run has shown yet whether the guard
sees the closed connection before another method fails on it (AFTS3 runbook checklist item 16),
and an account change that kept the connection open would not be seen. Orders already working
at IB when the guard refuses stay working. If the STOP write fails, the refused process runs on,
sending nothing, until its stop time or the owner's STOP. A message from a guard that could not
run carries the exception's text. `interactive_order_stack` stays unguarded: menus 12 and 16
send orders to IB, 15 creates orders for execution, and 42 (the end-of-day process under menu 4)
cancels the unfilled broker orders through the tool's own connection, so the AFTS3 runbook allows
only menu 0 and, under menu 4, 40 and 41 (which delete orders from the stack only), and cancels
orders in the Gateway.

| File | Change |
|---|---|
| `afts3_bridge/guarded_stack_handler.py` | New: `run_stack_handler`, `get_list_of_timer_functions_for_stack_handler`, `paperGuardedStackHandler` (`data`, `refusal`, `guard_before_methods`, `afts3_paper_guard`, the wrapped methods), `GuardedStackHandlerError`; constants `PROCESS_NAME`, `GUARD_METHOD`, `MAX_GUARD_FREQUENCY_MINUTES`, `RESUME`, `STOPPED_SENDING`, `METHOD_REFUSED`, `ENDED_REFUSED`, `NOT_GO`, `STATUS_UNREADABLE`, `SCHEDULE_PROBLEM`. Derived from `sysproduction/run_stack_handler.py` (notice). |
| `afts3_bridge/run_guarded.py` | `run_stack_handler` resolves to the bridge's stack handler; docstring residuals. |
| `afts3_bridge/examples/private_control_config.yaml.example` | The guard's entry under `run_stack_handler` (frequency 0 to 60), commented. |
| `afts3_bridge/tests/test_guarded_stack_handler.py` | New: upstream's `processToRun` runs a day with fakes (fake dataBlobs, pysystemtrade's in-memory `controlProcessData` behind the real `dataControlProcess` and `diagControlProcess`, the pin's control config merged with the example by pysystemtrade's merge, a fake stack handler, a clock and sleep of one minute per pass; sockets blocked). The timer list is the pin's (literal) after the guard and follows upstream's function; the guard runs every 5 minutes, first in its pass, and right before the clean-up, on the stack handler's own dataBlob, never closed; a pass gives the same stack-handler calls and process-control state as upstream's own `run_stack_handler`; a refusal (`PaperAccountError`, `RuntimeError`, `KeyError`) sets STOP before the next method, ends the process in the same minute, sends no order after it and runs no `safe_stack_removal`, logs the stop as critical with no full account id, and makes the day raise; a refusal at the first run sends nothing; a failed STOP write still stops every method (one warning each); a later pass and the owner's Go do not resume; the real guard on the handler's connection (a closed connection, a live session); a start under PAUSE, STOP or NO-RUN, or with an unreadable status, is refused before anything is built; PAUSE before the first pass and the owner's PAUSE then STOP: the clean-up runs only after a guard run that passes; the guard runs before every method the config marks as on completion; a guard error before the clean-up refuses it; `run_guarded.main` raises after a refused day; the example's entry repeats the guard and keeps upstream's methods; twelve schedules that would not repeat (61 and 1440 minutes included) refuse to start; frequencies 0 and 60 are accepted; lists the wrapper cannot take refuse; upstream's PAUSE, STOP, start and raise characterised (the clean-up still runs under PAUSE and STOP; STOP refuses a start, PAUSE does not; a raise skips the clean-up and leaves the process marked running); `safe_stack_removal` cancels broker orders and runs on completion only; the notice. |
| `afts3_bridge/tests/test_run_guarded.py` | `EXPECTED_PROCESSES["run_stack_handler"]` is the bridge's function (the resolve probe, with sockets blocked, now imports it). |
| `AFTS3-PATCHES.md` | This section. |

Editing the committed `afts3_bridge/run_guarded.py` and `afts3_bridge/tests/test_run_guarded.py`
keeps AFTS3's pin check refusing this checkout (a modified tracked `.py` file) until these changes
are committed.

### AFTS3 plan Task 26: one stamp zone for the price update and the hook

Status: committed in `d01e00ca` (2026-12-09).

Reason: pysystemtrade stamps IB's hourly bars in the local zone of the process that writes
them (`ibPriceClient._adjust_ib_time_to_local`, pinned by Task 24's characterisation test: it
converts with `tz.tzlocal()` and stores `datetime.fromtimestamp` of the result,
`syscore/dateutils.py:660-663`, which takes the C library's local offset at each instant), and
the hook and the band-age check read stamps and band dates in their own process's zone
(`run_system_afts3.stamp_zone()`, `dateutil.tz.tzlocal()`, which applies the current year's
standard and daylight-saving offsets to every instant; see the residuals). A price update and a hook run in
different zones (a launchd or cron job in UTC, a shell with another `TZ`, travel) date the
same bar differently; with the hook west of the price update, a store one session stale
passes the freshness check silently. So one zone is configured for every pysystemtrade
process on the machine and checked where stamps are written and read:

1. New private-config key `price_stamp_timezone`: an IANA name, the machine's own zone;
   required, no default. At the pin `sysdata/config/defaults.yaml` has no such key, so a
   missing key makes `Config.get_element` raise `missingData` (`sysdata/config/configdata.py:105-110`);
   an empty value reads as `None` (`fill_config_dict_with_defaults`); a private config that is
   not a mapping (an empty file, a list, a string) makes `get_production_config()` raise. All
   of these refuse, as does a value that is not a known zone (`zoneinfo.ZoneInfo`).
2. `targets.stamp_zone_problem(configured, local_zone, instants) -> str | None`: refused when
   the key is not set or not a known zone, when the local zone is not a `tzinfo`, when there
   is no instant, an instant has no zone, or an offset cannot be computed, and when the key's
   UTC offset differs from the local zone's at any instant. It names the first differing
   instant with both offsets and how many of the instants checked differ (`…; offsets differ
   at 480 of 802 instants checked`; equal instants count once), so a long list stays
   readable. The refusal starts `Stamp-zone check refused: ` and ends with what to do
   (run every process in that zone, `TZ`, the AFTS3 runbook's "The stamp zone"). Only offsets
   are compared: two zones that agree at an instant stamp a bar of that instant alike.
   `targets.stamp_instants(stamp, timezone)`: the instants (UTC) a stored stamp, a time without
   a zone, stands for in `timezone`, both of them for a time a daylight-saving change repeats
   or skips; a stamp with a zone, `NaT` or not a time is refused. `price_stamp_zone`,
   `stamp_zone_refusal`, `PRICE_STAMP_TIMEZONE`, `STAMP_ZONE_WHAT_TO_DO`; `price_date_zone` now
   shares `_known_zone` (same message). `targets.stamp_zone_check_instants(now)` (AFTS3
   Ruling 87): the time now, then 00:00 UTC of every day from `STAMP_ZONE_CHECK_DAYS` (400)
   days before its UTC date to as many after, 802 instants (801 when the time now is a UTC
   midnight); a time now without a zone, or one whose days fall off the calendar, is refused.
   A zone with the key's offset today but other daylight-saving rules (`America/Panama` for
   `America/New_York` in December) differs at some of those midnights, whatever the season.
3. `run_system_afts3.require_stamp_zone(get_config, instants) -> str`: reads the key from
   `get_config()` (`configured_price_stamp_timezone(config)`, `None` when missing) and the
   local zone from `stamp_zone()` (the one definition), returns the key or raises
   `AFTS3TargetsError` with the refusal, an unreadable config or local zone included.
4. The hook: `_check_freshness_config` calls `require_stamp_zone(lambda: self.data.config,
   stamp_zone_check_instants(utc_now()))` with the freshness keys, before AFTS3 runs;
   `_check_prices_fresh` first checks
   each instrument's last adjusted-price stamp read in `price_stamp_timezone`
   (`_check_stamp_zone_at_stamps`), before the stamps are compared with the expected stamp
   date, so a stamp from the other side of a daylight-saving change is checked at its own
   offset; the refusal names the stamps, and a stamp with a zone (pysystemtrade stores none)
   is refused naming its instrument. Both checks are logged as critical and raised like the
   hook's other refusals, before anything is written.
5. `run_guarded`: `update_historical_prices` joins `GUARDED_PROCESSES` (not
   `BAND_AGE_PROCESSES`). The order is stamp zone → paper guard → band age (the two
   order-generating processes) → process. The zone step reads the config through
   `main(…, config_factory=get_production_config)`, the object `dataBlob.config` returns, with
   no `dataBlob`: a refusal prints `FAIL: Stamp-zone check refused: …`, is logged as critical
   (`get_logger("AFTS3-Run-Guarded")`), exits 1 and starts nothing, not even the guard's IB
   connection; a missing private config now refuses there, before the guard would connect to
   the default port. The zone is checked at `stamp_zone_check_instants(run_system_afts3.utc_now())`,
   the hook's clock and the days around it. The
   PASS line names the zone: `PASS: the local time zone matches price_stamp_timezone <zone> and
   the Gateway session is on paper accounts only; starting <process>` (with `, the Gateway
   session is on paper accounts only and no AFTS3 band is older than its session's cutoff` for
   the band-age processes); the PASS line quoted in the Task 20 section below (committed) now
   starts this way, and the Task 25 section quotes the line as it reads now. While `PAPER_ACCOUNT_PREFIXES` is empty the guard refuses the price
   update too, like every order process. Docstring and `--help` say the processes are the
   price update and the order processes.

Residuals: the zone is checked once, at the start. A local zone that differs from the key
only for hours around a daylight-saving change, between the midnights checked, passes both
`run_guarded` and the hook's check at the time now; the hook's check at the last stamps tests
the hook's own zone at those instants, not the zone a stamp was written in. The
bootstrap's `seed_price_data_from_IB(instrument_code)` has no entry point (its module prompts
for the code): the AFTS3 bootstrap runbook checks the shell's zone with `require_stamp_zone`
before seeding. `interactive_manual_check_historical_prices`, the tool the price update names
after a spike, downloads from IB and writes stamps (`update_historical_prices_for_instrument`)
with neither the zone check nor the guard: the AFTS3 daily-cycle runbook runs it only in the
shell where step 3 (the guarded `update_historical_prices`) has just passed, or with
`TZ=<price_stamp_timezone>`. pysystemtrade's scheduled price process `run_daily_prices_updates`
(`sysproduction/run_daily_price_updates.py`, Stage D) is not guarded. The stored stamps take
the C library's offset at each instant (`datetime.fromtimestamp`), `stamp_zone()` the current
year's offsets: in a zone whose standard offset changes within the 400 days either side of the
time now, the check can refuse a correct configuration (under the right key and `TZ`: a
refusal, never a pass). Measured on 2026-12-09 at every hour from 400 days before to 400 days
after (19 201 instants), `tzlocal()`, `fromtimestamp` and `zoneinfo` agree everywhere for
`Asia/Singapore`, `America/New_York`, `Europe/London` and `Asia/Almaty` (its 2024 change is
outside that window).

| File | Change |
|---|---|
| `afts3_bridge/targets.py` | `stamp_zone_problem`, `stamp_instants`, `stamp_zone_check_instants`, `price_stamp_zone`, `stamp_zone_refusal`, `PRICE_STAMP_TIMEZONE`, `STAMP_ZONE_CHECK_DAYS`, `STAMP_ZONE_WHAT_TO_DO`; `price_date_zone` through `_known_zone`. Written against Python's `zoneinfo`, no lines copied. |
| `afts3_bridge/run_system_afts3.py` | `configured_price_stamp_timezone`, `require_stamp_zone`; the hook checks the zone with its freshness keys (at `stamp_zone_check_instants(utc_now())`) and at the last stamps (`_check_stamp_zone_at_stamps`); module docstring. |
| `afts3_bridge/run_guarded.py` | `update_historical_prices` in `GUARDED_PROCESSES`; `GUARD_LOG_NAME`; `main(…, config_factory=get_production_config)`; `_stamp_zone_step` first, at `stamp_zone_check_instants(utc_now())`; the PASS line names the zone; docstring and help text. |
| `afts3_bridge/examples/private_config.yaml.example` | `price_stamp_timezone` with an example zone and a comment telling the owner to set the machine's own (`readlink /etc/localtime`). |
| `afts3_bridge/tests/test_stamp_zone.py` | New: missing, unknown (misspelt, a directory, empty, padded, an absolute path, a number, a bool, a list), matching (same zone, other names with the same offsets, the process's own `tzlocal()` under `TZ`), an offset differing now (London, UTC, Singapore, New York; a process under `TZ=UTC`), an offset differing only at a stamp's date across daylight saving (`America/Panama` against `America/New_York`), the first differing instant named; refused: no instant, an instant without a zone (naive, `NaT`, a date, `None`), a local zone that is not a `tzinfo`, an offset that cannot be computed, an instant past the calendar in UTC; `stamp_instants` (one instant, two across a repeated or skipped hour, refusals); `require_stamp_zone` (the key returned; missing, empty, unknown, Panama; an unreadable config; a local zone that cannot be read); pysystemtrade's own loader on a private config in a temporary folder: the key has no default at the pin, an empty file, a list and a string refuse, a missing private config refuses; `stamp_zone_check_instants` (the span, 802 instants, the UTC date of the time now, a midnight time now listed once, a time now without a zone or at the calendar's end refused); over the window, Panama refused against New York in December (the first differing midnight, 480 of 802), Singapore under `TZ` matching Singapore, New York under `TZ` matching New York at either side of both 2026 changes; the first differing instant and the count named, equal instants counted once |
| `afts3_bridge/tests/test_run_system_afts3.py` | The `world` fixture sets `price_stamp_timezone` with the stamp zone; new: a missing, empty, unknown or numeric key and a local zone other than the key's (Singapore, UTC, London) refused before AFTS3 runs (no subprocess, nothing written); a store with one instrument's last stamp (Friday, New York daylight time) refused in a test zone that differs from New York only around that stamp, after AFTS3 and before anything is kept, and accepted in New York (each instrument in turn); a last stamp with a zone refused; the example's key; Panama refused against New York in December before AFTS3 runs (the window) |
| `afts3_bridge/tests/test_run_guarded.py` | The fakes gain the config and the logger; `update_historical_prices` in the processes (not band age); new: the stamp-zone refusal (missing, empty, unknown, another zone, an unreadable config) for every process runs nothing, builds no guard `dataBlob` and is logged as critical; the zone is checked at the hook's clock; the guarded price update needs the paper-account rule; the order zone → guard → band age → process; `main`'s default `config_factory` is `get_production_config`; `update_historical_prices` resolves at the pin, in a fresh interpreter with sockets blocked, to a function called without arguments; Panama refused against New York in December for every process; the window follows the hook's clock (the first differing midnight for two times now); a zone with New York's rules (`America/Toronto`) passes |
| `AFTS3-PATCHES.md` | This section. |

Editing the committed `afts3_bridge/run_guarded.py`, `afts3_bridge/run_system_afts3.py`,
`afts3_bridge/targets.py`, `afts3_bridge/tests/test_run_guarded.py` and
`afts3_bridge/tests/test_run_system_afts3.py` makes AFTS3's pin check refuse this checkout (a
modified tracked `.py` file) until these changes are committed.

### AFTS3 plan Task 25: band-age refusal before order generation

Status: committed in `d01e00ca` (2026-12-09).

Reason: the order generator (`orderGeneratorForBufferedPositions`) trades every
instrument's last optimal position for the strategy, however old
(`sysexecution/strategies/classic_buffered_positions.py:49-76`). A hook run that is refused
or not run (AFTS3 daily-cycle step 7) writes no band, so step 9 would trade the previous
session's bands. `python -m afts3_bridge.run_guarded` now runs a band-age check for
`update_strategy_orders` and `run_strategy_order_generator`, after the paper-account guard
passes and before the process is resolved; `run_stack_handler` is not checked.

1. The check runs on a `dataBlob` of its own (log name `AFTS3-Band-Age`), closed whatever
   the verdict. The control config is read from YAML; `diagControlProcess`, through which
   pysystemtrade reads it, adds `mongoControlProcessData` (process status in MongoDB), and the
   bands come through `parquetOptimalPositionData`; a failed close prints a warning and keeps the
   verdict. A `dataBlob` that cannot be set up prints `FAIL: could not set up pysystemtrade's
   data for the band-age check (…)` and exits 1.
2. The strategies are those whose `run_systems` entry, read as `run_systems` reads it
   (`get_list_of_strategies_for_process`, `get_strategy_class_object_config`: the control
   config with the private one), has an `object` that resolves, through
   `syscore.objects.resolve_function` as `run_systems` resolves it, to
   `afts3_bridge.run_system_afts3.runSystemAFTS3` or a subclass. An entry that is not a
   mapping, has no `object`, or whose `object` does not resolve to a class (a mistyped name
   resolves to `None`, `syscore/objects.py:60`; a mistyped module raises) is refused, naming
   the strategy and the object: `run_systems` cannot run it, so it writes no band, and the
   check cannot tell whether it is an AFTS3 strategy. An `object` that resolves to another
   class is not checked. Each AFTS3 strategy is built from its resolved class as
   `run_systems` builds it (the entry without `object`, `max_executions` and `frequency`),
   so the hook's defaults and rules apply: `price_date_timezone`, `price_date_cutoff`, and
   `targets.read_hook_strategy_config` (`afts3_root` absolute, the AFTS3 config's
   instruments), the helper the hook itself now uses.
3. Every instrument of the AFTS3 config, and every other instrument the strategy holds a band
   for, must hold a `bufferedOptimalPositions` whose `date` (naive, machine-local, as the hook
   writes `datetime.datetime.now()`) is at or after the cutoff of the expected session
   (`targets.expected_session_date`, the hook's freshness session) and not after the time
   now, both converted to the stamp zone `run_system_afts3.stamp_zone()` (one definition for
   the hook and the check).
4. Refused, each named in one reason: a band before the cutoff (its date and the cutoff in
   the stamp zone), a band dated after the time now (only a clock set back or a stamp zone
   moved west since it was written makes one), an instrument without a band (`missingData` from the Parquet store), a
   band that cannot be read, a band that is not a `bufferedOptimalPositions`, a band date that
   is not a naive date and time (`None`, `NaT`, zoned, a `date`, text), an entry or AFTS3
   config that cannot be read, a `run_systems` object that does not resolve to a class, a
   strategy in `run_strategy_order_generator` without a `run_systems` entry, and a control
   config that cannot be read.
5. A refusal prints `FAIL: Band-age check refused: …` (the reason ends with what to do), is
   logged as critical on the check's `dataBlob`, exits 1 and starts nothing. On a pass the
   PASS line reads `PASS: the local time zone matches price_stamp_timezone <zone>, the Gateway
   session is on paper accounts only and no AFTS3 band is older than its session's cutoff;
   starting <process>` (the zone from Task 26). An unexpected error from the check propagates
   after the close.

Residual: for `run_strategy_order_generator` the check guards the launch, not the trade.
`processToRun` waits in `_start_or_wait` (`syscontrol/run_process.py:170-181`, a 60 s
loop) until the process's start time, 20:10 machine-local by default
(`syscontrol/control_config.yaml:9`, `is_it_time_to_run` in
`sysproduction/data/control_process.py:171-179`), then runs each strategy once. A launch
before the session's cutoff accepts the previous session's bands; if that session's step 7
is then refused, the process still trades those bands hours later. Start
`run_strategy_order_generator` only after step 7 has written this session's bands, inside
its start window; a check at trade time is a Stage D item. `update_strategy_orders` (the
supervised step 9) trades at once.

Measured at the pin: an unparseable `private_control_config.yaml` is read as missing
(`sysdata/config/private_config.py:14-29` prints `missing or misconfigured` and returns an
empty dict), so the defaults list no strategy for `run_systems` or
`run_strategy_order_generator`: nothing is checked and the order generator has nothing to
trade.

| File | Change |
|---|---|
| `afts3_bridge/band_age.py` | New: `afts3_strategies(data) -> dict[str, dict]` (raises `BandAgeError` for an entry it cannot tell apart), `hook_arguments(entry) -> dict`, `stale_band_problem(data, now) -> str \| None`, `BandAgeError`; constants `RUN_SYSTEMS`, `ORDER_GENERATOR`, `RUN_PROCESS_KEYS`. Written against pysystemtrade's API, no lines copied (no notice). |
| `afts3_bridge/targets.py` | `read_hook_strategy_config(afts3_root, afts3_config_filename)`: the hook's rule (`afts3_root` absolute, then `read_strategy_config`), public so the check shares it. |
| `afts3_bridge/run_system_afts3.py` | `runSystemAFTS3._get_strategy_config` calls `read_hook_strategy_config` (same refusal and message). |
| `afts3_bridge/run_guarded.py` | `BAND_AGE_PROCESSES`, `band_age_data_blob`, `main(…, band_age_data_factory=band_age_data_blob)`; the guard and the band-age check are separate steps (`_paper_guard_step`, `_band_age_step`), each returning a refusal or `None`; the band-age step reads the clock through `run_system_afts3.utc_now`. |
| `afts3_bridge/tests/test_band_age.py` | New: fresh bands pass (New York and Singapore stamp zones); a band before the cutoff, at the cutoff, from the previous session; an instrument without a band; a strategy that is not the hook is ignored; weekend and pre-cutoff runs accept the previous session's bands; the hook's defaults and an entry's own zone and cutoff; the stamp zone read through `run_system_afts3`; the example control config; the entries as `run_systems` reads them (`get_class_object_and_other_arguments`); every strategy (each in turn the stale one) and every problem named; bands held outside the config; a band dated after now; a `run_systems` object that does not resolve to a class (a mistyped class, a mistyped module, no module, a function) or no object, refused with bands two sessions old; a subclass of the hook built from its own class, and the hook under another path, are checked; resolving the objects opens no connection (a fresh interpreter with sockets blocked); an order-generator strategy without a `run_systems` entry; fail closed on an unreadable AFTS3 config, a bad entry, an entry that is not a mapping (a `BandAgeError`, not an `AFTS3TargetsError`), a control config that cannot be read, an unreadable band or band list, a band that is not buffered, unusable dates, a clock without a zone and a stamp zone that cannot be read; an unparseable private control config lists no strategy; the process names are pysystemtrade's. The band store is pysystemtrade's Parquet store in a temporary folder and the control config is read by pysystemtrade's loader (no IB, no MongoDB). |
| `afts3_bridge/tests/test_run_guarded.py` | The fakes gain the band-age step; new tests: the order guard → band age → process, a band-age refusal runs nothing and is logged as critical, the stack handler is not checked, a setup failure, a failed close, an unexpected error, the real check through `main` (fresh and a day old); `main`'s default `band_age_data_factory` is `band_age_data_blob`. |
| `AFTS3-PATCHES.md` | This section. |

Editing the committed `afts3_bridge/run_guarded.py`, `afts3_bridge/run_system_afts3.py`,
`afts3_bridge/targets.py` and `afts3_bridge/tests/test_run_guarded.py` makes AFTS3's pin
check refuse this checkout (a modified tracked `.py` file) until these changes are
committed.

### AFTS3 plan Task 24: characterisation of the stamp zone

Status: committed in `d01e00ca` (2026-12-09).

- `afts3_bridge/tests/test_stamp_zone_characterisation.py` (new): pins how `ibPriceClient._adjust_ib_time_to_local` and `_ib_timestamp_to_datetime` stamp prices (machine-local naive time for intraday bars, daily bars unchanged, midnight daily stamp at 23:00) against the bridge's `stamp_zone()`, for Asia/Singapore, America/New_York and Europe/London. Run before any move of AFTS3's pin.

## Committed in f2b3bc78

The sections below describe the changes of the bridge commit `f2b3bc78` (the table above), newest
first. The later pending sections above change some of them; each says where.

### AFTS3 plan Task 20: guarded entry point for the order processes

Status: committed in `f2b3bc78`.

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
re-logins (superseded for the stack handler by Task 27, which repeats the guard inside
it). Nor is an edit of the private config after the start (each new `dataBlob` reads it
again). After a Gateway restart or re-login, run
`python -m afts3_bridge.check_paper_account` again, and stop the stack handler if it
fails. pysystemtrade's interactive tools are not guarded either: in
`interactive_order_stack`, menus 12 ("Create (and try to execute...) IB broker orders")
and 16 ("Cash FX trade") send orders to IB, 15 ("Manual trade") creates orders for
execution, and 42 ("End of day process (cancel orders, mark all orders as complete,
delete orders)", under menu 4) cancels the unfilled broker orders through the tool's own
connection, so the AFTS3 daily-cycle runbook uses only its menu 0 (View) and, under menu 4
(Delete and clean), 40 and 41, never 42 (menu 42 named in the AFTS3 final fix wave).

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

Status: committed in `f2b3bc78`.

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
  local zone read as `tz.tzlocal()`, the call `sysbrokers/IB/client/ib_price_client.py`
  converts IB's times with. pysystemtrade stamps IB's hourly bars in that zone, the zone
  stripped: it stores `datetime.fromtimestamp` of the converted time
  (`syscore/dateutils.py:660-663`), the C library's local offset at that instant, while
  `tzlocal()` applies the current year's offsets (the residual is in Task 26). Daily bars
  are stamped at 23:00 of the session date;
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

Status: committed in `f2b3bc78`.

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

Status: committed in `f2b3bc78`.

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

The refusal for optimal positions outside the AFTS3 config now points to the runbook procedure (`docs/runbooks/pst-daily-cycle.md`, "Retiring an instrument") instead of a delete, which does not exist at the pin. It says to put the instrument back in the config first and close its position through the usual cycle (steps 7, 9 and 10), then, in one sitting, take it out of the config and move its file, with no step 7 or step 9 between those two. This is AFTS3 plan Task 19. Status: committed in `f2b3bc78`.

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

Plan Task 13 Step 5 (owner) is done: the editable sibling re-installed
(`uv pip install -e ".[parquet,dev]"`), the import checked from outside the checkout, and the
bridge committed on `feature-afts3-bridge` as `f2b3bc78`, recorded in the table above. Every
later commit takes the same form (below) and gets its own row there.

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
