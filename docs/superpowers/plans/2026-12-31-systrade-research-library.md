# systrade Research Library Implementation Plan (Milestone 1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan, with the changes in the section "Wave plan": the owner wants independent tasks done in parallel, by models that fit the difficulty. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `systrade`, a generic Python library with pysystemtrade's formulas, backtest engine and futures price building, and use it for the first time in `aast`.

**Architecture:** A script pulls 162 modules from commit `e70f2c88` into a new, layered package and rewrites their names. Results recorded from the unchanged code prove that nothing changed. Then come the parts that make the library generic: Parquet and in-memory data, checked settings, and formulas as plain functions.

**Tech Stack:** Python 3.12 to 3.15, pandas 3.1, NumPy, SciPy, statsmodels, PyArrow, PyYAML; uv, pytest with pytest-xdist, ruff.

**Spec:** `docs/superpowers/specs/2026-12-31-library-refactor-design.md` (this plan covers phases 0 to 3)

## Before you start

**Folders.** Three folders side by side. `<projects>` is any folder on your computer.

| Folder | What it is |
|---|---|
| `<projects>/pysystemtrade` | Your fork, on any branch. Nothing in it changes. |
| `<projects>/systrade` | The library: a second working folder of the same repository, on the branch `feature-library-refactor` |
| `<projects>/aast` | For tasks 13 and 14 |

Once per computer:

```bash
cd <projects>
git clone git@github.com:septem9907/pysystemtrade.git     # about 1 GB; skip it if the folder exists
git clone git@github.com:septem9907/aast.git              # skip it if the folder exists
git -C pysystemtrade fetch origin
git -C pysystemtrade worktree add ../systrade feature-library-refactor
```

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12 and 3.15 by itself.

**Start.** Open a session in `<projects>/systrade` with the model `opus`, give it access to `<projects>/aast`, and say:

> Implement docs/superpowers/plans/2026-12-31-systrade-research-library.md. Follow its wave plan and use subagents as it says.

**Paths** in this plan start in the library folder, or in the working copy that you were given for your task. `$T` stands for one scratch folder outside the repositories. It is the same for all agents, because task 7 uses files that task 1 puts there.

**This plan was tried.** The planning session ran tasks 1 to 4 completely, and prototypes of tasks 6 to 13, in a throwaway copy on Linux (x86-64). A number marked *measured* comes from there. If you get a different one, stop and find out why. On another kind of computer only the last digits may differ. What counts is that the new code equals the results recorded in task 1 on the *same* computer.

## Global Constraints

- Never switch the branch of the folder `pysystemtrade`, and never restore, stash or clean it. Other projects read from it.
- Change only the files in your task's list. If another file has to change, say so in your report and do not change it.
- `AGENTS.md`: never run a merge command, never open or change a pull request, never push. Commit only. The owner pushes, or asks for it in that session.
- The source of all moved code is commit `e70f2c88`.
- Python `>=3.12`. The tests must pass on 3.12 and 3.15.
- Dependencies, exactly: `pandas>=3.1,<4`, `numpy>=2`, `scipy>=1.17,<2`, `statsmodels>=0.15,<0.16`, `pyarrow>=25`, `pyyaml>=6,<7`. No MongoDB, no IB, no DuckDB, no pydantic.
- No formula changes. Every recorded result is reproduced with `rtol=1e-9, atol=1e-9`.
- Moved code keeps upstream's names and changes only where this plan says so. New code uses `CapWords` classes, `snake_case` functions, and type hints on everything public.
- A package imports only from packages with a lower rank: `core` 0, `domain` 1, `quant` 2, `futures` 2, `rules` 3, `config` 3, `storage` 4, `brokers` 5, `backtest` 5, `live` 6, `jobs` 7, `reports` 7. Two different packages with the same rank do not import each other.
- The library is generic. Nothing under `src/` names or assumes a system that uses it.
- The only CSV files in the package are the three small tables in `storage/catalogue/`. Prices are Parquet.
- Never edit a file in `tests/recorded/` by hand.
- Line length 88, `ruff format`, and `ruff check` with `F401` and `F403`.
- Run tests with `uv run pytest -n auto`, or with `-n 4` while other agents are working. The folders under `tests/` have no `__init__.py`. Since Python 3.14, worker processes start fresh, so any script that uses them needs `if __name__ == "__main__":`.

## Review Focus

Inputs that the spec implies and that a user will meet, most likely first. Each has a test in the task named.

1. Prices with the newest date first, with a time zone, or with text as dates: sorted silently, or refused with a message that names the instrument and the problem. Today the first one says "No adjusted daily prices". (Task 10)
2. An instrument in another currency without FX prices: an error that names the missing pair, not `KeyError`. (Task 10)
3. A misspelled setting inside a block, such as `volatility_calculation: {dayz: 35}`: an error with a suggestion. (Task 8)
4. A price folder that does not exist: `FileNotFoundError` with the full path. Today an empty folder is created silently. (Task 6)
5. Converting CSV files into a folder that already holds older ones: the same names are replaced and the others stay. (Task 7)

## File map

```
pyproject.toml  uv.lock  README.md  AGENTS.md  LICENSE
tools/series.py            which results are recorded (used by both sides)
tools/record.py            records them from the unchanged code
tools/port.py              pulls modules, reports upstream's changes
tools/module_map.csv       where each old module goes
src/systrade/
  core/  domain/  quant/  futures/  rules/  config/  storage/  backtest/      moved by the script
  core/log.py                              new: loggers without configuration
  config/settings.py                       new: checked settings
  storage/import_csv.py                    new: CSV prices to Parquet
  storage/parquet/parquet_roll_calendars.py  new
  quant/sizing.py  forecasts.py  buffers.py  diversification.py              new: formulas
  backtest/data/sources.py                 new: futures prices from a folder
  backtest/data/memory.py                  new: any prices from memory
  backtest/build.py                        new: ready-made systems
  backtest/accounts/from_positions.py      new: P&L of any positions
tests/data/  tests/recorded/  tests/...
```

## Wave plan (only for the coordinating session)

The owner wants independent tasks done in parallel by subagents: `opus` for the difficult tasks, `sonnet` and `haiku` for the easier ones. The session itself runs on `opus`. It coordinates and writes no code.

Use superpowers:subagent-driven-development with **one change**. That skill says "Never dispatch multiple implementation subagents in parallel (conflicts)". Inside a wave it is allowed here, because the tasks of a wave share no file, and each task gets its own working copy. Everything else in the skill stays: briefs, reports, a review after every task, the ledger, the final review.

| Wave | Task | Needs | Implementer | Reviewer | Why this model |
|---:|---|---|---|---|---|
| 1 | 1 Record the results | | `sonnet` | `sonnet` | Exact instructions and known results |
| 1 | 2 Pull the modules | | `opus` | `opus` | Everything else builds on it |
| 2 | 3 Stand on its own | 2 | `sonnet` | `sonnet` | An exact list of edits |
| 2 | 5 Follow upstream | 2 | `sonnet` | `sonnet` | Clear rules, exact expected counts |
| 3 | 4 Same results | 1, 3 | `opus` | `opus` | If a number differs, someone has to find out why |
| 3 | 6 Normal paths | 3 | `haiku` | `sonnet` | Small, and the tests are written out |
| 3 | 7 CSV to Parquet | 3 | `sonnet` | `sonnet` | Clear table, measured results |
| 4 | 8 Checked settings | 4 | `opus` | `opus` | Many rules that have to fit together |
| 4 | 9 Formulas | 4 | `sonnet` | `sonnet` | Formulas and results are given |
| 5 | 10 Any market, any rule | 8 | `opus` | `opus` | The heart of the generic library |
| 6 | 11 Public names | 6, 7, 9, 10 | `haiku` | `sonnet` | Mechanical |
| 7 | 12 README, agent guide, checks | 5, 11 | `sonnet` | `sonnet` | Mostly writing |
| 7 | 13 aast: the numbers | 11 | `opus` | `opus` | Compares two code bases |
| 8 | 14 aast: the system | 13 | `sonnet` | `sonnet` | Small, uses finished parts |

