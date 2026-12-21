"""A solve that fails has to show up in a plot as a missing value, not vanish from it (#131).

The scenario is the onboarding benchmark: QAOA on ten instances, six of which need more
qubits than the simulator has. Before the fix the six failed runs produced no metric
result, so the QAOA bar was drawn from the four successful runs alone and read 100%
without any mark. Now every failed run is a missing value, and the plot's ``Missing``
policy decides what becomes of it.

Every test here runs a real benchmark - algorithms, metrics, plots - and leaves its
figures on disk, so the result can be looked at and not only asserted on::

    benchmark_data/test_plots/failed_runs_count_as_missing/benchmarks/<benchmark>/plots/

e.g. ``.../onboarding_mark/plots/feasibility_ratio_mark.png``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import pytest
from luna_model import Model, Solution, Variable

from luna_bench import Benchmark, ModelSet
from luna_bench._internal.background_tasks.huey.huey_algorithm_runner import HueyAlgorithmRunner
from luna_bench.configs.config import config
from luna_bench.custom import BaseAlgorithmSync, algorithm
from luna_bench.custom.result_containers.benchmark_result_container import BenchmarkResultContainer
from luna_bench.entities.enums import JobStatus
from luna_bench.errors.components.plots.plot_missing_values_error import PlotMissingValuesError
from luna_bench.metrics import FeasibilityRatio
from luna_bench.plots.analysis.feasibility_ratio_vs_var_number_plot import FeasibilityRatioVsVarNumberPlot
from luna_bench.plots.generics.seaborn_plot import SeabornPlot
from luna_bench.plots.performance.feasibility_ratio_plot import FeasibilityRatioPlot
from luna_bench.plots.plot_style import Figure, Missing

if TYPE_CHECKING:
    from collections.abc import Generator
    from unittest.mock import MagicMock

#: Where the figures of these tests are written, so they can be opened after a run.
PLOT_ROOT = Path(__file__).resolve().parents[2] / "benchmark_data" / "test_plots" / "failed_runs_count_as_missing"

#: The instances of the onboarding benchmark: 4, 6, ..., 22 binary variables.
INSTANCE_SIZES = list(range(4, 24, 2))

#: What the simulator handles - the instances above it are the six QAOA fails on.
SIMULATOR_QUBITS = 10


class TooManyQubitsError(RuntimeError):
    """The model needs more qubits than the simulator has."""


def _feasible_solution(model: Model) -> Solution:
    """Return the all-zero assignment, evaluated so it carries its feasibility."""
    solution = Solution.from_dict(data=dict.fromkeys(model.variables(), 0), env=model.environment)
    return model.evaluate(solution)


@algorithm
class SimulatedQaoa(BaseAlgorithmSync):
    """Stands in for QAOA on a simulator: solves what fits, raises on everything bigger."""

    max_qubits: int = SIMULATOR_QUBITS

    def run(self, model: Model) -> Solution:
        qubits = len(list(model.variables()))
        if qubits > self.max_qubits:
            msg = f"model '{model.name}' needs {qubits} qubits, the simulator has {self.max_qubits}"
            raise TooManyQubitsError(msg)
        return _feasible_solution(model)


@algorithm
class ExactSolver(BaseAlgorithmSync):
    """A classical solver that handles every instance - the bar to compare against."""

    def run(self, model: Model) -> Solution:
        return _feasible_solution(model)


def _instance(num_variables: int) -> Model:
    """Return a small constrained QUBO-like model with *num_variables* binary variables."""
    model = Model(f"instance_{num_variables:02d}_vars")
    with model.environment:
        x = [Variable(f"x_{i}") for i in range(num_variables)]
    model.objective = sum((x[i] * x[i + 1] for i in range(num_variables - 1)), x[0])
    model.constraints += x[0] + x[1] <= 1
    return model


class _InProcessQueue:
    """Stands in for huey: runs every task in-process, through the real worker function."""

    def __init__(self) -> None:
        self._submitted: dict[str, tuple[BaseAlgorithmSync, int, str]] = {}

    def run_sync(self, algorithm: BaseAlgorithmSync, model_id: int, algorithm_name: str) -> str:
        task_id = f"task-{len(self._submitted)}"
        self._submitted[task_id] = (algorithm, model_id, algorithm_name)
        return task_id

    def retrieve_task_result(self, task_id: str) -> Any:  # noqa: ANN401 # Whatever the task returned.
        return HueyAlgorithmRunner._run_sync(*self._submitted[task_id])


@pytest.fixture()
def in_process_queue(bg_algorithm_runner: MagicMock) -> Generator[_InProcessQueue]:
    queue = _InProcessQueue()
    bg_algorithm_runner.run_sync.side_effect = queue.run_sync
    bg_algorithm_runner.retrieve_task_result.side_effect = queue.retrieve_task_result
    yield queue
    bg_algorithm_runner.run_sync.side_effect = None
    bg_algorithm_runner.retrieve_task_result.side_effect = None


@pytest.fixture()
def plot_root(monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the benchmark output - the figures above all - to :data:`PLOT_ROOT`."""
    monkeypatch.setattr(config, "LB_DATA_DIR", str(PLOT_ROOT))
    return PLOT_ROOT


