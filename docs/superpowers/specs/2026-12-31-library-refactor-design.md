# Turning pysystemtrade into a library: architecture and plan

Status: **decided on 2026-12-31. Nothing is built yet.**
Next step: the [development plan for milestone 1](../plans/2026-12-31-systrade-research-library.md), for a separate coding session.
Based on `develop` at `e70f2c88`, which has everything upstream has today.
Companion file: [module map](2026-12-31-library-refactor-module-map.csv), which says for each of the 474 modules where it goes and when.

## 1. The short version

**Goal.** One installable Python package with the building blocks of a systematic trading system: formulas, a backtest engine, and later order handling. It is **generic**. Different trading systems use it, and it knows none of them. A system such as `aast` or `afts3` adapts to the library, never the other way round.

**What was decided**

| Question | Decision | Section |
|---|---|---|
| How do we refactor? | Move the files into clean layers with a script, without changing a formula. Then redesign what is tied to databases, global settings and menus. | 3, 4 |
| How much stays? | 344 of 474 modules. A script moves 225 of them, and the other 119 also need work by hand. The other 130 go. | 4.6 |
| Where does live state go? | SQLite. MongoDB goes. I tested DuckDB, and it does not fit this job. | 4.4 |
| What about the CSV files? | Parquet replaces them. Five small tables that people edit by hand stay as text. | 4.4 |
| Menus, process manager, dashboard, email? | They go. | 4.6 |
| Do we still sync with upstream? | We follow it, but do not merge it. A script lists its real fixes, and we port them. Last year that would have been 39 commits. | 5 |
| Who uses it first? | `aast`. It has no trading system today, so we add a small one. | 6 |
| In what order? | Three milestones: research library, live half, Interactive Brokers (IB) and reports. | 7 |

**The riskiest part already works.** I ran the move once in a throwaway copy. The moved code gives the same results as today's code to 14 digits, in four backtests and in the building of futures prices. It does so on the new pandas (3.1) and on Python 3.12 and 3.15. aast's own chapter 14 backtest can be rebuilt from the library's functions, and no daily return differs by more than 0.0000000000000003.

**One warning about today's code.** With the standard install, every delete in MongoDB fails, because `sysdata/mongodb/mongo_generic.py` calls a function that PyMongo 4 no longer has. This affects removing orders, undoing failed orders and closing IB connections. The library will not contain this code. It still matters if you trade with `develop`.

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
| Everything comes along | A backtest on CSV files loads 154 internal modules plus the IB client, the MongoDB driver and PyArrow, and takes 5 to 8 seconds to import. With IB and MongoDB blocked, the results are the same, so it does not need them. About 3 of those seconds are one statistics package that a single function uses. |
| Importing has side effects | It switches your whole program's logging to DEBUG and prints a line. 107 functions create a logger in their default arguments. |
| Hidden settings | 17 places read one global settings file. A backtest also fills gaps in its settings from your *private live* settings, without telling you. A misspelled setting is accepted silently. |
| `dataBlob` works by class name | It cuts up class names such as `mongoFuturesContractData` to decide what to connect to. Nothing shows which data a function needs. |
| It takes over package names | Installing it adds 16 top-level packages, including `data`, `docs`, `examples` and `private`. They can clash with your own. |
| It blocks modern projects | It requires `pandas<3`. `aast` requires `pandas>=3.1.2`, so the two cannot be installed together. |
| Decisions are mixed with questions | The logic for rolls and position limits sits inside menu scripts that wait for keyboard input. |
| Hand-made undo code | MongoDB saves each order separately, so five files contain code to undo half-saved orders. That code depends on deletes, which are broken now. |

**Tests.** The suite has 146 tests: 113 pass, and 33 are skipped or expected to fail, all of them about file paths. Upstream has also switched off its older tests of accounting, portfolio weights, raw data and combined forecasts. They are not even counted. On pandas 3.1 with Python 3.15, 111 pass and 2 fail, both because of one line in `sysquant/returns.py`. Two more breaks have no test: on pandas 3, `length_in_months` of an account curve and the whole order simulator crash. The example backtest gives the same Sharpe ratio (0.478155204391) and the same final positions on both versions.