The final review of the whole branch runs on `opus`.

**How to run a wave**

1. The library folder is clean and, from wave 2 on, all tests pass. Note the commit: `BASE=$(git rev-parse HEAD)`.
2. Make one working copy for each task of the wave, for example for task 6:

   ```bash
   git worktree add -b task-06 .worktrees/task-06 $BASE
   (cd .worktrees/task-06 && uv sync)      # not in wave 1, where the new pyproject.toml does not exist yet
   ```

   Make them yourself, as shown. The worktree option of the agent tool may start from another branch.
3. Start all implementers of the wave in one message, each with its `model`, its brief, the path of `$T`, and its working copy as the only repository folder that it may change. They commit on their own branch.
4. When an implementer reports, make the review package from `$BASE` to its branch and start its reviewer. Reviews may run at the same time too. Fixes go back to the same implementer, in the same working copy.
5. When every task of the wave is approved, bring them into the library folder in the order of their numbers: `git cherry-pick $BASE..task-06`. Do not use `git merge`, because `AGENTS.md` forbids it. A conflict means that a task changed a file outside its list. Stop and find out which one.
6. Run `uv sync` and `uv run pytest -n auto` in the library folder. When all tests pass, note the wave in the ledger and clean up: `git worktree remove .worktrees/task-06 && git branch -D task-06`.

**Exceptions**

- A wave with one task needs no working copy. The implementer works in the library folder.
- Tasks 13 and 14 commit directly on aast's new branch.
- If a `haiku` or `sonnet` implementer is blocked, or its review fails twice, give the task and the report to the next stronger model.
- Wave 1 needs about 3 GB of disk space, because the old price files are still there.
- Without subagents, do the tasks in the order of their numbers.

---

### Task 1: Record what the unchanged code calculates

**Files:**
- Create: `tools/series.py`, `tools/record.py`
- Create (written by the script): `tests/recorded/` (11 files, 6.5 MB), `tests/data/prices/`, `tests/data/contracts/` (together 8 MB)

**Interfaces:**
- Produces: `series(system, case: str) -> dict[str, pd.Series]` and `curve(system, case: str)` in `tools/series.py`. They import only pandas, so they work with the old and the new code.
- Produces: `tests/recorded/<case>.parquet` with the columns `name` (category), `date` (`datetime64[us]`) and `value` (`float64`), and `tests/recorded/<case>.json` with `case`, `instruments`, `series`, `rows`, `sharpe`.
- Produces: `tests/recorded/futures_roll_calendar.parquet`, `futures_multiple.parquet`, `futures_adjusted.parquet`.

- [ ] **Step 1: Make the old environment**

```bash
mkdir -p $T/old && git archive e70f2c88 | tar -x -C $T/old
uv venv --python 3.12 $T/venv-old
(cd $T/old && uv pip install --python $T/venv-old/bin/python -e '.[parquet,dev]')
```

Expected: `pandas==2.3.3` is installed.

- [ ] **Step 2: Write `tools/series.py`**

`curve(system, case)` is `system.accounts.optimised_portfolio()` for `dynamic`, otherwise `system.accounts.portfolio()`. `series` returns these, for each instrument `i` of `system.get_instrument_list()`:

| Name | Value |
|---|---|
| `i/daily_vol` | `system.rawdata.daily_returns_volatility(i)` |
| `i/combined_forecast` | `system.combForecast.get_combined_forecast(i)` |
| `i/subsystem_position` | `system.positionSize.get_subsystem_position(i)` |
| `i/notional_position` | `system.portfolio.get_notional_position(i)` |
| `i/buffered_position`, not for `dynamic` | `system.accounts.get_buffered_position(i)` |
| `i/pandl`, not for `dynamic` | `system.accounts.pandl_for_instrument(i).as_ts` |
| `i/optimised_position`, only for `dynamic` | `system.optimisedPositions.get_optimised_position_df()[i]` |
| `portfolio/pandl`, `portfolio/gross`, `portfolio/costs` | `as_ts` of the curve, of `curve.gross` and of `curve.costs` |

Every series is returned as `float64` with a `datetime64[us]` index.

- [ ] **Step 3: Write `tools/record.py`**

Usage: `python tools/record.py CASE OUTPUT_FOLDER`, with `$T/old` as the current folder. It adds the current folder to `sys.path`. Before any other import it runs `import syslogging; syslogging.logging_configured = True; logging.disable(logging.CRITICAL)`, or thousands of debug lines appear.

| Case | How the system is made |
|---|---|
| `ch15_fixed` | `systems.provided.futures_chapter15.basesystem.futures_system()` |
| `ch15_estimated` | `systems.provided.futures_chapter15.estimatedsystem.futures_system()` |
| `order_simulator` | `systems.provided.example.daily_with_order_simulation.futures_system(sim_data=csvFuturesSimData())`. Without `sim_data` it tries to create `/home/me`. |
| `dynamic` | `System([Risk(), accountForOptimisedStage(), optimisedPositions(), Portfolios(), PositionSizing(), RawData(), ForecastCombine(), ForecastScaleCap(), Rules()], csvFuturesSimData(), Config(["systems.provided.futures_chapter15.futuresconfig.yaml", {"start_date": "2023-07-01"}]))`. Keep the start date: the optimiser works day by day and needs about a day for the full history. |
| `futures` | `prices = csvFuturesContractPriceData(datapath="sysinit.futures.tests.price", config=csv_config).get_merged_prices_for_instrument("AUD")`, with `csv_config` from `sysinit/futures/tests/test_sysinit_futures.py`. Then `final = prices.final_prices()`, `calendar = rollCalendar.create_from_prices(final, csvRollParametersData().get_roll_parameters("AUD"))`, `multiple = futuresMultiplePrices.create_from_raw_data(calendar, final)`, `adjusted = futuresAdjustedPrices.stitch_multiple_prices(multiple)`. Save the last three. Write the contract prices to `../data/contracts` next to the output folder, with `parquetFuturesContractPriceData.write_merged_prices_for_contract_object`. |
| `prices` | Copy adjusted and multiple prices of `SOFR`, `US10`, `EUROSTX`, `V2X`, `MXP`, `CORN`, `SP500_micro`, and all 12 FX pairs, from upstream's CSV classes to its Parquet classes, into `../data/prices`. |

- [ ] **Step 4: Record all six cases at the same time**

Run each case as a process of its own from `$T/old`, for example `$T/venv-old/bin/python <worktree>/tools/record.py ch15_fixed <worktree>/tests/recorded`.

Expected (*measured*):

| Case | Series | Rows | Sharpe ratio | Time |
|---|---:|---:|---:|---:|
| `ch15_fixed` | 39 | 326,509 | 0.478155204391 | 41 s |
| `ch15_estimated` | 39 | 326,502 | 0.542281000461 | 110 s |
| `order_simulator` | 15 | 162,652 | 0.384088118358 | 20 s |
| `dynamic` | 33 | 6,386 | 1.647921679742 | 20 s |
| `futures` | calendar 6 rows, multiple 316, adjusted 316 | | | seconds |

- [ ] **Step 5: Record again into `$T/again` and compare**

Compare every Parquet file of the two runs with `pandas.testing.assert_frame_equal(a, b, check_exact=True)`.
Expected: no difference.

