# Turning pysystemtrade into a library: architecture and plan

Status: **proposal, waiting for your approval. No code has been changed.**
Date: 2026-12-31. Based on `develop` at `e70f2c88`, which has everything upstream has today.
Companion file: [module map](2026-12-31-library-refactor-module-map.csv), which says for each of the 474 modules where it goes.

## 1. The short version

**Goal.** One installable Python package that offers pysystemtrade's backtesting and live trading as separate parts, so that your own trading system can import only what it needs.

| Question | My answer | Section |
|---|---|---|
| How should we refactor? | First move the files into clean layers with a script, without changing any formula. Then redesign the parts that are tied to databases, global settings and menus, one layer at a time. | 3, 4 |
| How much stays? | 346 of 474 modules: 244 only move and 102 are redesigned. The other 128 go. | 4.4 |
| Do we still sync with upstream? | Follow it, but do not merge it. A script lists upstream's real fixes and we port them. Last year that would have been 37 commits. | 5 |
| Where do we try it? | In `aast`, as you suggested. It has no trading system today, so we add a small one. | 6 |
| In what order? | Safety tests, move, research half, live half, Interactive Brokers (IB). You can stop after any phase. | 7 |

### Two things to know first

**You decided this question once before.** The `afts3` project already uses this repository for its data pipeline and orders. On 2026-12-04 you accepted decision D12 there: *do not refactor pysystemtrade*. Its reasons were good, so this plan has to answer them:

| Reason in D12 | Answer in this plan |
|---|---|
| Upstream changes so much that merges would conflict | True, I measured it (section 5). So we do not merge, we port. |
| The live-trading code has almost no tests | True, tests run only 2% to 16% of it (section 2.1). So phase 0 writes tests before anything moves. |
| It would delay afts3 | It does not touch afts3. The refactoring has its own branch and its own folder. |
| afts3 does not need it | Still true. This library is worth building only if you want to import these parts directly. |

**The code you have today has a serious bug.** With the standard install, every delete in MongoDB fails. The code calls `collection.remove()` (`sysdata/mongodb/mongo_generic.py`, lines 121, 124 and 278), which no longer exists in PyMongo 4, and this repository has required PyMongo 4 since 2026-09-29. I ran the call with the required version and it raises `TypeError`. It affects removing orders from the stack, undoing failed orders, releasing locks, and closing any process that used IB. Upstream has the same bug, and afts3's tested setup (PyMongo 4.20.2) would meet it on its first IB run. I have not fixed it, because this task is a plan.

### Decisions I need from you

| # | Decision | I recommend |
|---|---|---|
| 1 | Which approach (section 3)? | B, move and then redesign |
| 2 | Is afts3 the trading system this library is for? | If yes, build the live half first. afts3 already has its own backtest engine, so the research half would mostly repeat it. |
| 3 | Store live state in SQLite instead of MongoDB? | Yes. No server to run, and an order with its child orders is saved completely or not at all. |
| 4 | Drop the menus, process manager, dashboard and email reports? | Yes. Your own system will have its own way to schedule and show things. |

## 2. Architecture today

### 2.1 The parts

| Package | Lines | Role | Run by tests |
|---|---:|---|---:|
| `syscore` | 5,039 | Dates, pandas helpers, file paths, menus | 55% |
| `sysobjects` | 7,072 | Instruments, contracts, rolls, prices, positions | 50% |
| `sysquant` | 6,164 | Volatility, correlation, portfolio weights | 70% |
| `sysdata` | 11,557 | Reading and writing data in four technologies, settings | 39% |
| `systems` | 17,549 | The backtest engine and trading rules | 46% |
| `sysbrokers` | 5,535 | Broker interface and the IB implementation | 20% |
| `sysexecution` | 8,903 | Orders, order stacks, execution algorithms | 16% |
| `sysproduction` | 21,619 | Daily jobs, live data services, reports, menus | 2% |
| `syscontrol` | 1,287 | Starts, stops and watches the daily processes | 2% |
| `sysinit` | 3,816 | First-time data loading, roll calendars | 17% |
| `syslogging`, `syslogdiag`, `dashboard` | 1,377 | Logging, email, web page | low |

The last column is generous, because importing a file already runs some of its lines.

### 2.2 How a backtest runs