## 3. Three ways to do it

| | A. Wrap it | **B. Move, then redesign (chosen)** | C. Write it new |
|---|---|---|---|
| Idea | Keep upstream's code as it is and put a small, clean interface on top | Move files into clean layers by script, then redesign the parts tied to databases, settings and menus | Write a new library and use pysystemtrade as the reference |
| You get | Something usable quickly | A real library with the formulas you already trust | The cleanest code |
| Upstream | Sync as today | Port fixes, partly by script | Read upstream and rewrite each fix |
| Main cost | Nothing is removed and the architecture stays | About 23,000 lines need work by hand, mostly in the live half | You lose code hardened by years of live use |

## 4. Proposed architecture

### 4.1 Layers

`systrade` is a working name. It is easy to change until the coding starts.

```
 your trading system: aast, afts3 or any other, using any layer directly
 ──────────────────────────────────────────────────────────────────────────────────
 7  jobs       daily steps as functions          reports   P&L, risk, slippage, position checks
 6  live       positions, limits, rolls, order flow, execution algorithms
 5  backtest   System, its stages, accounting    brokers   interface, SimBroker, IB
 4  storage    interfaces, with memory, Parquet and SQLite versions
 3  rules      trading rules as functions        config    checked settings
 2  quant      volatility, sizing, weights       futures   roll calendars, stitched prices
 1  domain     instruments, contracts, orders, positions, limits
 0  core       dates, pandas helpers, errors
```

**One rule holds it together:** a package may import only from the rows below it. A test checks this on every change. I checked the layout against the real imports. Moving the files alone reduces the wrong-way imports **from 125 to 4**, and those four are easy to remove.

| Milestone | What it brings | Lines | Of which by hand | Run by tests today |
|---|---|---:|---:|---:|
| 1. Research library | Rows 0 to 5 without brokers | 34,661 | 3,438 | 60% |
| 2. Live half | `live`, `jobs`, live state, broker interface | 23,367 | 13,117 | 17% |
| 3. IB and reports | `brokers/ib`, `reports` | 11,791 | 6,770 | 8% |

The new package starts empty. A script pulls modules into it from a fixed commit, one milestone at a time. So `dataBlob`, MongoDB and the menus never enter it.

### 4.2 What makes it generic

| You bring | What the library accepts |
|---|---|
| Prices | Any pandas Series in memory, or a folder of Parquet files |
| Something to trade | Shares, crypto or futures. An `Instrument` holds the currency, the value of one point and the costs. Contracts and rolls are extras for futures. |
| Trading rules | Any Python function that returns a Series, passed directly or named in a settings file |
| Your own engine | Then skip ours. Use only the formulas, or later only the live half, which takes targets from any system. |
| A broker | Any class that follows the broker interface |
| Schedule, screens, alerts | These stay yours. The library starts nothing by itself. |

Three rules keep it that way:

1. Nothing in the library names or assumes a system that uses it. If one system needs something special, it becomes a general option or stays in that system.
2. The tests always run two unlike systems: shares from memory with a home-made rule, and futures from Parquet with the built-in rules.
3. The README lists the public names. Only these are promised to stay stable.

### 4.3 What changes

| # | Today | Library | Why |
|---|---|---|---|
| 1 | 16 top-level packages | One package, `systrade`. IB and plotting are optional extras. | Installs next to anything |
| 2 | Formulas inside stage methods that need a `System` | Plain functions in `quant`. The stages stay, and tests prove that both give the same numbers. | You can size a position without a `System` |
| 3 | `dataBlob`, found by class name | Each function receives what it reads from: prices, instrument catalogue, live state, broker | You see what a function needs, and tests can use in-memory versions |
| 4 | One settings object that accepts anything | Unknown names are errors, with a suggestion. The file of defaults defines which names and types exist, so no new package is needed. No private settings file. | Mistakes show up at once |
| 5 | A name with dots can be a file, and a relative path starts at the code | Paths are normal paths. A missing price folder is an error. | Today a wrong folder is silently created and reported as "no data" |
| 6 | Targets reach the order flow only through a class that `run_systems` starts | One small record between strategy and execution: `OptimalPosition` (instrument, lower and upper position, reference price and contract, time) | Any system can send targets |
| 7 | Live state in MongoDB and Parquet | One SQLite file. An order and its child orders are saved in one step. | No server, and the hand-made undo code disappears |
| 8 | A broker interface, but IB is its only version | The same interface with a second version, `SimBroker`, for tests and replays | The live half can be tested without an account |
| 9 | Decisions inside menus | Functions that return a decision, and separate functions that carry it out | Testable, and your system chooses who confirms |
| 10 | Importing changes logging, prints and shows progress bars | Standard Python logging, and nothing else | Behaves like a normal library |

