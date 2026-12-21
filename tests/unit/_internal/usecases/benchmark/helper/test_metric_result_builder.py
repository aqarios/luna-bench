from __future__ import annotations

from typing import ClassVar, cast

import pytest
from returns.pipeline import is_successful

from luna_bench._internal.usecases.benchmark.helper.metric_result_builder import MetricResultBuilder
from luna_bench.custom import BaseMetric
from luna_bench.custom.base_results.metric_result import MetricResult
from luna_bench.entities import AlgorithmEntity, AlgorithmResultEntity, BenchmarkEntity, JobStatus, MetricEntity
from luna_bench.errors.run_errors.run_metric_missing_error import RunMetricMissingError
from tests.unit.fixtures.mock_components import MockAlgorithm, MockMetric
from tests.unit.fixtures.mock_entities import make_metric_entity


class TestMetricResultBuilder:
    class MockMetric2(BaseMetric[MetricResult]):
        registered_id: ClassVar[str] = "mock_metric_2"

        def run(self, _solution: object, _feature_results: object) -> MetricResult:
            return MetricResult()

    @staticmethod
    def _make_benchmark(metrics: list[MetricEntity]) -> BenchmarkEntity:
        return BenchmarkEntity(
            name="test_bench",
            modelset=None,
            features=[],
            algorithms=[],
            metrics=metrics,
            plots=[],
        )

    @pytest.mark.parametrize(
        "metrics",
        [
            [],
            [make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}))],
            [make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}), ("algo_1", "model_2", {"value": 2}))],
            [
                make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1})),
                make_metric_entity("metric_b", ("algo_1", "model_1", {"value": 2})),
            ],
            [
                make_metric_entity(
                    "metric_a", ("algo_1", "model_1", {"value": 1}), ("algo_1", "model_2", {"value": 2})
                ),
                make_metric_entity(
                    "metric_b", ("algo_1", "model_1", {"value": 3}), ("algo_1", "model_2", {"value": 4})
                ),
            ],
        ],
    )
    def test_init_builds_lookup_map(self, metrics: list[MetricEntity]) -> None:
        benchmark = self._make_benchmark(metrics)
        builder = MetricResultBuilder(benchmark)

        assert builder.benchmark is benchmark
        assert isinstance(builder._lookup_map, dict)

    def test_results_success(self) -> None:
        metric = make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}))
        builder = MetricResultBuilder(self._make_benchmark([metric]))
        result = builder.results("model_1", "algo_1", [MockMetric])

        assert is_successful(result)

    def test_results_missing_model(self) -> None:
        metric = make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}))
        builder = MetricResultBuilder(self._make_benchmark([metric]))
        result = builder.results("missing", "algo_1", [MockMetric])

        assert not is_successful(result)
        assert isinstance(result.failure(), RunMetricMissingError)

    def test_results_missing_algorithm(self) -> None:
        metric = make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}))
        builder = MetricResultBuilder(self._make_benchmark([metric]))
        result = builder.results("model_1", "missing_algo", [MockMetric])

        assert not is_successful(result)
        assert isinstance(result.failure(), RunMetricMissingError)

    def test_results_missing_metric_class(self) -> None:
        metric = make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}))
        builder = MetricResultBuilder(self._make_benchmark([metric]))
        result = builder.results("model_1", "algo_1", [self.MockMetric2])

        assert not is_successful(result)
        assert isinstance(result.failure(), RunMetricMissingError)

    def test_results_empty_benchmark(self) -> None:
        builder = MetricResultBuilder(self._make_benchmark([]))
        result = builder.results("model_1", "algo_1", [MockMetric])

        assert not is_successful(result)

    @pytest.mark.parametrize(
        ("num_metrics", "num_models", "num_algos"), [(1, 1, 1), (3, 1, 1), (1, 5, 1), (1, 1, 3), (5, 5, 3)]
    )
    def test_lookup_map_size(self, num_metrics: int, num_models: int, num_algos: int) -> None:
        metrics = [
            make_metric_entity(
                f"metric_{i}",
                *[
                    (f"algo_{a}", f"model_{m}", cast("dict[str, object]", {"value": i * 100 + a * 10 + m}))
                    for a in range(num_algos)
                    for m in range(num_models)
                ],
            )
            for i in range(num_metrics)
        ]
        builder = MetricResultBuilder(self._make_benchmark(metrics))

        expected = num_models * num_algos if (num_metrics > 0 and num_models > 0 and num_algos > 0) else 0
        assert len(builder._lookup_map) == expected
        for inner in builder._lookup_map.values():
            # One repetition, holding every metric of the class by name - all of them,
            # not just the last one, which is what a run is checked against.
            assert len(inner) == 1
            assert len(inner[0]) == num_metrics
            assert all(len(computed) == 2 for computed in inner[0].values())

    def test_one_container_per_repetition(self) -> None:
        """An algorithm run more than once is looked up as one container per run."""
        metric = make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}), repetitions=3)
        builder = MetricResultBuilder(self._make_benchmark([metric]))

        containers = builder.results("model_1", "algo_1", [MockMetric]).unwrap()

        assert [c.repetition for c in containers] == [0, 1, 2]
        assert all(c.get(MockMetric, "metric_a").model_dump()["value"] == 1 for c in containers)

    def test_results_multiple_calls_independent(self) -> None:
        metric = make_metric_entity("metric_a", ("algo_1", "model_1", {"value": 1}))
        builder = MetricResultBuilder(self._make_benchmark([metric]))

        r1 = builder.results("model_1", "algo_1", [MockMetric]).unwrap()
        r2 = builder.results("model_1", "algo_1", [MockMetric]).unwrap()

        assert r1 is not r2

    @pytest.mark.parametrize(
        ("models", "algorithms", "query_model", "query_algo", "should_succeed"),
        [
            (["model_1"], ["algo_1"], "model_1", "algo_1", True),
            (["model_1"], ["algo_1"], "model_2", "algo_1", False),
            (["model_1"], ["algo_1"], "model_1", "algo_2", False),
            (["model_1", "model_2"], ["algo_1"], "model_1", "algo_1", True),
            (["model_1", "model_2"], ["algo_1"], "model_2", "algo_1", True),
            (["model_1", "model_2"], ["algo_1"], "model_3", "algo_1", False),
            (["model_1"], ["algo_1", "algo_2"], "model_1", "algo_1", True),
            (["model_1"], ["algo_1", "algo_2"], "model_1", "algo_2", True),
            (["model_1"], ["algo_1", "algo_2"], "model_1", "algo_3", False),
        ],
    )
    def test_results_availability(
        self,
        *,
        models: list[str],
        algorithms: list[str],
        query_model: str,
        query_algo: str,
        should_succeed: bool,
    ) -> None:
        metric = make_metric_entity(
            "metric_a",
            *[
                (algo, model, cast("dict[str, object]", {"value": hash((algo, model))}))
                for algo in algorithms
                for model in models
            ],
        )
        builder = MetricResultBuilder(self._make_benchmark([metric]))
        result = builder.results(query_model, query_algo, [MockMetric])

        assert is_successful(result) == should_succeed