```
 prices, carry, FX, costs                          settings (YAML)
   csvFuturesSimData or dbFuturesSimData             Config
                 └──────────────────┬─────────────────┘
                                 System
 rawdata ─► rules ─► forecastScaleCap ─► combForecast ─► positionSize ─► portfolio ─► accounts
 volatility  raw      scaled and          weighted        contracts for   weights,     P&L, costs,
 and carry   forecast capped forecast     forecast        one market      buffers      statistics
```

Each stage is an object inside `System`. A stage finds the others by name, for example `self.parent.rawdata`, and all results are kept in one cache.

### 2.3 How a trading day runs

```
 evening   IB prices ─► multiple and adjusted prices ─► one backtest per strategy
                                                              │ optimal position with a buffer
                                                              ▼
           compare with the current position, apply limits and overrides
                                                              │ instrument orders
                                                              ▼
 daytime   instrument order ─► contract orders ─► broker orders ─► IB
                  ▲                  ▲                  │
                  └───────── fills go back up ──────────┘   positions are updated
```

Orders, limits, roll status and process status are stored in MongoDB. Prices, positions and capital are stored in Parquet files.

### 2.4 What is good, and what gets in the way

**Worth keeping**

- The formulas. Trading rules are already plain functions, and volatility, weights, costs and P&L are well separated.
- The order flow, with its three levels, locks, limits and overrides. It has years of live use behind it.
- Strategies as plug-ins: a strategy is a class named in a settings file.
- The dependencies between *files* contain no circle at all. This is the best news in the whole study (see the first row below).

**In the way of a library**

| Problem | Evidence |
|---|---|
| The packages are tangled | 12 packages form one big circle, and 125 imports point the wrong way, such as `sysdata` importing `sysexecution`. No single file is part of a circle, so the problem is which folder a file is in, not how it is written. |
| Everything comes along | A backtest on CSV files loads 154 internal modules plus the IB client, the MongoDB driver and PyArrow, and takes 5 to 8 seconds to import. With IB and MongoDB blocked, the results are the same, so it does not need them. |
| Importing has side effects | It switches your whole program's logging to DEBUG and prints a line. 107 functions create a logger in their default arguments. |
| Hidden settings | 17 places read one global settings file. A backtest also fills gaps in its settings from your *private live* settings, without telling you. A misspelled setting is accepted silently. |
| `dataBlob` works by class name | It cuts up class names such as `mongoFuturesContractData` to decide what to connect to. Nothing shows which data a function needs. |
| It takes over package names | Installing it adds 16 top-level packages, including `data`, `docs`, `examples` and `private`. They can clash with your own. |
| It blocks modern projects | It requires `pandas<3`. `aast` requires `pandas>=3.1.2`, so the two cannot be installed together. |
| Decisions are mixed with questions | The logic for rolls and position limits sits inside menu scripts that wait for keyboard input. |
| Hand-made undo code | MongoDB saves each order separately, so five files contain code to undo half-saved orders. That code depends on deletes, which are broken now. |

**Tests.** The suite has 146 tests: 113 pass and 33 are skipped or expected to fail. On pandas 3.1 with Python 3.15, 111 pass and 2 fail, both because of one line in `sysquant/returns.py`. One more break has no test: `length_in_months` of an account curve crashes on pandas 3. The example backtest gives the same Sharpe ratio (0.478155204391) and the same final positions on both versions.

## 3. Three ways to do it

| | A. Wrap it | **B. Move, then redesign (recommended)** | C. Write it new |
|---|---|---|---|
| Idea | Keep upstream's code as it is and put a small, clean interface on top | Move files into clean layers by script, then redesign the parts tied to databases, settings and menus | Write a new library and use pysystemtrade as the reference |
| You get | Something usable quickly | A real library with the formulas you already trust | The cleanest code |
| Upstream | Sync as today | Port fixes, partly by script | Read upstream and rewrite each fix |
| Main cost | Nothing is removed and the architecture stays. It still needs small patches for pandas 3 and for loading without IB. | About 20,000 lines to redesign, mostly in the live half | You lose code hardened by years of live use, and repeat much of what afts3 already has |
| Removes unneeded files and redesigns the architecture | No | Yes | Yes |

I recommend B. Choose A if you mainly want to use the formulas soon and are not sure that you will use the live half.

## 4. Proposed architecture

### 4.1 Layers

`systrade` is a working name. It is easy to change until phase 1.