@pytest.fixture()
def counted_missing(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[tuple[str, str], int]]:
    """Record what every plot counted as missing, keyed by the file name of its figure.

    ``resolve_missing`` is where a plot's ``Missing`` policy is applied, so what it
    returns is exactly what the figure marks.
    """
    counted: dict[str, dict[tuple[str, str], int]] = {}
    resolve_missing = SeabornPlot.resolve_missing

    def spy(self: SeabornPlot, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        drawn, missing = resolve_missing(self, *args, **kwargs)
        counted[self.figure.filename] = missing
        return drawn, missing

    monkeypatch.setattr(SeabornPlot, "resolve_missing", spy)
    return counted


def _onboarding_benchmark(name: str, *, qaoa_qubits: int = SIMULATOR_QUBITS) -> Benchmark:
    """Return the onboarding benchmark: ten instances, QAOA on a simulator, an exact solver."""
    modelset = ModelSet.create(f"{name}_modelset")
    for size in INSTANCE_SIZES:
        modelset.add(_instance(size))

    benchmark = Benchmark.create(name)
    benchmark.set_modelset(modelset)
    benchmark.add_algorithm("qaoa", SimulatedQaoa(max_qubits=qaoa_qubits))
    benchmark.add_algorithm("exact", ExactSolver())
    benchmark.add_metric("feasibility_ratio", FeasibilityRatio())
    return benchmark


def _saved_figure(filename: str, title: str = "") -> Figure:
    """Return the figure options of a test plot: written to disk, never opened in a window.

    ``Figure.show`` is on by default, which opens every figure on screen during a test
    run. The figures are only meant to be looked at afterwards, in :data:`PLOT_ROOT`.
    """
    return Figure(filename=filename, title=title, show=False)


def _figure_path(benchmark: Benchmark, filename: str) -> Path:
    return Path(benchmark.data_dir_plots or "") / f"{filename}.png"


@pytest.mark.usefixtures("in_process_queue")
class TestFailedRunsCountAsMissing:
    def test_six_failed_qaoa_runs_are_marked(
        self, plot_root: Path, counted_missing: dict[str, dict[tuple[str, str], int]]
    ) -> None:
        """The default policy ("mark"): the QAOA bar is struck through and says six are missing."""
        _ = plot_root
        benchmark = _onboarding_benchmark("onboarding_mark")
        benchmark.add_plot(
            "feasibility_mark",
            FeasibilityRatioPlot(figure=_saved_figure("feasibility_ratio_mark", "Missing: mark (default)")),
        )
        benchmark.add_plot(
            "feasibility_vs_size",
            FeasibilityRatioVsVarNumberPlot(
                figure=_saved_figure("feasibility_ratio_vs_size_mark", "Feasibility Ratio vs Model Size")
            ),
        )

        benchmark.run()

        # The solves: QAOA failed on exactly the six instances that are too big.
        qaoa_runs = benchmark.get_algorithm("qaoa").results
        failed = sorted(model for model, (run,) in qaoa_runs.items() if run.status == JobStatus.FAILED)
        assert failed == [f"instance_{size:02d}_vars" for size in INSTANCE_SIZES if size > SIMULATOR_QUBITS]
        assert all("qubits" in (qaoa_runs[model][0].error or "") for model in failed)

        # What the plot is handed: ten QAOA rows, six of them without a value.
        rows = FeasibilityRatioPlot().rows(BenchmarkResultContainer.from_benchmark(benchmark))
        qaoa_values = [row["feasibility_ratio"] for row in rows if row["algorithm"] == "qaoa"]
        assert len(qaoa_values) == len(INSTANCE_SIZES)
        assert sum(math.isnan(value) for value in qaoa_values) == 6

        # What the figures mark: six missing for QAOA, nothing for the exact solver.
        assert counted_missing["feasibility_ratio_mark"] == {("qaoa", ""): 6}
        assert sum(counted_missing["feasibility_ratio_vs_size_mark"].values()) == 6
        assert _figure_path(benchmark, "feasibility_ratio_mark").is_file()
        assert _figure_path(benchmark, "feasibility_ratio_vs_size_mark").is_file()

    def test_qaoa_without_a_single_successful_run_keeps_its_place(
        self, plot_root: Path, counted_missing: dict[str, dict[tuple[str, str], int]]
    ) -> None:
        """A simulator too small for every instance: QAOA used to drop out of the figure entirely."""
        _ = plot_root
        benchmark = _onboarding_benchmark("onboarding_all_failed", qaoa_qubits=2)
        benchmark.add_plot(
            "feasibility_all_failed",
            FeasibilityRatioPlot(figure=_saved_figure("feasibility_ratio_all_failed", "QAOA failed on every instance")),
        )

        benchmark.run()

        assert all(run.status == JobStatus.FAILED for (run,) in benchmark.get_algorithm("qaoa").results.values())
        assert counted_missing["feasibility_ratio_all_failed"] == {("qaoa", ""): len(INSTANCE_SIZES)}
        assert _figure_path(benchmark, "feasibility_ratio_all_failed").is_file()

    @pytest.mark.parametrize(
        ("policy", "filename"),
        [("max", "feasibility_ratio_fill_max"), (0.0, "feasibility_ratio_fill_zero")],
    )
    def test_a_fill_policy_draws_the_failed_runs(
        self,
        plot_root: Path,
        counted_missing: dict[str, dict[tuple[str, str], int]],
        policy: Literal["max"] | float,
        filename: str,
    ) -> None:
        """A fill draws the six failed runs at a value - and still marks them, as a fill always is."""
        _ = plot_root
        benchmark = _onboarding_benchmark(f"onboarding_{filename}")
        benchmark.add_plot(
            "feasibility_fill",
            FeasibilityRatioPlot(
                missing=Missing(policy=policy),
                figure=_saved_figure(filename, f"Missing: policy={policy!r}"),
            ),
        )

        benchmark.run()

        assert counted_missing[filename] == {("qaoa", ""): 6}
        assert _figure_path(benchmark, filename).is_file()

    def test_the_raise_policy_refuses_the_figure(self, plot_root: Path) -> None:
        """Under "raise" six failed runs are an error, not a figure."""
        _ = plot_root
        benchmark = _onboarding_benchmark("onboarding_raise")
        benchmark.run()

        plot = FeasibilityRatioPlot(missing=Missing(policy="raise"), figure=_saved_figure("feasibility_ratio_raise"))
        with pytest.raises(PlotMissingValuesError, match="6 of 20"):
            plot.run(BenchmarkResultContainer.from_benchmark(benchmark), save_dir=benchmark.data_dir_plots)