### 4.4 Data: Parquet, SQLite and DuckDB

| Data | Today | Library | Why |
|---|---|---|---|
| Prices, 516 files | CSV | Parquet | I converted all of them. The size falls from 684 to 182 MB, and reading is 9 times faster. The converted prices equal the text in the CSV files exactly (29 million numbers checked). Today's code reads some of them slightly wrong, from the 13th digit on. |
| Roll calendars, 276 files | CSV | Parquet | One format for everything that a program writes |
| Orders, positions, limits, roll status | MongoDB and Parquet | SQLite | See below |
| Instrument list, roll rules, costs, and two IB symbol tables | CSV | **Text, as today** | People edit these five by hand. Git can then show what changed, and upstream's yearly corrections stay easy to copy. They are small (the first three have 1,700 rows), so Parquet would not make them faster. |

**SQLite or DuckDB for live state?** I tested both on this computer:

| Test | SQLite | DuckDB |
|---|---|---|
| The trading loop has the file open, and a second program wants to **read** | Works | Refused: "Could not set lock on file" |
| A second program wants to **write**, for example "pause trading" | Works | Refused |
| Save one order with two child orders, safely on disk | 4.0 ms | 10.6 ms |

DuckDB is newer and very good at analysing large tables. Live trading needs the opposite: many tiny, safe writes while other programs look. That is what SQLite is made for, and it comes with Python.

You can still use DuckDB. It reads the Parquet price files directly: one query over all 252 markets took 1 second. This needs no change in the library, so DuckDB is a tool for your own analysis and not part of the package.

**Where the data lives.** The repository keeps about 8 MB of sample prices for the tests. The full price history belongs in a folder of your choice, outside git. One command builds it from the CSV files on `develop`: 792 files in 14 seconds.

### 4.5 What using it looks like

```python
# 1. Only the formulas, on any price Series
vol = mixed_vol_calc(price.diff())
forecast = scale_and_cap(ewmac(price, vol, Lfast=16, Lslow=64), scalar=3.75)
average = average_position(vol, capital=100_000, risk_target=0.20, value_per_point=5)
contracts = position_from_forecast(forecast, average)
profit_and_loss(price, contracts, capital=100_000, value_per_point=5).sharpe()

# 2. The whole engine, on your own data and rules
data = MemoryData({"AAA": price_a, "BBB": price_b}, instruments={"AAA": Instrument(currency="USD")})
system = standard_system(data, "my_strategy.yaml")
system.accounts.portfolio().sharpe()

# 3. Futures from a Parquet folder
system = standard_system(futures_data("~/prices"), "my_strategy.yaml")
```

The live half comes in milestone 2. This is a sketch:

```python
jobs.store_targets(state, "my_strategy", targets)      # targets from any system
jobs.create_orders(state, "my_strategy")
OrderFlow(state, broker=SimBroker()).run_once()
```

### 4.6 What stays and what goes

**Stays:** trading rules, volatility, correlation and weight estimation, `System` and its stages, accounting, the order simulator, dynamic optimisation, static instrument selection, the tool that saves estimated weights as fixed settings, roll calendars and price stitching, price cleaning, roll decisions, capital, position and trade limits, overrides, the order flow and its algorithms, the IB connection, the daily jobs, and the P&L, risk, slippage and reconciliation reports as tables.

**Goes:** 130 modules with 20,099 lines.