```
 your trading system: aast, afts3 or a new one, using any layer directly
 ──────────────────────────────────────────────────────────────────────────────────
 7  jobs       daily steps as functions          reports   P&L, risk, slippage, position checks
 6  live       positions, limits, rolls, order flow, execution algorithms
 5  backtest   System, its stages, accounting    brokers   interface, SimBroker, IB
 4  storage    interfaces, with memory, CSV, Parquet and SQLite versions
 3  rules      trading rules as functions        config    checked settings
 2  quant      volatility, correlation, weights  futures   roll calendars, stitched prices
 1  domain     instruments, contracts, orders, positions, limits
 0  core       dates, pandas helpers, errors
```

**One rule holds it together:** a package may import only from the rows below it. A test checks this on every change.

I tested this layout against the real imports. Moving the files, without changing any logic, reduces the wrong-way imports **from 125 to 4**. One is only a type hint. The other three are in the roll script, which uses roll calculations that sit in the reports folder today. They belong in `live`.

| New package | Lines | Of which redesigned | Run by tests today |
|---|---:|---:|---:|
| `core`, `domain`, `quant`, `futures`, `rules` | 19,183 | 0 | 22% to 85% |
| `config` | 465 | 299 | 83% |
| `storage` | 8,088 | 1,290 | 38% |
| `backtest` | 16,362 | 259 | 54% |
| `brokers` | 5,510 | 2,713 | 20% |
| `live` | 10,063 | 7,557 | 4% |
| `jobs` | 3,521 | 3,521 | 3% |
| `reports` | 6,742 | 4,513 | 0% |

The table shows where the work and the risk are: in the live half.

### 4.2 What changes

| # | Today | Proposed | Why |
|---|---|---|---|
| 1 | 16 top-level packages | One package, `systrade`. IB, Parquet and plotting are optional extras. | Installs next to anything |
| 2 | Formulas inside stage methods that need a `System` | Plain functions in `quant`. The stages stay and call them. | You can size a position without a `System`, and the numbers do not change |
| 3 | `dataBlob`, found by class name | Four interfaces: prices, instrument catalogue, live state and broker. A small `Workspace` object holds the ones you chose. | You see what each function needs, and tests can use in-memory versions |
| 4 | One settings object that accepts anything | Separate, checked settings for backtest and live. Unknown names are errors. Paths are normal file paths. Strategy files keep their format, only the paths of functions in them change. | Mistakes show up at once, and live settings cannot leak into a backtest |
| 5 | Targets reach the order flow only through a class that `run_systems` starts | One small record between strategy and execution: `OptimalPosition` (instrument, lower and upper position, reference price and contract, time). For an exact target, lower and upper are the same. | **Any** system can send targets to the live half, whichever engine made them |
| 6 | Live state in MongoDB and Parquet | One SQLite file. An order and its child orders are saved in one step. One process trades at a time, and others can read. | No server, and the undo code disappears |
| 7 | A broker interface, but IB is its only version | The same interface with a second version, `SimBroker`, for tests and replays | The live half can be tested without an account |
| 8 | Decisions inside menus | Functions that return a decision, such as "roll this contract", and separate functions that carry it out | Testable, and your system chooses who confirms |
| 9 | Work done at import | Standard Python logging, and nothing else at import | Behaves like a normal library |

### 4.3 What using it looks like

A sketch. Names may change.

```python
# 1. Only the formulas
vol = quant.mixed_vol(price.diff())
forecast = 3.75 * rules.ewmac(price, vol, Lfast=16, Lslow=64)
contracts = quant.position_for_risk(forecast, price, vol, capital=100_000, risk_target=0.20, multiplier=5)

# 2. A backtest on your own prices
result = backtest.run(MemoryPrices({"SP500": price}), "my_strategy.yaml")
result.portfolio.sharpe()

# 3. One trading day, without a broker account
ws = Workspace(prices=ParquetPrices("data"), state=SqliteState("state.db"), broker=SimBroker())
jobs.store_targets(ws, "my_strategy", targets)      # targets from any system
jobs.create_orders(ws, "my_strategy")
OrderFlow(ws).run_once()
```

### 4.4 What stays and what goes

**Stays:** trading rules, volatility, correlation and weight estimation, `System` and its stages, accounting, dynamic optimisation, static instrument selection, the tool that saves estimated weights as fixed settings, roll calendars and price stitching, price cleaning, roll decisions, capital, position and trade limits, overrides, the order flow and its algorithms, the IB connection, the daily jobs, and the P&L, risk, slippage and reconciliation reports as tables.

**Goes:** 128 modules with 19,984 lines.