- [ ] **Step 6: Commit**

```bash
git add tools/series.py tools/record.py tests/recorded tests/data
git commit -m "Record the results of the unchanged code"
```

---

### Task 2: Pull the modules into the new layout

**Files:**
- Create: `tools/port.py`, `tests/tools/test_port.py`, `src/systrade/**`, `tests/data/settings/order_simulator.yaml`, `tests/data/settings/simplesystemconfig.yaml`
- Move: `docs/superpowers/specs/2026-12-31-library-refactor-module-map.csv` to `tools/module_map.csv`, and correct the link in the spec
- Replace: `pyproject.toml`, `README.md` (one sentence for now, task 12 writes it)
- Delete: the old tree (step 6)

**Interfaces:**
- Produces in `tools/port.py`:
  - `class Row(NamedTuple)`: `old_module: str`, `lines: int`, `phase: str`, `action: str` (`move`, `adapt` or `drop`), `new_module: str`
  - `read_map(path: Path = MAP) -> list[Row]`
  - `new_names(rows: list[Row]) -> dict[str, str]`
  - `rewrite(text: str, names: dict[str, str]) -> str`
  - `pull(commit: str, phase: str, target: Path) -> list[Path]`
  - command: `uv run python tools/port.py pull --commit e70f2c88 --phase 1`

- [ ] **Step 1: Write the failing tests** in `tests/tools/test_port.py`

```python
NAMES = new_names(read_map())

@pytest.mark.parametrize(
    "old, new",
    [
        ("from sysdata.config.configdata import Config", "from systrade.config.configdata import Config"),
        ("import sysquant.estimators.vol", "import systrade.quant.estimators.vol"),
        ("systems.provided.rules.ewmac.ewmac", "systrade.rules.ewmac.ewmac"),
        ("func: syscore.capital.fixed_capital", "func: systrade.backtest.accounts.capital_multiplier.fixed_capital"),
        ('"systems.provided.futures_chapter15.futuresconfig.yaml"', '"systrade.backtest.prebuilt.futures_chapter15.futuresconfig.yaml"'),
        ('"data.futures.csvconfig"', '"systrade.storage.catalogue"'),
        ("from syslogging.logger import get_logger", "from systrade.core.log import get_logger"),
        ("from syslogging import STAGE_LOG_LABEL", "from systrade.core.log import STAGE_LOG_LABEL"),
        ("system.data.get_raw_price", "system.data.get_raw_price"),
        ("my_syscore.text", "my_syscore.text"),
    ],
)
def test_rewrite(old, new):
    assert rewrite(old, NAMES) == new

def test_every_module_has_its_own_new_name_or_goes():
    rows = [r for r in read_map() if not r.new_module.startswith("systrade.storage.import")]
    kept = [r.new_module for r in rows if r.action != "drop"]
    assert len(kept) == len(set(kept))
    assert all(r.new_module == "" for r in rows if r.action == "drop")
```

- [ ] **Step 2: Run them.** `uv run --no-project --with pytest pytest tests/tools -q`. Expected: FAIL, `tools/port.py` has no such functions.

- [ ] **Step 3: Implement `tools/port.py`**

`new_names` holds three kinds of names:
1. Every row with a `new_module`, except those that go to `systrade.storage.import_csv` or `systrade.storage.import_contract_csv`.
2. `syslogging` and `syslogging.logger` become `systrade.core.log`. `data.futures.csvconfig` becomes `systrade.storage.catalogue`.
3. Whole packages, because settings files name files by package. For each pair, remove equal last parts from both sides while both have more than one part. An old package that always leads to the same new package gets that name.

`rewrite` replaces the longest name first, and only whole names: `(?<![\w.])(...)(?!\w)`.

