"""Builder for metric result structures and lookup tables."""

from __future__ import annotations

from typing import TYPE_CHECKING

from returns.result import Failure, Result, Success

from luna_bench.custom import BaseMetric
from luna_bench.custom.result_containers.metric_result_container import MetricResultContainer
from luna_bench.custom.types import (
    AlgorithmName,
    MetricClass,
    MetricComputed,
    MetricName,
    ModelName,
)
from luna_bench.errors.run_errors.run_metric_missing_error import RunMetricMissingError

if TYPE_CHECKING:
    from luna_bench.entities import BenchmarkEntity

#: (metric class, algorithm, model) -> repetition -> metric name -> (result, config)
type _LookupMap = dict[
    tuple[type[BaseMetric], AlgorithmName, ModelName],
    dict[int, dict[MetricName, MetricComputed]],
]


class MetricResultBuilder:
    """Builder for metric result structures from a benchmark.

    Which runs exist is taken from the algorithm results, not from the metric results:
    a run that failed, or has not finished yet, never gets a metric result, and would
    otherwise vanish from every plot without a trace. Such a run still gets a container
    here - with no values, and the metrics it lacks listed under
    :attr:`MetricResultContainer.missing` - so a plot can count it as a missing value.
    """

    def __init__(self, benchmark: BenchmarkEntity) -> None:
        """
        Initialize the builder with a benchmark.

        Parameters
        ----------
        benchmark : BenchmarkEntity
            The benchmark containing metrics and their results.
        """
        self.benchmark = benchmark
        self._metric_names = self._build_metric_names()
        self._lookup_map = self._build_lookup_map()
        self._runs = self._build_runs()

    @property
    def metric_classes(self) -> list[MetricClass]:
        """The metric classes configured on the benchmark, in the order they were added."""
        return list(self._metric_names)

    def runs(self) -> list[tuple[ModelName, AlgorithmName]]:
        """Return every (model, algorithm) pair that has at least one run."""
        return [(model_name, algorithm_name) for algorithm_name, model_name in self._runs]

    def _build_metric_names(self) -> dict[MetricClass, list[MetricName]]:
        """Return the names every configured metric class is registered under.

        A class can be added more than once - e.g. one metric with two settings - and a
        run then has to have a value for each of those names.
        """
        names: dict[MetricClass, list[MetricName]] = {}
        for m in self.benchmark.metrics:
            names.setdefault(type(m.metric), []).append(m.name)
        return names

    def _build_lookup_map(self) -> _LookupMap:
        """
        Build a lookup table of the computed metric results for efficient access.

        A metric that failed on a run has no result and is not in the table, which is
        what lets :meth:`results` report it as missing.

        Returns
        -------
        _LookupMap
            Dict indexed by (metric_class, algorithm_name, model_name), then by
            repetition, then by metric name.
        """
        metric_map: _LookupMap = {}
        for m in self.benchmark.metrics:
            metric_type: type[BaseMetric] = type(m.metric)
            for model_name, algo_results in m.results.items():
                for algo_name, per_repetition in algo_results.items():
                    for result in per_repetition:
                        if result.result is None:
                            continue
                        per_name = metric_map.setdefault((metric_type, algo_name, model_name), {}).setdefault(
                            result.repetition, {}
                        )
                        per_name[m.name] = (result.result, m.metric)
        return metric_map

    def _build_runs(self) -> dict[tuple[AlgorithmName, ModelName], list[int]]:
        """Return the repetitions every algorithm has on every model, sorted.

        The algorithm results are the source: they hold every run that was started,
        whatever became of it. The repetitions the metric results report on are added
        too, so a benchmark whose algorithm results were not loaded still finds its runs.
        """
        runs: dict[tuple[AlgorithmName, ModelName], set[int]] = {}
        for a in self.benchmark.algorithms:
            for model_name, model_runs in a.results.items():
                runs.setdefault((a.name, model_name), set()).update(r.repetition for r in model_runs)

        for m in self.benchmark.metrics:
            for model_name, algo_results in m.results.items():
                for algo_name, per_repetition in algo_results.items():
                    runs.setdefault((algo_name, model_name), set()).update(r.repetition for r in per_repetition)

        return {key: sorted(repetitions) for key, repetitions in runs.items()}

    def results(
        self,
        model_name: ModelName,
        algorithm_name: AlgorithmName,
        required_metrics: list[MetricClass],
    ) -> Result[list[MetricResultContainer], RunMetricMissingError]:
        """
        Build the metric results for one algorithm and model, one container per run.

        Every run gets a container, whether its metrics were computed or not. A run
        without a value - the algorithm failed, has not finished, or the metric itself
        failed on it - lists the metric under :attr:`MetricResultContainer.missing`
        instead of under ``data``.

        Parameters
        ----------
        model_name : ModelName
            The model name to retrieve metric results for.
        algorithm_name : AlgorithmName
            The algorithm whose runs to retrieve them for.
        required_metrics : list[MetricClass]
            The metric classes that have to be present.

        Returns
        -------
        Result[list[MetricResultContainer], RunMetricMissingError]
            Success with one container per run, ordered by repetition. Failure if a
            required metric is not configured on the benchmark at all, or the algorithm
            never ran on the model - then there is nothing that could be missing.
        """
        for metric_cls in required_metrics:
            if metric_cls not in self._metric_names:
                return Failure(RunMetricMissingError(metric_cls.__name__, self.benchmark.name))

        if not required_metrics:
            return Success([])

        repetitions = self._runs.get((algorithm_name, model_name))
        if not repetitions:
            return Failure(RunMetricMissingError(required_metrics[0].__name__, self.benchmark.name))

        return Success(
            [self._container(model_name, algorithm_name, repetition, required_metrics) for repetition in repetitions]
        )

    def _container(
        self,
        model_name: ModelName,
        algorithm_name: AlgorithmName,
        repetition: int,
        required_metrics: list[MetricClass],
    ) -> MetricResultContainer:
        """Return the container of one run: the values it has and the ones it lacks."""
        data: dict[MetricClass, dict[MetricName, MetricComputed]] = {}
        missing: dict[MetricClass, tuple[MetricName, ...]] = {}

        for metric_cls in required_metrics:
            computed = self._lookup_map.get((metric_cls, algorithm_name, model_name), {}).get(repetition, {})
            for metric_name in self._metric_names[metric_cls]:
                if metric_name in computed:
                    data.setdefault(metric_cls, {})[metric_name] = computed[metric_name]
                else:
                    missing[metric_cls] = (*missing.get(metric_cls, ()), metric_name)

        return MetricResultContainer.model_construct(data=data, missing=missing, repetition=repetition)