| What | Lines | What replaces it |
|---|---:|---|
| Interactive menus and prompts | 4,587 | The calculations inside them become functions. The menus are not replaced. |
| Process manager, monitor, web dashboard | 3,126 | Your own scheduler calls `jobs`. The order flow keeps a go, pause and stop switch, because that is a safety feature. |
| Arctic, MongoDB code, CSV copies of live state, backups | 2,499 | SQLite and Parquet. A backup is a copy of the files. |
| One-off data scripts | 2,187 | The five scripts that build a price history become jobs. One new job, which copies prices from one store to another, replaces the rest. |
| Report delivery as PDF and email, and the strategy detail report | 1,943 | Reports return tables |
| A live "scalper" script, samples | 1,724 | Nothing |
| An optimiser that nothing uses (`full_handcrafting.py`), a test helper | 1,555 | Nothing |
| `dataBlob`, the search for private settings, saved backtest files | 1,321 | `Workspace` and `config`. A job can save a backtest's results as Parquet. |
| Own logging system and email | 1,042 | Python's `logging` |

Also gone from the new branch: 737 MB of price files, `docs/`, `examples/`, and the Linux scripts. Small samples stay for the tests. Everything is still on `develop`, and aast's `make_data.py` keeps reading the prices from there.

### 4.5 What we do not do

- No new trading ideas and no changed formulas. If a result changes, that is a bug.
- No renaming inside moved code. It keeps upstream's names, so that upstream's fixes still fit.
- No live account at any point in this plan.

## 5. Staying in sync with upstream

**Decision: follow upstream, but never merge it into the new branch.** We need its fixes, not its folder structure.

**Upstream is quiet now.** It had 521 commits in the first half of 2023, and 64 and 53 in the two halves of 2026. In the last 12 months I count 138 commits:

| Commits | What they are |
|---:|---|
| 72 | Formatting, docs, tests, build tools, tidying of imports |
| 56 | Real changes in behaviour, such as "fix sign error in SR cost adjustment" |
| 10 | Instrument or configuration data only |

**What each way would have cost over those 12 months**

| | Result |
|---|---|
| Merge | Conflicts in 65 files, even if we had only *moved* files and redesigned nothing. Another 64 files changed upstream that we had deleted. |
| Port commit by commit | Of the 56 real changes, 23 can be applied by script, 14 need hand work and 19 are in parts we drop. |

So the cost is about three commits a month, instead of a large and risky merge.

**How it works**

1. Your `develop` stays an exact copy of upstream. You update it as you do now, with "Sync fork".
2. The module map becomes a file in the repository. The move script and the report below both use it.
3. A small report lists new upstream commits that change behaviour in modules we kept. For moved modules it prepares the patch with the new paths. For redesigned modules it names the place to look at.
4. Each fix becomes a normal commit that names the upstream commit it came from.
5. The recorded results (phase 0) are made again from the newer upstream, to confirm that both still agree.

Doing this once a month is enough, and always before you trade with it. If a year passes in which you used nothing from it, stop.

## 6. Trying it out in aast

**What aast is.** Two books, 54 notebooks and a 254-line toolkit. Its own plan excludes live prices, brokers and trading bots. There is nothing yet to plug the library into, so we add a small trading system.

**What we add.** A new branch in aast with one new folder, `system/`, that has its own `pyproject.toml`. The books and notebooks do not change and need nothing new. The system trades the strategy of chapter 14, *continuous trading*, because pysystemtrade works the same way. The trailing stops of chapters 7 to 13 have no counterpart in pysystemtrade's backtest engine and stay in aast.

**What it proves**

| Check | Status |
|---|---|
| aast and the library can share one environment | The planned dependencies resolve on Python 3.13 and 3.15 |
| Same formulas, same numbers | Already true for the current code: aast's diversification multiplier and volatility are identical, its method two equals the breakout rule to 12 decimals, and the Sharpe ratio agrees to 4 |
| A library backtest equals `toolkit.run_strategy(continuous=True)` | Phase 3. Every difference must be explained, for example the number of trading days in a year. |
| **Replay:** history fed day by day through the live half with `SimBroker` ends with the same positions and P&L as the backtest | Phase 5. This is the most important test of the project. |

**What it cannot prove:** contract rolls and IB. Rolls are tested in the library with the contract prices that upstream already ships for its tests. IB needs a paper account, and only you should connect it.

**And afts3?** Nothing changes for it. Later, its file bridge could be replaced by `OptimalPosition`, if you want that.

## 7. Plan

Each phase ends with something usable and a stop where you decide whether to go on. "Same results" means equal to within rounding (1e-9).