def _algorithm(name: str, statuses: dict[str, list[JobStatus]]) -> AlgorithmEntity:
    """Create an algorithm whose runs on every model ended with the given statuses, one per repetition."""
    return AlgorithmEntity(
        name=name,
        algorithm=MockAlgorithm(),
        repetitions=max(len(s) for s in statuses.values()),
        results={
            model_name: [
                AlgorithmResultEntity(
                    metadata=None,
                    status=status,
                    error="too many qubits" if status == JobStatus.FAILED else None,
                    solution=None,
                    task_id=None,
                    retrival_data=None,
                    model_id=0,
                    repetition=repetition,
                )
                for repetition, status in enumerate(model_statuses)
            ]
            for model_name, model_statuses in statuses.items()
        },
    )


def _builder(metrics: list[MetricEntity], algorithms: list[AlgorithmEntity]) -> MetricResultBuilder:
    return MetricResultBuilder(
        BenchmarkEntity(name="test_bench", modelset=None, features=[], algorithms=algorithms, metrics=metrics, plots=[])
    )


class TestMissingRuns:
    """A run without a metric value gets a container that lists the value as missing (#131)."""

    def test_a_failed_run_is_listed_as_missing(self) -> None:
        """Run 0 has its value, run 1 failed - both are handed on, run 1 as missing."""
        qaoa = _algorithm("qaoa", {"model_1": [JobStatus.DONE, JobStatus.FAILED]})
        metric = make_metric_entity("metric_a", ("qaoa", "model_1", {"value": 1}))  # only repetition 0

        done, failed = _builder([metric], [qaoa]).results("model_1", "qaoa", [MockMetric]).unwrap()

        assert done.repetition == 0
        assert done.get(MockMetric, "metric_a").model_dump() == {"value": 1}
        assert done.missing == {}
        assert failed.repetition == 1
        assert failed.data == {}
        assert failed.missing == {MockMetric: ("metric_a",)}

    def test_an_algorithm_that_failed_on_every_run_is_not_left_out(self) -> None:
        """Before #131 this was a Failure, and the plot left the algorithm out entirely."""
        qaoa = _algorithm("qaoa", {"model_1": [JobStatus.FAILED, JobStatus.FAILED]})
        metric = make_metric_entity("metric_a")  # configured, but no results at all

        result = _builder([metric], [qaoa]).results("model_1", "qaoa", [MockMetric])

        assert is_successful(result)
        assert [c.missing for c in result.unwrap()] == [{MockMetric: ("metric_a",)}] * 2

    def test_an_unfinished_run_is_listed_as_missing(self) -> None:
        """A run still queued has no value either - the figure must not look complete."""
        qaoa = _algorithm("qaoa", {"model_1": [JobStatus.RUNNING]})

        (container,) = (
            _builder([make_metric_entity("metric_a")], [qaoa]).results("model_1", "qaoa", [MockMetric]).unwrap()
        )

        assert container.missing == {MockMetric: ("metric_a",)}

    def test_a_metric_that_failed_on_a_finished_run_is_listed_as_missing(self) -> None:
        exact = _algorithm("exact", {"model_1": [JobStatus.DONE]})
        metric = make_metric_entity("metric_a", ("exact", "model_1", {}), status=JobStatus.FAILED, error="boom")

        (container,) = _builder([metric], [exact]).results("model_1", "exact", [MockMetric]).unwrap()

        assert container.data == {}
        assert container.missing == {MockMetric: ("metric_a",)}

    def test_every_configured_name_of_a_class_is_checked(self) -> None:
        """One class added twice: a run lacking only the second value lists only that one."""
        exact = _algorithm("exact", {"model_1": [JobStatus.DONE]})
        first = make_metric_entity("metric_a", ("exact", "model_1", {"value": 1}))
        second = make_metric_entity("metric_b")

        (container,) = _builder([first, second], [exact]).results("model_1", "exact", [MockMetric]).unwrap()

        assert set(container.get_all(MockMetric)) == {"metric_a"}
        assert container.missing == {MockMetric: ("metric_b",)}

    def test_an_algorithm_that_never_ran_on_the_model_is_still_a_failure(self) -> None:
        """No run means nothing could be missing - that stays an error for the caller."""
        qaoa = _algorithm("qaoa", {"model_1": [JobStatus.DONE]})

        result = _builder([make_metric_entity("metric_a")], [qaoa]).results("model_2", "qaoa", [MockMetric])

        assert isinstance(result.failure(), RunMetricMissingError)