| What | Lines | What replaces it |
|---|---:|---|
| Interactive menus and prompts | 4,587 | The calculations inside them become functions. The menus are not replaced. |
| Process manager, monitor, web dashboard | 3,126 | Your own scheduler calls `jobs`. The order flow keeps a go, pause and stop switch, because that is a safety feature. |
| Arctic, MongoDB code, CSV copies of live state, backups | 2,499 | SQLite and Parquet. A backup is a copy of the files. |
| One-off data scripts | 2,187 | The five scripts that build a price history become jobs. One new command converts CSV prices to Parquet. |
| Report delivery as PDF and email, and the strategy detail report | 1,943 | Reports return tables |
| A live "scalper" script, samples, the author's own system settings | 1,783 | Nothing |
| An optimiser that nothing uses (`full_handcrafting.py`), a test helper | 1,555 | Nothing |
| `dataBlob` and the classes around it, private settings, saved backtest files | 1,449 | Functions receive their data directly. A job can save a backtest's results as Parquet. |
| Own logging system and email | 970 | Python's `logging` |

Also gone from the new branch: 737 MB of price files, upstream's `docs/`, `examples/` and the Linux scripts. Everything is still on `develop`, and aast's `make_data.py` keeps reading the prices from there.

### 4.7 What we do not do

- No new trading ideas and no changed formulas. If a result changes, that is a bug.
- No renaming inside moved code. It keeps upstream's names, so that upstream's fixes still fit.
- Nothing that serves only one trading system.
- No live account at any point.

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
| Merge | Conflicts in 64 files, even if we had only *moved* files and redesigned nothing. Another 66 files changed upstream that we had deleted. |
| Port commit by commit | Of the 56 real changes, 17 are in parts we drop. That leaves 39: 13 can be applied by script, and 26 touch a module that we also changed by hand. |

So the cost is about three commits a month, instead of a large and risky merge.

**How it works**

1. Your `develop` stays an exact copy of upstream. You update it as you do now, with "Sync fork".
2. The script that pulls modules into the new layout can pull the same module from a newer commit. The difference is the patch, already with the new names.
3. The same script lists new upstream commits that change behaviour in modules we kept, and says which need work by hand.
4. Each fix becomes a normal commit that names the upstream commit it came from.
5. The recorded results are made again from the newer upstream, to confirm that both still agree.

Doing this once a month is enough, and always before you trade with it. If a year passes in which you used nothing from it, stop.

## 6. Trying it out in aast

**What aast is.** Two books, 54 notebooks and a 254-line toolkit. Its own plan excludes live prices, brokers and trading bots. There is nothing yet to plug the library into, so we add a small trading system.

**What we add.** A new branch in aast with one new folder, `system/`, that has its own `pyproject.toml`. The books and notebooks do not change and need nothing new. The system trades the strategy of chapter 14, *continuous trading*, because pysystemtrade works the same way. The trailing stops of chapters 7 to 13 have no counterpart in pysystemtrade's backtest engine and stay in aast.

**What it proves**

| Check | Result of the trial run |
|---|---|
| Both can share one environment | Yes. The trial run used aast's own Python (3.15) and pandas (3.1.2). |
| Same formulas, same numbers | aast's diversification multiplier and volatility are identical, and its method two equals the breakout rule to 12 decimals |
| aast's chapter 14 backtest, rebuilt from the library's functions | Every daily return is equal to 15 decimals |
| The same strategy through the whole engine | The daily returns move together (correlation 0.9994). The engine keeps its capital fixed, and aast lets it grow. |
| Costs | 2.12% a year in aast, 2.20% in the library, for the same reason |
| **Replay:** history fed day by day through the live half with `SimBroker` ends with the same positions and P&L as the backtest | Milestone 2. This is the most important test of the project. |

**What it cannot prove:** contract rolls and IB. Rolls are tested in the library, with the contract prices that upstream ships for its tests. IB needs a paper account, and only you should connect it.

## 7. Plan

"Same results" means equal to the recorded ones to within rounding (1e-9).