| Phase | What happens | Finished when | Size |
|---|---|---|---|
| **0. Safety net** | Record what the unchanged code does today: four backtests (fixed weights, estimated weights, dynamic optimisation, order simulator), price stitching and rolls, and the order flow with a fake broker and in-memory storage | The results are saved, and a second run gives the same | New tests only |
| **1. Move** | Delete what no kept module needs. Move all 346 kept modules by script. Add the import-rule test and the upstream report. Support pandas 3 and Python 3.12 to 3.15. | Same results as phase 0, order flow included. Importing the backtest loads no IB and no database. | 69,934 lines moved by script, about 25 imports cut by hand |
| **2. Research half** | Formulas as functions, checked settings, prices from memory, CSV or Parquet | A backtest runs on a plain pandas Series. Same results as phase 0. | About 560 lines redesigned, and formulas taken out of six stage files (4,900 lines) |
| **3. aast, part one** | New branch in aast, `system/` with a backtest | The number checks in section 6 pass | Small |
| **4. Live half** | SQLite state, `SimBroker`, orders, limits, capital, rolls, daily jobs | The order-flow tests of phase 0 pass on the new code | About 12,400 lines redesigned |
| **5. aast, part two** | Replay history through the live half | Positions and P&L equal the backtest | Small |
| **6. IB and reports** | The IB version of the broker interface, and the reports as tables | Tests with recorded IB answers pass. The paper account is your step. | About 7,200 lines redesigned |

The recorded results come from the unchanged code at `e70f2c88`, running in its own environment with the pandas version that it requires. They are saved as files in the new branch, so later phases do not need the old code.

The library keeps working between phases. `dataBlob`, the MongoDB code and the old settings move along in phase 1 and are deleted only in the phase that replaces them: settings in phase 2, `dataBlob` and MongoDB in phase 4. In phase 1, `dataBlob` only learns to load IB and MongoDB when they are first used.

**If afts3 is your trading system,** phases 0 and 1 stay the same, the live half comes next, and phase 2 shrinks to settings and storage. The replay test then uses afts3's targets, and aast keeps only the number checks.

## 8. Risks

| Risk | What we do about it |
|---|---|
| The live half changes behaviour without anyone noticing, because it has almost no tests | Phase 0 comes first. No live code moves before its tests exist. afts3's bridge tests show that this code can run with fakes. |
| Numbers drift | Every phase is compared with results recorded from the unchanged code |
| The project is large, and most of it is the live half | You can stop after any phase. After phase 3 you already have a complete backtest library. |
| Two libraries do the same job, this one and afts3 | Decision 2 in section 1 |
| Upstream fixes are missed | The monthly report. The module map says who owns what. |
| SQLite is new in a sensitive place | The same tests run against the in-memory and the SQLite version |

## 9. How we work

- **Branches.** All work is on the new branch `feature-library-refactor`, in its own folder, `.claude/worktrees/feature-library-refactor`. The main folder stays on `develop`, because afts3 checks that commit and aast reads its price files. aast gets its own new branch.
- **Your repository's rules.** `AGENTS.md` forbids AI agents to push, merge, or open pull requests here. I commit on the new branch. Pushing is your step.
- **Licence.** pysystemtrade is GPL-3.0, so this library is too. This matters if you share your trading system with others, not if you only use it yourself.
- **My own calls, which you can change:** the name `systrade`, pandas 3.1 or newer, Python 3.12 or newer, pydantic for checked settings (afts3 uses it too), and normal Python class names in *new* code although `AGENTS.md` prefers `mixedCase`.
- **Installing.** aast uses the library from the folder on your disk. This repository's history is 931 MB, so if you want to install from GitHub later, a small new repository is better.

## 10. How I measured this

- **Imports and layers:** I read the syntax tree of all 589 Python files and checked "no circles between files" with two different methods. The proposed layout was checked against the same 2,689 imports.
- **Tests:** the complete configured suite including the slow tests, on pandas 2.3.3 with Python 3.12 and on pandas 3.1.2 with Python 3.15, in a separate copy.
- **Upstream:** a fresh copy of upstream. A commit counts as a real change if the code still differs after removing imports, comments, docstrings and type hints.
- **Merge test:** a text comparison of each kept file between November 2025 and now. No merge was run on any branch.

**Not checked.** I did not connect to IB or to a MongoDB server, and I did not run the daily jobs. "Redesigned" means that a module uses `dataBlob`, global settings, MongoDB, IB or keyboard input. The real line counts will differ somewhat.