`pull` takes the rows of one phase, except those that become `systrade.core.log`. It reads each file with `git show <commit>:<path>` (a module may be a package's `__init__.py`), rewrites it, writes it, and adds empty `__init__.py` files. For phase 1 it also writes these six files. It ends with `ruff format`.

| From | To, under `src/systrade/` |
|---|---|
| `sysdata/config/defaults.yaml` | `config/defaults.yaml` |
| `systems/provided/futures_chapter15/futuresconfig.yaml` and `futuresestimateconfig.yaml` | `backtest/prebuilt/futures_chapter15/` |
| `data/futures/csvconfig/instrumentconfig.csv`, `rollconfig.csv`, `spreadcosts.csv` | `storage/catalogue/` |

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Replace `pyproject.toml`**

```toml
[build-system]
requires = ["uv_build>=0.14,<0.15"]
build-backend = "uv_build"

[project]
name = "systrade"
version = "0.1.0"
description = "Building blocks for systematic trading systems"
readme = "README.md"
requires-python = ">=3.12"
license = "GPL-3.0-only"
license-files = ["LICENSE"]
dependencies = [
    "pandas>=3.1,<4",
    "numpy>=2",
    "scipy>=1.17,<2",
    "statsmodels>=0.15,<0.16",
    "pyarrow>=25",
    "pyyaml>=6,<7",
]

[dependency-groups]
dev = ["pytest>=9,<10", "pytest-xdist", "ruff>=0.16,<0.17"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
addopts = "--import-mode=importlib"

[tool.ruff]
line-length = 88
target-version = "py312"

[tool.ruff.lint]
select = ["F401", "F403"]
```

- [ ] **Step 6: Remove the old tree.** `git rm -r -q` for: `.github`, `dashboard`, `data`, `examples`, `private`, every `sys*` folder, `systems`, everything in `docs` except `docs/superpowers`, `tests/conftest.py`, `tests/test_examples.py`, `tests/test_static.py`, `.coveragerc`, `.pre-commit-config.yaml`, `CHANGELOG.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `MANIFEST.in`, `requirements.txt`, `setup.py`. Keep `LICENSE`, `AGENTS.md` and `.gitignore`. The script reads from git, so it does not need these files.

- [ ] **Step 7: Pull.** `uv sync`, then `uv run python tools/port.py pull --commit e70f2c88 --phase 1`.
Expected (*measured*): 162 modules. Exactly one import still points to old code: `from sysdata.data_blob import dataBlob` in `backtest/data/futures_sim_data_with_data_blob.py`.

- [ ] **Step 8: Add the two settings files for tests.** Take `daily_with_order_simulation.yaml` (as `order_simulator.yaml`) and `simplesystemconfig.yaml` from `systems/provided/example/` at `e70f2c88`, and pass them through `rewrite`. In `simplesystemconfig.yaml`, also change `SP500` to `SP500_micro`.

- [ ] **Step 9: Commit** everything, with the message `Pull the research half of pysystemtrade into the new layout`.

---

### Task 3: Make the package stand on its own

**Files:**
- Create: `src/systrade/core/log.py`, `src/systrade/backtest/data/sources.py`, `tests/sample.py`, `tests/test_package.py`, `tests/test_layers.py`
- Modify: the files in the table of step 3

**Interfaces:**
- Produces: `get_logger(name: str = "", attributes: dict | None = None) -> DynamicAttributeLogger` in `systrade.core.log`
- Produces in `systrade.backtest.data.sources`: a frozen dataclass `FuturesSources` with the fields `db_futures_adjusted_prices`, `db_futures_multiple_prices`, `db_fx_prices`, `db_futures_instrument`, `db_roll_parameters`, `db_spread_cost` and `log`, and `futures_data(prices_folder: str | Path, catalogue_folder: str | Path | None = None) -> futuresSimData`
- Produces in `tests/sample.py`: `DATA: Path` (the folder `tests/data`) and `sample_data() -> futuresSimData`

- [ ] **Step 1: Write the failing tests**

`tests/test_package.py`: one test per module that imports it, and

```python
ENGINE = "systrade.backtest.prebuilt.futures_chapter15.basesystem"

def run(code: str) -> str:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout

def test_the_backtest_loads_no_heavy_library():
    loaded = run(f"import sys, {ENGINE}; print(*{{m.split('.')[0] for m in sys.modules}})").split()
    assert not {"ib_async", "pymongo", "duckdb", "matplotlib", "statsmodels"} & set(loaded)

def test_importing_changes_nothing_in_the_program():
    out = run(f"import logging, {ENGINE}; r = logging.getLogger(); print(r.level, len(r.handlers))")
    assert out == "30 0\n"      # nothing else was printed either

def test_the_library_knows_no_system_that_uses_it():
    assert not [p for p in SRC.rglob("*.py") if re.search(r"\b(aast|afts\d?)\b", p.read_text(), re.I)]
```

`tests/test_layers.py`: the ranks from the Global Constraints, `breaks_rule(package: str, imported: str) -> bool`, and

```python
def test_the_rule_itself():
    assert breaks_rule("storage", "backtest")
    assert breaks_rule("quant", "futures")
    assert not breaks_rule("backtest", "storage")
    assert not breaks_rule("quant", "quant")

def test_no_import_breaks_the_rule():
    assert violations(SRC) == []
```

- [ ] **Step 2: Run them.** Expected: FAIL, `systrade.core.log` does not exist.

- [ ] **Step 3: Make these edits** (all paths under `src/systrade/`)

| File | Edit |
|---|---|
| `__init__.py` | Only `logging.getLogger("systrade").addHandler(logging.NullHandler())` |
| `core/__init__.py` | `PYSYS_PROJECT_DIR = path.parent.parent.parent`. The package is one folder deeper than before. |
| `core/log.py`, new | The labels and `ALLOWED_LOG_ATTRIBUTES` from upstream's `syslogging/__init__.py`, the class `DynamicAttributeLogger` from `syslogging/adapter.py`, and `get_logger`, which wraps `logging.getLogger("systrade." + name)`, or `"systrade"` without a name. It never configures logging. |
| `core/progress.py` | Write to `sys.stderr`, and only if `sys.stderr.isatty()` |
| `config/configdata.py` | Remove private settings: the import, `private_filename`, `private_config_dict`, `private_config_filename` and the merge step in `fill_with_defaults`. `default_config()` starts from `Config()`. |
| `backtest/data/futures_sim_data_with_data_blob.py` | Use `FuturesSources` in place of `dataBlob` |
| `backtest/data/sources.py`, new | `FuturesSources` and `futures_data`, which combines the three Parquet price classes with the three catalogue readers. Import the readers inside the function. |
| `quant/returns.py` | Remove the import of `accountCurveGroup` and its two type hints. `quant` must not import `backtest`. |
| `quant/estimators/correlations.py` | Import `corr_nearest` inside `make_psd`. It costs 3 seconds at import. |
| `backtest/prebuilt/futures_chapter15/basesystem.py`, `estimatedsystem.py`, `backtest/prebuilt/basic/system.py` | `data` is a required argument. Remove the default CSV and database data, and the two functions in `basic/system.py` that only add them. |

- [ ] **Step 4: Run the tests.** Expected: PASS. *Measured:* about 630 imports checked, none breaks the rule.
- [ ] **Step 5: Commit**, with the message `Make the moved code independent of the old packages`.

---

### Task 4: Prove that the results are the same

**Files:**
- Create: `tests/test_recorded.py`, `tests/core/test_dateutils.py`, `tests/core/test_frequency.py`, `tests/core/test_pdutils.py`, `tests/quant/test_mean_estimator.py`, `tests/quant/test_returns.py`, `tests/quant/test_vol.py`, `tests/backtest/test_mp_optimise.py`, `tests/backtest/test_forecasts.py`, `tests/backtest/test_examples.py`
- Modify: `pyproject.toml`, `src/systrade/config/configdata.py` (one doctest), `src/systrade/backtest/accounts/order_simulator/pandl_order_simulator.py`, `src/systrade/backtest/accounts/pandl_calculators/pandl_calculation.py`, `src/systrade/quant/returns.py`

**Interfaces:**
- Consumes: `tools.series.series`, `tools.series.curve`, `tests.sample.sample_data`

- [ ] **Step 1: Write the failing test** in `tests/test_recorded.py`. `build(case)` makes the systems of task 1 from the new modules, with `sample_data()` and, for `order_simulator`, `tests/data/settings/order_simulator.yaml` and `AccountWithOrderSimulator`.

```python
SHARPE = {
    "ch15_fixed": 0.478155204391,
    "ch15_estimated": 0.542281000461,
    "order_simulator": 0.384088118358,
    "dynamic": 1.647921679742,
}

@pytest.mark.parametrize("case", SHARPE)
def test_backtest_gives_the_recorded_results(case):
    system = build(case)
    ours, theirs = series(system, case), recorded(case)
    assert set(ours) == set(theirs)
    for name, expected in theirs.items():
        pd.testing.assert_series_equal(ours[name], expected, check_names=False, check_freq=False, rtol=1e-9, atol=1e-9)
    assert curve(system, case).sharpe() == pytest.approx(SHARPE[case], abs=1e-9)

def test_building_futures_prices_gives_the_recorded_results(): ...
```

The last test repeats the `futures` case of task 1 from `tests/data/contracts` with `parquetFuturesContractPriceData`, and compares all three tables with `rtol=1e-12`.

- [ ] **Step 2: Run it.** `uv run pytest tests/test_recorded.py -n 5`. Expected: `order_simulator` fails with `KeyError: 0`, a pandas 3 change that no upstream test covers.

- [ ] **Step 3: Make the pandas 3 edits**

| File | Edit |
|---|---|
| `backtest/accounts/order_simulator/pandl_order_simulator.py`, `get_order_sim_daily_data_at_idx_point` | `unrounded_positions[idx]`, `prices[idx + 1]` and `prices[idx]` become `.iloc[...]` |
| `backtest/accounts/pandl_calculators/pandl_calculation.py`, `length_in_months` | `resample("1M")` becomes `resample("1ME")` |
| `quant/returns.py`, `__reduce__` | Delete the line `"_is_copy": self._is_copy,` |

Add `test_length_in_months`: for `ch15_fixed`, `system.accounts.pandl_for_instrument("US10").length_in_months` is `500`.

- [ ] **Step 4: Run it again.** Expected: PASS. *Measured:* the largest relative difference is 7.4e-15, and the four cases take 4 to 30 seconds.

- [ ] **Step 5: Bring upstream's useful tests along.** Take these from `e70f2c88` through `rewrite`. The others are switched off, test private settings or dotted paths that no longer exist, or belong to IB (milestone 3).

| Upstream | Edits |
|---|---|
| `syscore/tests/test_dateutils.py`, `test_frequency.py`, `test_pdutils.py` | None |
| `sysquant/estimators/tests/test_mean_estimator.py`, `sysquant/tests/test_returns.py` | None |
| `systems/tests/test_mp_optimise_over_time.py` | None |
| `systems/tests/test_forecasts.py`, as `tests/backtest/test_forecasts.py`: only `testinitTradingRules` and `testProcessTradingRuleSpec` | Remove the imports that only the switched-off tests need |
| `syscore/tests/test_algos.py`, as `tests/quant/test_vol.py`: only `test_robust_vol_calc_min_period` and `test_robust_vol_calc_min_value` | Convert their two small CSV files to Parquet, into `tests/data/volatility/` |
| `tests/test_examples.py` | Use `sample_data()`. Change `SP500` to `SP500_micro`. Read `simplesystemconfig.yaml` from `tests/data/settings`. Delete the three tests whose names start with `test_prebaked`. Add `start_date="2022-01-01"` to the settings in `test_simple_system_risk_overlay` (17 seconds, not 4 minutes). Remove the `slow` marks. |

Upstream also has 35 doctests in the modules that moved. Run them too: add `src/systrade/core/pandas`, `src/systrade/quant/optimisation`, `src/systrade/config` and `src/systrade/domain/trading` to `testpaths`, and set `addopts = "--import-mode=importlib --doctest-modules"` and `doctest_optionflags = ["ELLIPSIS", "NUMBER", "NORMALIZE_WHITESPACE"]`. One of them, in `Config.__init__`, names `exampleconfig.yaml` twice, which is gone. Let it use `systrade.backtest.prebuilt.futures_chapter15.futuresconfig.yaml`, and change the first expected line to `Config with elements: ... trading_rules`.

- [ ] **Step 6: Run everything on both versions.** `uv run --python 3.12 pytest -n auto`, then the same with `3.15`. Expected: PASS. *Measured:* 28 tests and 35 doctests come from upstream.
- [ ] **Step 7: Commit**, with the message `Prove that the moved code gives the recorded results`.

---

### Task 5: Follow upstream

**Files:**
- Modify: `tools/port.py`, `tests/tools/test_port.py`

**Interfaces:**
- Produces: `class Change(NamedTuple)`: `commit: str`, `date: str`, `subject: str`, `kind: str` (`script`, `hand`, `ignore`, `data` or `cosmetic`), `modules: list[str]`
- Produces: `changes(since: str, until: str) -> list[Change]` and `patch(since: str, until: str) -> str`
- Commands: `tools/port.py report --since C1 --until C2` and `tools/port.py patch --since C1 --until C2`

- [ ] **Step 1: Write the failing tests.** The commits are in this repository, so no network is needed.

```python
def test_report_over_a_known_year():
    kinds = Counter(c.kind for c in changes("adde4424", "bbf5cf82"))
    assert kinds == {"script": 13, "hand": 26, "ignore": 17, "data": 10, "cosmetic": 72}

def test_patch_has_the_new_names():
    text = patch("be346662^", "be346662")
    assert "src/systrade/quant/returns.py" in text
    assert "-    daily_returns_cost = -daily_SR_cost * daily_gross_return_std" in text
    assert "+    daily_returns_cost = daily_SR_cost * daily_gross_return_std" in text
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Only commits without merges count. A commit changes behaviour if the syntax tree of one of its `.py` files differs after imports, docstrings and type hints are removed. Files under any `tests/`, `examples/` or `docs/` folder do not count. A commit that changes behaviour is `hand` if it touches a module marked `adapt`, otherwise `script` if it touches one marked `move`, otherwise `ignore`. The rest are `data` if they change a `.csv` or `.yaml` file outside `.github` and outside upstream's four price folders, otherwise `cosmetic`. `patch` compares the rewritten and formatted versions of every kept module and returns one unified diff.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit**, with the message `List and translate upstream's changes`.

---

### Task 6: Normal paths

**Files:**
- Modify: `src/systrade/core/paths.py`, `src/systrade/storage/parquet/parquet_access.py`
- Test: `tests/core/test_paths.py`, `tests/storage/test_parquet_access.py`

**Interfaces:**
- Produces: `resolve_path_and_filename_for_package(path_and_filename: str | Path, separate_filename: str | None = None) -> str` and `get_resolved_pathname(pathname: str | Path) -> str`, with the names unchanged
- Produces: `ParquetAccess(parquet_store_path: str | Path, create: bool = False)`

- [ ] **Step 1: Write the failing tests**

```python
def test_a_package_file():
    assert resolve("systrade.config.defaults.yaml").endswith("src/systrade/config/defaults.yaml")
    assert resolve("systrade.storage.catalogue", "rollconfig.csv").endswith("storage/catalogue/rollconfig.csv")

def test_everything_else_is_a_normal_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert resolve("my.strategy.yaml") == str(tmp_path / "my.strategy.yaml")
    assert resolve("prices", "US10.parquet") == str(tmp_path / "prices" / "US10.parquet")
    assert get_resolved_pathname("~/prices") == str(Path.home() / "prices")

def test_a_missing_price_folder_is_an_error_and_is_not_created(tmp_path):
    with pytest.raises(FileNotFoundError, match="nowhere"):
        futures_data(tmp_path / "nowhere")
    assert not (tmp_path / "nowhere").exists()

def test_reading_creates_no_folder(tmp_path):
    ParquetAccess(tmp_path).get_all_identifiers_with_data_type("futures_adjusted_prices")
    assert list(tmp_path.iterdir()) == []
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** A name that starts with `systrade.` and contains no `/` is a file or folder of the package. Everything else is a normal path: `Path(name).expanduser().resolve()`. `ParquetAccess` creates its folder only with `create=True`, and subfolders only when it writes.
- [ ] **Step 4: Run all tests.** Expected: PASS.
- [ ] **Step 5: Commit**, with the message `Use normal paths, and never create a price folder by accident`.

---

### Task 7: Convert CSV prices to Parquet

**Files:**
- Create: `src/systrade/storage/import_csv.py`, `src/systrade/storage/parquet/parquet_roll_calendars.py`
- Test: `tests/storage/test_import_csv.py`

**Interfaces:**
- Produces: `import_prices(source: str | Path, target: str | Path, processes: int | None = None) -> dict[str, int]`, the number of files for each target folder
- Produces: the command `python -m systrade.storage.import_csv SOURCE TARGET [--processes N]`
- Produces: `parquetRollCalendarData(parquet_access: ParquetAccess)`, a `rollCalendarData` that reads and writes the folder `roll_calendars`

| Source folder | Target folder | Content |
|---|---|---|
| `adjusted_prices_csv` | `futures_adjusted_prices` | One column, renamed to `price`. The last row wins if a time appears twice. |
| `multiple_prices_csv` | `futures_multiple_prices` | Six columns. The three `..._CONTRACT` columns become text such as `19821200`, with `core.genutils.str_of_int`. |
| `fx_prices_csv` | `spotfx_prices` | `PRICE`, renamed to `price` and sorted by date |
| `roll_calendars_csv` | `roll_calendars` | The date column is `DATE_TIME`. The three contract columns become text. |

The index is named `index` and has microsecond times.

- [ ] **Step 1: Write the failing tests.** Each writes a few CSV lines to `tmp_path`, converts them and reads the result with the library's Parquet classes.
  - `test_each_kind_of_file`: the values equal `float(text)` exactly, and a contract is `"19821200"`.
  - `test_converting_again_replaces_the_same_names_and_keeps_the_others`: change one CSV, convert again, and check both files.
  - `test_a_source_without_price_files_is_an_error`: `FileNotFoundError` with the folder in the message.
  - `test_a_converted_file_works_in_a_backtest`: write the sample prices of `US10` to CSV, convert them, and compare `daily_prices("US10")` with `sample_data()`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** with `ProcessPoolExecutor` and `core.pandas.pdutils.pd_readcsv`. pandas 3 reads decimals exactly, so do not set `float_precision`.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Convert the real history once.** `uv run python -m systrade.storage.import_csv $T/old/data/futures $T/prices --processes 10`. Expected (*measured*): 252 adjusted, 252 multiple, 12 FX and 276 roll calendar files, 182 MB, about 14 seconds.
- [ ] **Step 6: Commit**, with the message `Convert CSV prices to Parquet`.

---

### Task 8: Checked settings

**Files:**
- Create: `src/systrade/config/settings.py`
- Modify: `src/systrade/config/defaults.yaml`, `src/systrade/backtest/prebuilt/futures_chapter15/futuresconfig.yaml`
- Test: `tests/config/test_settings.py`

**Interfaces:**
- Produces: `load_settings(source: str | Path | dict | list) -> Config` and `class SettingsError(ValueError)`. The message lists every problem, one per line.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(
    "settings, message",
    [
        ({"percentage_vol_targt": 20}, "percentage_vol_targt: unknown setting, did you mean percentage_vol_target?"),
        ({"volatility_calculation": {"dayz": 35}}, "volatility_calculation.dayz: unknown setting, did you mean days?"),
        ({"buffer_size": "big"}, "buffer_size: expected a number, got 'big'"),
    ],
)
def test_mistakes_are_named(settings, message):
    with pytest.raises(SettingsError, match=re.escape(message)):
        load_settings(settings)

def test_all_mistakes_are_reported_at_once():
    with pytest.raises(SettingsError) as error:
        load_settings({"percentage_vol_targt": 20, "buffer_size": "big"})
    assert len(str(error.value).splitlines()) == 2

@pytest.mark.parametrize("file", SETTINGS_FILES)     # the two shipped files and the two in tests/data/settings
def test_the_shipped_settings_are_accepted(file):
    load_settings(file)

def test_every_function_named_in_a_settings_file_exists(): ...

def test_a_number_per_market_is_allowed():
    assert load_settings({"forecast_div_multiplier": {"US10": 1.2}}).forecast_div_multiplier == {"US10": 1.2}
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Clean the files.** Keep only these 38 names in `defaults.yaml`; the other 34 belong to live trading and come back in milestone 2:

  `average_absolute_forecast`, `backtest_compress`, `base_currency`, `buffer_method`, `buffer_size`, `buffer_trade_to_edge`, `capital_multiplier`, `duplicate_instruments`, `exclude_instrument_lists`, `forecast_cap`, `forecast_correlation_estimate`, `forecast_cost_estimates`, `forecast_div_mult_estimate`, `forecast_div_multiplier`, `forecast_post_ceiling_cost_SR`, `forecast_scalar`, `forecast_scalar_estimate`, `forecast_weight_estimate`, `forecast_weight_ewma_span`, `instrument_correlation_estimate`, `instrument_div_mult_estimate`, `instrument_div_multiplier`, `instrument_returns_correlation`, `instrument_weight_estimate`, `instrument_weight_ewma_span`, `long_only_instruments`, `multiply_roll_costs_by`, `notional_trading_capital`, `percentage_vol_target`, `small_system`, `use_SR_costs`, `use_forecast_div_mult_estimates`, `use_forecast_scale_estimates`, `use_forecast_weight_estimates`, `use_instrument_div_mult_estimates`, `use_instrument_weight_estimates`, `vol_normalise_currency_costs`, `volatility_calculation`

  Delete `rule_groups`, `style_groups`, `countries` and `asset_classes` from `futuresconfig.yaml`. No code reads them.

- [ ] **Step 4: Implement `load_settings`.** The defaults file defines what exists:
  - A name is known if it is in `defaults.yaml` or in this list of settings without a default: `trading_rules`, `forecast_weights`, `forecast_scalars`, `forecast_mapping`, `instrument_weights`, `risk_overlay` (blocks); `rule_variations` (block or list); `instruments`, `allocate_zero_instrument_weights_to_these_instruments`, `long_only_instruments_DO_ONLY`, `use_attenuation` (lists); `forecast_floor` (number); `start_date` (date or text); `base_config` (path or block).
  - The type must be the type of the default. A number may also be a block with one number per market. `True` is not a number.
  - Names inside a block are checked too, except in `trading_rules`, `forecast_weights`, `forecast_scalars`, `forecast_mapping`, `forecast_div_multiplier`, `rule_variations`, `instrument_weights`, `risk_overlay`, `duplicate_instruments`, `exclude_instrument_lists` and `base_config`. Known are the names in the default block, and the arguments of the function in `func`. `forecast_weight_estimate` and `instrument_weight_estimate` accept each other's names.
  - Suggestions come from `difflib.get_close_matches`.
- [ ] **Step 5: Run all tests.** Expected: PASS, the recorded results included.
- [ ] **Step 6: Commit**, with the message `Refuse unknown settings and name the likely one`.

---

### Task 9: Formulas as functions

**Files:**
- Create: `src/systrade/quant/sizing.py`, `forecasts.py`, `buffers.py`, `diversification.py`
- Modify: `src/systrade/backtest/buffering.py`, `src/systrade/backtest/accounts/account_buffering_subsystem.py`
- Test: `tests/quant/test_formulas.py`

**Interfaces:**
- Produces:

```python
# sizing.py
def average_position(price_vol: pd.Series, *, capital: float, risk_target: float, value_per_point: float = 1.0, fx: float | pd.Series = 1.0) -> pd.Series
def position_from_forecast(forecast: pd.Series, average_position: pd.Series, *, average_forecast: float = 10.0, long_only: bool = False) -> pd.Series
# forecasts.py
def scale_and_cap(forecast: pd.Series, scalar: float, cap: float = 20.0, floor: float | None = None) -> pd.Series
def combine_forecasts(forecasts: pd.DataFrame, weights: dict[str, float] | pd.DataFrame, multiplier: float | pd.Series = 1.0, cap: float = 20.0) -> pd.Series
# buffers.py
def buffer_width(average_position: pd.Series, *, size: float = 0.10, weight: float | pd.Series = 1.0, idm: float | pd.Series = 1.0) -> pd.Series
def apply_buffers_to_position(position: pd.Series, buffer: pd.Series) -> pd.DataFrame          # columns top_pos, bot_pos
def apply_buffer(optimal_position: pd.Series, pos_buffers: pd.DataFrame, trade_to_edge: bool = False, roundpositions: bool = False) -> pd.Series
# diversification.py
def diversification_multiplier(weights: dict[str, float], correlation: pd.DataFrame, maximum: float = 2.5) -> float
```

`price_vol` is the daily volatility in price units. `risk_target` is a yearly fraction, so 20% is `0.20`. `fx` is the value of one unit of the instrument's currency in the account's currency.

- [ ] **Step 1: Write the failing tests.** All values are *measured* or simple arithmetic:

| Test | Input | Result |
|---|---|---|
| `test_average_position` | volatility 10, capital 100,000, target 0.20, 5 per point | 25.0. With `fx=1.25`: 20.0 |
| `test_position_from_forecast` | average 25, forecasts 20 and -10 | 50.0 and -25.0. With `long_only`: 50.0 and 0.0 |
| `test_scale_and_cap` | 10 and -10, scalar 3 | 20.0 and -20.0. With `floor=0`: 20.0 and 0.0 |
| `test_combine_forecasts` | a = 10, b = -5, weights 0.6 and 0.4, multiplier 1.2 | 4.8. On days before `b` starts, `a` has all the weight: 12.0 |
| `test_buffer_width` | average 50, weight 0.5, idm 1.2 | 3.0 |
| `test_apply_buffer` | optimum 0, 10, 10.5, 12, 8, width 1 | To the edge: 0, 9, 9.5, 11, 9. To the optimum: 0, 10, 10, 12, 8 |
| `test_diversification_multiplier` | two halves, correlation 0.5 | 1.1547005. Four quarters, correlation 0, `maximum=1.9`: 1.9 |
| `test_sizing_agrees_with_the_engine` | `ch15_fixed` for `US10`, `EUROSTX` and `V2X`: volatility, value per point and FX from the system, capital 250,000, target 0.20 | Equal to `positionSize.get_average_position_at_subsystem_level` and `get_subsystem_position` with `rtol=1e-12` |

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `average_position` is `(capital * risk_target / 16) / (price_vol * value_per_point * fx)`. A series for `fx`, `weight`, `idm` or `multiplier` is filled forward onto the index of the first argument. `combine_forecasts` uses `fix_weights_vs_position_or_forecast` and `weights_sum_to_one` from `core.pandas.strategy_functions`, as the engine does. Move `apply_buffers_to_position`, `apply_buffer` and `apply_buffer_single_period` unchanged from the two `backtest` files to `buffers.py`, and import them there, so that their old names still work. `diversification_multiplier` wraps `diversification_mult_single_period`.
- [ ] **Step 4: Run all tests.** Expected: PASS, the recorded results included.
- [ ] **Step 5: Commit**, with the message `Offer the formulas as plain functions`.

---

### Task 10: Any market, any rule

**Files:**
- Create: `src/systrade/backtest/data/memory.py`, `src/systrade/backtest/build.py`, `src/systrade/backtest/accounts/from_positions.py`
- Test: `tests/backtest/test_generic.py`

**Interfaces:**
- Consumes: `load_settings` (task 8), `futures_data` (task 3)
- Produces:

```python
# memory.py
@dataclass(frozen=True)
class Instrument:
    currency: str = "USD"
    value_per_point: float = 1.0
    asset_class: str = "other"
    costs: instrumentCosts = field(default_factory=instrumentCosts)
    rolls_per_year: int = 0

class MemoryData(futuresSimData):
    def __init__(self, prices: Mapping[str, pd.Series], *, instruments: Mapping[str, Instrument] | None = None, carry: Mapping[str, pd.DataFrame] | None = None, fx: Mapping[str, pd.Series] | None = None)
# build.py
def standard_system(data: simData, settings: str | Path | dict | list | Config, rules: dict | None = None) -> System
def dynamic_system(data: simData, settings: str | Path | dict | list | Config, rules: dict | None = None) -> System
# from_positions.py
def profit_and_loss(price: pd.Series, positions: pd.Series, *, capital: float, value_per_point: float = 1.0, fx: float | pd.Series = 1.0, costs: instrumentCosts | None = None, rolls_per_year: int = 0, delay: bool = True, round_positions: bool = False) -> accountCurve
```

`fx` in `MemoryData` has keys such as `"EURUSD"`: the value of one euro in dollars. `rules` replaces `trading_rules` in the settings.

- [ ] **Step 1: Write the failing tests** with this market and this rule:

```python
def up(price):
    return 10 * np.sign(price.diff(20))

rng = np.random.default_rng(7)
PRICE = pd.Series(100 * np.cumprod(1 + rng.normal(0.0002, 0.01, 800)), index=pd.bdate_range("2020-01-01", periods=800))
SETTINGS = {
    "trading_rules": {"up": {"function": up, "data": ["rawdata.get_daily_prices"], "forecast_scalar": 1.0}},
    "forecast_weights": {"up": 1.0}, "instrument_weights": {"A": 1.0},
    "base_currency": "USD", "notional_trading_capital": 100_000, "percentage_vol_target": 20.0,
}
```

| Test | Expectation |
|---|---|
| `test_a_series_and_a_function_are_enough` | `standard_system(MemoryData({"A": PRICE}), SETTINGS)`: 800 days, yearly risk 17.72 (±0.01), Sharpe ratio 0.522733 (±1e-6), *measured* |
| `test_long_only` | With `long_only_instruments: ["A"]`, no position is below 0 |
| `test_newest_first_gives_the_same_result` | The Sharpe ratio of `PRICE[::-1]` is the same |
| `test_a_gap_is_bridged` | With days 300 to 329 missing, the P&L has 800 days and none is missing |
| `test_five_days_of_prices_give_no_position` | No error, and every position is missing |
| `test_problems_with_prices_are_named` | `ValueError` that contains `A` and: `time zone` for a time zone, `DatetimeIndex` for text dates, `Series` for a DataFrame |
| `test_a_missing_exchange_rate_is_named` | An instrument in EUR with a USD account and no `fx`: `missingData` that contains `EURUSD` |
| `test_profit_and_loss_by_hand` | Prices 100, 101, 103 and 2 units, `delay=False`: 0, 2, 4. With `delay=True`: 0, 0, 4. With 5 per point: 0, 10, 20. With positions 2, 2, 0 and `instrumentCosts(percentage_cost=0.01)`: 0, 2, 1.94. The first position is not charged, as in the engine. |
| `test_dynamic_system` | `sample_data()` and `["systrade.backtest.prebuilt.futures_chapter15.futuresconfig.yaml", {"start_date": "2023-07-01"}]`: the Sharpe ratio of `accounts.optimised_portfolio()` is 1.647921679742 |

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `MemoryData` sorts the dates and overrides `get_instrument_list`, `get_backadjusted_futures_price`, `get_multiple_prices_from_start_date` (raises `missingData` without carry data; the engine then uses the price itself), `get_instrument_asset_classes`, `get_value_of_block_price_move`, `get_instrument_currency`, `get_raw_cost_data`, `get_rolls_per_year` and `_get_fx_data_from_start_date` (1.0 for the same currency). `standard_system` uses the seven stages of `backtest/prebuilt/basic/system.py`, `dynamic_system` the nine stages of the `dynamic` case. Both call `load_settings` unless they get a `Config`. `profit_and_loss` uses `pandlCalculationWithCashCostsAndFills` with `vol_normalise_currency_costs=False` and `multiply_roll_costs_by=0.5`.
- [ ] **Step 4: Run all tests.** Expected: PASS.
- [ ] **Step 5: Commit**, with the message `Backtest any price series with any rule`.

---

### Task 11: Public names

**Files:**
- Modify: `src/systrade/quant/__init__.py`, `src/systrade/rules/__init__.py`, `src/systrade/futures/__init__.py`, `src/systrade/domain/__init__.py`, `src/systrade/storage/__init__.py`, `src/systrade/config/__init__.py`, `src/systrade/backtest/__init__.py`
- Test: `tests/test_public_names.py`

**Interfaces:**
- Produces these public names, and `__all__` in each of the seven packages. Only they are promised to stay stable.

| Import from | Names |
|---|---|
| `systrade.quant` | `mixed_vol_calc`, `robust_vol_calc`, `simple_vol_calc`, `average_position`, `position_from_forecast`, `scale_and_cap`, `combine_forecasts`, `buffer_width`, `apply_buffers_to_position`, `apply_buffer`, `diversification_multiplier` |
| `systrade.rules` | `ewmac`, `breakout`, `carry`, `relative_carry`, `accel`, `relative_momentum`, `cross_sectional_mean_reversion`, `factor_trading_rule`, `mr_wings` |
| `systrade.futures` | `rollCalendar`, `futuresMultiplePrices`, `futuresAdjustedPrices` |
| `systrade.domain` | `instrumentCosts` |
| `systrade.storage` | `import_prices` |
| `systrade.config` | `load_settings`, `SettingsError` |
| `systrade.backtest` | `MemoryData`, `Instrument`, `futures_data`, `standard_system`, `dynamic_system`, `profit_and_loss` |

- [ ] **Step 1: Write the failing test.** `tests/test_public_names.py` holds the table as a dictionary and checks that it equals the `__all__` of each package, and that every name can be imported. Some rule modules have the same name as their function, so also check that `from systrade.rules import breakout` gives the function, and that `resolve_function("systrade.rules.breakout.breakout")` still works.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Add the imports and `__all__`** to the seven `__init__.py` files.
- [ ] **Step 4: Run all tests.** Expected: PASS. `tests/test_package.py` still finds no heavy library, and `tests/test_layers.py` no broken rule.
- [ ] **Step 5: Commit**, with the message `Choose the public names`.

---

### Task 12: README, agent guide and checks on GitHub

**Files:**
- Modify: `README.md`, `AGENTS.md`
- Create: `.github/workflows/test.yml`
- Test: `tests/test_readme.py`

**Interfaces:**
- Consumes: the public names of task 11, and the commands of tasks 5 and 7

- [ ] **Step 1: Write the failing test.** `tests/test_readme.py` runs every `python` block of `README.md` in order in one namespace, with `tests/data` as the current folder. A second test checks that the table of names in the README equals the `__all__` of the seven packages.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Write the README:** what the library is; installation; the three examples of section 4.5 of the spec, made runnable (own prices, own rule, futures from `prices/`); the command that converts CSV prices; the table of names; where the code comes from (Robert Carver and the pysystemtrade contributors, GPL-3.0); "not investment advice".
- [ ] **Step 4: Rewrite `AGENTS.md`** for the new layout: commands, the import rule, the three rules of section 4.2 of the spec, recorded results, how to follow upstream with `tools/port.py`. Keep the section "AI Workflow Restraints & Prohibitions" word for word.
- [ ] **Step 5: Write the workflow.** On push and by hand, on Python 3.12 and 3.15: `uv sync`, `uv run ruff format --check .`, `uv run ruff check .`, `uv run pytest -n auto`.
- [ ] **Step 6: Run everything and build.** `uv run ruff format --check . && uv run ruff check . && uv run pytest -n auto`, on both Python versions, then `uv build --wheel`. Expected: PASS. The wheel has one top-level package, `systrade`, and exactly three `.csv` files. Its trial version had 316 KB.
- [ ] **Step 7: Commit**, with the message `Document the library`.

---

### Task 13: First user, aast: the numbers

**Files** (in the folder `aast`)**:**
- Create: `system/pyproject.toml`, `system/uv.lock`, `system/conftest.py`, `system/chapter14.py`, `system/tests/test_numbers.py`

**Interfaces:**
- Consumes: the public names of task 11, and `book/toolkit.py`, which must not change
- Produces: `positions(price: pd.Series, forecast: pd.Series, *, capital: float = 1.0, risk_target: float = 0.2, limit: float = 1.0) -> pd.Series`, the chapter 14 positions with yesterday's forecast and risk and today's price

- [ ] **Step 1: Make the branch.** `git status --short` must be empty. Then `git switch -c feature-systrade-system develop`.
- [ ] **Step 2: Write `system/pyproject.toml`.** Name `aast-system`, `requires-python = ">=3.13"`, dependencies `systrade`, `pandas>=3.1.2` and `matplotlib>=3.11.2` (the toolkit imports it), dev group `pytest`, `[tool.uv] package = false`, and

```toml
[tool.uv.sources]
systrade = { path = "../../systrade", editable = true }
```

`system/conftest.py` puts `../book` on `sys.path`.

- [ ] **Step 3: Write the failing tests** in `system/tests/test_numbers.py`, for the markets `tk.simulate_market(years=12, seed=seed, trend=2, vol_swings=0.3)["A"]` with the seeds 5 and 11, and the forecast `tk.method_one(price, 30)`

| Test | Expectation |
|---|---|
| `test_multiplier` | `diversification_multiplier` equals `tk.idm(n, r)` for (2, 0.5), (5, 0.5) and (10, 0.2), to 1e-12 |
| `test_volatility` | `simple_vol_calc(price.diff(), days=21, min_periods=3)` equals `tk.daily_stdev(price)`, to 1e-12 |
| `test_method_two_is_the_breakout_rule` | On calendar days, `breakout(price, lookback=30, smooth=1)` equals `tk.method_two(price, 30)` to 1e-9. Skip the first 40 days. |
| `test_chapter_14_backtest` | `profit_and_loss(price, positions(price, forecast), capital=1.0, delay=False)` equals the daily returns of `tk.run_strategy(price, forecast, continuous=True, buffer=0.0, fraction=99)` to 1e-12. *Measured:* 2.2e-16. `buffer=0.0` makes the toolkit adjust every day, and `fraction=99` switches its stops off. |
| `test_sharpe_ratio` | `sharpe()` equals `tk.performance(returns)["Sharpe ratio"]` to 1e-9 |
| `test_costs` | With 0.1% per order on both sides, the yearly costs agree within 5%. *Measured:* 2.12% and 2.20% for seed 5, 1.86% and 1.93% for seed 11. aast lets its account grow, and the library keeps the capital fixed. |
| `test_the_whole_engine` | `standard_system` with `tk.method_one` as the rule, `long_only_instruments`, `buffer_method: none` and `simple_vol_calc` over 21 days. Its daily returns, without rounding, have a correlation above 0.999 with `tk.run_strategy(..., limit=99)`. *Measured:* 0.9994. `limit=99` is needed because aast never holds more than its account. |

- [ ] **Step 4: Run them.** `cd system && uv run pytest -q`. Expected: FAIL.
- [ ] **Step 5: Implement `positions`** with `average_position` and `position_from_forecast`: shift the forecast and `tk.annual_risk(price)` by one day, limit the forecast to 0 to 20, use `risk * price / 16` as the volatility, and never hold more than `limit * capital / price`.
- [ ] **Step 6: Run them.** Expected: PASS. Then run aast's own tests from its root: `uv run python -m unittest discover -s tests`. Expected: still PASS, and `git status --short` shows only `system/`.
- [ ] **Step 7: Commit**, with the message `Add a small trading system on systrade, checked against the toolkit`.

---

### Task 14: First user, aast: the system

**Files** (in the folder `aast`)**:**
- Create: `system/backtest.py`, `system/README.md`, `system/tests/test_backtest.py`
- Modify: `README.md` (one row in the table "What else is here")

**Interfaces:**
- Consumes: `positions` (task 13), `standard_system`, `MemoryData`, `Instrument`
- Produces: `run(prices: pd.DataFrame, cost: float = 0.0005) -> pd.DataFrame`, one row per market and one row `portfolio`, with the columns `sharpe`, `yearly risk` and `yearly costs`
- Produces: the command `uv run python backtest.py [PRICES.parquet]`

- [ ] **Step 1: Write the failing tests.** `run(tk.simulate_market(years=12, seed=5, n=3, trend=2, correlation=0.3))` has the rows `A`, `B`, `C` and `portfolio`, and no value is missing. The yearly risk of the portfolio is between 15% and 25% for a target of 20% (*measured:* 18.5%). No position is below 0. The command without a file prints the word `SIMULATED`, because aast promises to mark every simulated result.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** with three equal weights, `instrument_div_multiplier` from `tk.idm`, `tk.method_one(price, 30)` as the rule, and `long_only_instruments` for all markets. With a file, the prices are its columns, for example `../book_claude/data/markets.parquet`.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Write `system/README.md`** in the plain style of the other READMEs there: what it is, how to run it, that it needs the `systrade` folder next to `aast` for now, what is simulated, and "for learning only, not investment advice".
- [ ] **Step 6: Commit**, with the message `Run a portfolio backtest from the command line`.

---

## Finished when

- `uv run pytest -n auto` passes on Python 3.12 and 3.15 in the library, and `uv run pytest` passes in `aast/system`.
- The folder `pysystemtrade` has the same branch and the same `git status` as before you started. No `task-` branch and no folder in `.worktrees` is left.
- Nothing was merged, and nothing was pushed unless the owner asked for it.
- The report to the owner says what differs from this plan and why. The next step is the plan for milestone 2, the live half. It starts by recording how today's order flow behaves.