| Milestone | Phase | What happens | Finished when |
|---|---|---|---|
| **1. Research library** | 0. Record | Save what the unchanged code calculates today: four backtests and the building of futures prices | A second run gives the same |
| | 1. Move | Pull 162 modules into the new layout, make them run on pandas 3 and Python 3.12 to 3.15, add the import rule as a test, add the upstream report | Same results. Importing it loads no IB and no database, and changes nothing in your program. |
| | 2. Make it generic | Parquet and the converter, prices from memory, checked settings, formulas as functions, README with the public names | Same results. A backtest runs on a plain pandas Series with a home-made rule. |
| | 3. aast, part one | New branch in aast, `system/` with a backtest | The number checks in section 6 are tests, and they pass |
| **2. Live half** | 4. Live half | First record how today's order flow behaves, with a fake broker and in-memory storage. Then pull and redesign it: SQLite, `SimBroker`, limits, capital, rolls, daily jobs. | The recorded order-flow tests pass on the new code |
| | 5. aast, part two | Replay history through the live half | Positions and P&L equal the backtest |
| **3. IB and reports** | 6. IB and reports | The IB version of the broker interface, and the reports as tables | Tests with recorded IB answers pass. The paper account is your step. |

Each milestone gets its own development plan, written when the one before it is finished. [The plan for milestone 1](../plans/2026-12-31-systrade-research-library.md) is ready. You can stop after any milestone: after the first one you have a complete backtest library.

## 8. Risks

| Risk | What we do about it |
|---|---|
| The live half changes behaviour without anyone noticing, because it has almost no tests | Milestone 2 starts by recording how it behaves today. No live code moves before that. |
| Numbers drift | Every step is compared with results recorded from the unchanged code |
| pandas 3 breaks code that no test covers | The trial run found one such case, the order simulator. It is now one of the recorded backtests. |
| "Generic" slowly turns into "made for one system" | The three rules in section 4.2 |
| Upstream fixes are missed | The monthly report |
| SQLite is new in a sensitive place | The same tests run against the in-memory and the SQLite version |

## 9. How we work

- **Branches.** All work is on the new branch `feature-library-refactor`, in its own folder, `systrade`, next to `pysystemtrade`. The folder `pysystemtrade` itself does not change, because other projects read from it. aast gets its own new branch. The development plan has the commands for a new computer.
- **Agents.** Independent tasks run in parallel, each in its own working copy. `opus` takes the difficult tasks, `sonnet` and `haiku` the easier ones, and every task is reviewed by another agent. The development plan says which task gets which model.
- **Your repository's rules.** `AGENTS.md` forbids AI agents to push, merge, or open pull requests here. Agents commit on the new branch. They push only when you ask for it.
- **Licence.** pysystemtrade is GPL-3.0, so this library is too. This matters if you share your trading system with others, not if you only use it yourself.
- **My own calls, which you can change:** the name `systrade`, pandas 3.1 or newer, Python 3.12 or newer, text for the five small tables, and normal Python class names in *new* code although `AGENTS.md` prefers `mixedCase`.
- **Installing.** aast uses the library from the folder on your disk. This repository's history is 931 MB, so if you want to install from GitHub later, a small new repository is better.

## 10. How I measured this

- **Imports and layers:** I read the syntax tree of all 589 Python files and checked "no circles between files" with two different methods. The proposed layout was checked against the same 2,689 imports.
- **Tests:** the complete configured suite including the slow tests, on pandas 2.3.3 with Python 3.12 and on pandas 3.1.2 with Python 3.15, in a separate copy.
- **Upstream:** a fresh copy of upstream. A commit counts as a real change if the code still differs after removing imports, comments, docstrings and type hints.
- **Merge test:** a text comparison of each kept file between November 2025 and now. No merge was run on any branch.
- **Trial run:** phases 0 and 1 and prototypes of the new functions, in a throwaway copy. Nothing of it is on the branch.

**Not checked.** I did not connect to IB or to a MongoDB server, and I did not run the daily jobs. The numbers for milestones 2 and 3 come from a search for `dataBlob`, global settings, MongoDB, IB and keyboard input, so they will differ somewhat.
