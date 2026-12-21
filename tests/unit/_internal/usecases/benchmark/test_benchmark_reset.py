from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from returns.pipeline import is_successful
from returns.result import Failure, Success

from luna_bench._internal.domain_models import AlgorithmResultDomain, FeatureResultDomain, MetricResultDomain
from luna_bench._internal.usecases.benchmark.benchmark_reset import BenchmarkResetUcImpl
from luna_bench.entities import AlgorithmEntity, BenchmarkEntity, FeatureEntity, MetricEntity
from luna_bench.entities.algorithm_result_entity import AlgorithmResultEntity
from luna_bench.entities.enums import JobStatus, ResetLevel
from luna_bench.entities.feature_result_entity import FeatureResultEntity
from luna_bench.entities.metric_result_entity import MetricResultEntity
from luna_bench.errors.dao.data_not_exist_error import DataNotExistError
from tests.unit.fixtures.mock_components import (
    AsyncReturnData,
    MockAlgorithm,
    MockAsyncAlgorithm,
    MockFeature,
    MockMetric,
)
from tests.utils.luna_model import simple_model

if TYPE_CHECKING:
    from collections.abc import Generator

    from huey import MemoryHuey
    from luna_model import Model
    from returns.result import Result

    from luna_bench._internal.dao import DaoTransaction
    from luna_bench._internal.usecases.usecase_container import UsecaseContainer
    from tests.unit.fixtures.mock_database import SetupBenchmark


@pytest.fixture()
def real_huey(bg_algorithm_runner: MagicMock, monkeypatch: pytest.MonkeyPatch) -> tuple[MemoryHuey, list[str]]:
    """Run async algorithms through a real in-memory Huey queue instead of the mocked runner.

    Tasks stay queued until the consumer starts, as in the persistent queue of an interrupted run.
    Returns the queue and the names of the models every executed task submitted.
    """
    from contextlib import contextmanager

    from huey import MemoryHuey

    from luna_bench import _bg_task_container
    from luna_bench._internal.background_tasks.huey.huey_algorithm_runner import HueyAlgorithmRunner
    from luna_bench._internal.background_tasks.huey.huey_background_task_client import HueyBackgroundTaskClient

    huey = MemoryHuey()
    monkeypatch.setattr(HueyBackgroundTaskClient, "_huey", huey)
    monkeypatch.setattr(HueyAlgorithmRunner, "_async_task", None)
    for method in ("run_async", "retrieve_task_result", "revoke_tasks"):
        monkeypatch.setattr(getattr(bg_algorithm_runner, method), "side_effect", getattr(HueyAlgorithmRunner, method))

    @contextmanager
    def consumer() -> Generator[None]:
        while task := huey.dequeue():
            huey.execute(task)
        yield

    monkeypatch.setattr(_bg_task_container.bg_task_client().consumer, "side_effect", consumer)

    submissions: list[str] = []
    run_async = MockAsyncAlgorithm.run_async

    def submit(self: MockAsyncAlgorithm, model: Model) -> AsyncReturnData:
        submissions.append(model.name)
        return run_async(self, model)

    monkeypatch.setattr(MockAsyncAlgorithm, "run_async", submit)
    return huey, submissions


def _algo(name: str, status: JobStatus) -> AlgorithmEntity:
    return AlgorithmEntity(
        name=name,
        algorithm=MockAlgorithm(),
        results={
            "model1": [
                AlgorithmResultEntity.model_construct(
                    metadata=None,
                    status=status,
                    error=None,
                    solution=None,
                    task_id=None,
                    retrival_data=None,
                    model_id=0,
                    repetition=0,
                )
            ]
        },
    )


def _feature(name: str, status: JobStatus) -> FeatureEntity:
    return FeatureEntity(
        name=name,
        feature=MockFeature(),
        results={
            "model1": FeatureResultEntity.model_construct(
                processing_time_ms=0,
                model_name="model1",
                status=status,
                error=None,
                result=None,
            )
        },
    )


def _metric(name: str, status: JobStatus) -> MetricEntity:
    return MetricEntity(
        name=name,
        metric=MockMetric(),
        results={
            "model1": {
                "algo1": [
                    MetricResultEntity.model_construct(
                        processing_time_ms=0,
                        model_name="model1",
                        algorithm_name="algo1",
                        repetition=0,
                        status=status,
                        error=None,
                        result=None,
                    )
                ]
            }
        },
    )


def _entity(name: str) -> BenchmarkEntity:
    return BenchmarkEntity(
        name=name,
        modelset=None,
        features=[FeatureEntity(name="f", feature=MockFeature(), results={})],
        algorithms=[AlgorithmEntity(name="a", algorithm=MockAlgorithm(), results={})],
        metrics=[MetricEntity(name="m", metric=MockMetric(), results={})],
        plots=[],
    )


class TestBenchmarkReset:
    @pytest.mark.parametrize(
        "benchmark_name",
        ["existing", "non-existing"],
    )
    def test_all_reset(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
        benchmark_name: str,
    ) -> None:
        if benchmark_name == "non-existing":
            result = usecase.benchmark_reset_uc()(_entity("non-existing"), mode=ResetLevel.ALL)
            assert is_successful(result)
            return

        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            benchmark_name,
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.DONE,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )
        tx.feature.set_result(
            benchmark_name,
            "existing",
            FeatureResultDomain.model_construct(
                processing_time_ms=100,
                model_name=setup_benchmark.model_name,
                result=None,
                status=JobStatus.DONE,
                error=None,
            ),
        )
        tx.metric.set_result(
            benchmark_name,
            "existing",
            MetricResultDomain.model_construct(
                processing_time_ms=100,
                model_name=setup_benchmark.model_name,
                algorithm_name="existing",
                result=None,
                status=JobStatus.DONE,
                error=None,
            ),
        )

        entity = usecase.benchmark_load_uc()(benchmark_name).unwrap()
        assert len(entity.algorithms[0].results) > 0

        result = usecase.benchmark_reset_uc()(entity, mode=ResetLevel.ALL)
        assert is_successful(result)

        reloaded = usecase.benchmark_load_uc()(benchmark_name).unwrap()
        for a in reloaded.algorithms:
            assert len(a.results) == 0
        for f in reloaded.features:
            assert len(f.results) == 0
        for m in reloaded.metrics:
            assert len(m.results) == 0

    def test_unfinished_reset(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.FAILED,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )
        tx.metric.set_result(
            "existing",
            "existing",
            MetricResultDomain.model_construct(
                processing_time_ms=100,
                model_name=setup_benchmark.model_name,
                algorithm_name="existing",
                result=None,
                status=JobStatus.DONE,
                error=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(entity.algorithms[0].results) > 0

        result = usecase.benchmark_reset_uc()(entity, mode=ResetLevel.UNFINISHED)
        assert is_successful(result)

        reloaded = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(reloaded.algorithms[0].results) == 0
        assert len(reloaded.metrics[0].results) == 0

    def test_unfinished_reset_clears_failed_metric(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.DONE,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )
        tx.metric.set_result(
            "existing",
            "existing",
            MetricResultDomain.model_construct(
                processing_time_ms=100,
                model_name=setup_benchmark.model_name,
                algorithm_name="existing",
                result=None,
                status=JobStatus.FAILED,
                error=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(entity.algorithms[0].results) > 0
        assert len(entity.metrics[0].results) > 0

        result = usecase.benchmark_reset_uc()(entity, mode=ResetLevel.UNFINISHED)
        assert is_successful(result)

        reloaded = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(reloaded.algorithms[0].results) > 0
        assert len(reloaded.metrics[0].results) == 0

    def test_unfinished_reset_noop_when_all_done(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.DONE,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(entity.algorithms[0].results) > 0

        result = usecase.benchmark_reset_uc()(entity, mode=ResetLevel.UNFINISHED)
        assert is_successful(result)

        reloaded = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(reloaded.algorithms[0].results) > 0

    def test_failed_reset_keeps_the_repetitions_that_finished(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        """The point of repeating a stochastic solver: a failed run costs only that run."""
        tx = setup_benchmark.transaction
        for repetition, status in enumerate((JobStatus.DONE, JobStatus.FAILED, JobStatus.DONE)):
            tx.algorithm.set_result(
                "existing",
                "existing",
                AlgorithmResultDomain.model_construct(
                    model_id=setup_benchmark.model_metadata.id,
                    repetition=repetition,
                    status=status,
                    error=None,
                    task_id=None,
                    retrival_data=None,
                ),
            )
            tx.metric.set_result(
                "existing",
                "existing",
                MetricResultDomain.model_construct(
                    processing_time_ms=100,
                    model_name=setup_benchmark.model_name,
                    algorithm_name="existing",
                    repetition=repetition,
                    result=None,
                    status=JobStatus.DONE,
                    error=None,
                ),
            )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        result = usecase.benchmark_reset_uc()(entity, mode=ResetLevel.FAILED)
        assert is_successful(result)

        reloaded = usecase.benchmark_load_uc()("existing").unwrap()
        runs = reloaded.algorithms[0].results[setup_benchmark.model_name]
        assert [r.repetition for r in runs] == [0, 2]

        # The metric computed on the run that went is gone with it; the other two stay.
        metric_results = reloaded.metrics[0].results[setup_benchmark.model_name]["existing"]
        assert [r.repetition for r in metric_results] == [0, 2]

    def test_failed_reset_keeps_the_models_that_solved(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        """The same holds across models: one failure does not undo the rest of the entry."""
        tx = setup_benchmark.transaction
        second = simple_model("second_model")
        second_model_id = tx.model.get_or_create(
            model_name="second_model", model_hash=hash(second), binary=second.encode()
        ).unwrap()
        tx.modelset.add_model(modelset_name=setup_benchmark.modelset_name, model_id=second_model_id.id)

        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.DONE,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=second_model_id.id,
                status=JobStatus.FAILED,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        assert is_successful(usecase.benchmark_reset_uc()(entity, mode=ResetLevel.FAILED))

        reloaded = usecase.benchmark_load_uc()("existing").unwrap()
        assert list(reloaded.algorithms[0].results) == [setup_benchmark.model_name]

    def test_failed_reset(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.FAILED,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )
        tx.feature.set_result(
            "existing",
            "existing",
            FeatureResultDomain.model_construct(
                processing_time_ms=100,
                model_name=setup_benchmark.model_name,
                result=None,
                status=JobStatus.DONE,
                error=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(entity.algorithms[0].results) > 0
        assert len(entity.features[0].results) > 0

        result = usecase.benchmark_reset_uc()(entity, mode=ResetLevel.FAILED)
        assert is_successful(result)

        reloaded = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(reloaded.algorithms[0].results) == 0
        assert len(reloaded.features[0].results) > 0

    def test_failed_reset_noop_when_nothing_failed(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.DONE,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(entity.algorithms[0].results) > 0

        result = usecase.benchmark_reset_uc()(entity, mode=ResetLevel.FAILED)
        assert is_successful(result)

        reloaded = usecase.benchmark_load_uc()("existing").unwrap()
        assert len(reloaded.algorithms[0].results) > 0

    def test_reset_via_benchmark_class(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        from luna_bench import Benchmark

        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.DONE,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        bench = Benchmark.model_validate(entity, from_attributes=True)
        assert len(bench.algorithms[0].results) > 0

        bench.reset(mode="All")
        assert len(bench.algorithms[0].results) == 0

    def test_reset_non_existing_via_benchmark_class(
        self,
        usecase: UsecaseContainer,  # noqa: ARG002
        setup_benchmark: SetupBenchmark,  # noqa: ARG002
    ) -> None:
        from luna_bench import Benchmark

        entity = BenchmarkEntity(
            name="existing",
            modelset=None,
            algorithms=[
                AlgorithmEntity(
                    name="no_such_algo",
                    algorithm=MockAlgorithm(),
                    results={},
                )
            ],
            features=[
                FeatureEntity(
                    name="no_such_feature",
                    feature=MockFeature(),
                    results={},
                )
            ],
            metrics=[
                MetricEntity(
                    name="no_such_metric",
                    metric=MockMetric(),
                    results={},
                )
            ],
            plots=[],
        )
        bench = Benchmark.model_validate(entity, from_attributes=True)
        # Components have no results — reset is a no-op, not an error
        bench.reset(mode="All")
        assert len(bench.algorithms[0].results) == 0

    def test_retry_uncompleted_via_benchmark_class(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        from luna_bench import Benchmark

        tx = setup_benchmark.transaction
        tx.algorithm.set_result(
            "existing",
            "existing",
            AlgorithmResultDomain.model_construct(
                model_id=setup_benchmark.model_metadata.id,
                status=JobStatus.FAILED,
                error=None,
                task_id=None,
                retrival_data=None,
            ),
        )

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        bench = Benchmark.model_validate(entity, from_attributes=True)
        assert len(bench.algorithms[0].results) > 0

        bench.run(retry_uncompleted=True)

    @pytest.mark.parametrize(("retry", "saved"), [(True, True), (True, False), (False, True)])
    def test_resume_async_submission(
        self, bg_algorithm_runner: MagicMock, rest_db_each_time: DaoTransaction, *, retry: bool, saved: bool
    ) -> None:
        from luna_bench import Benchmark
        from luna_bench._internal.domain_models.arbitrary_data_domain import ArbitraryDataDomain

        bench = Benchmark.create("resume")
        bench.add_model(simple_model("case"))
        bench.add_algorithm("async", MockAsyncAlgorithm())
        assert bench.modelset is not None
        data = ArbitraryDataDomain.model_validate({"model_name": "case"})
        rest_db_each_time.algorithm.set_result(
            bench.name,
            "async",
            AlgorithmResultDomain(
                model_id=bench.modelset.models[0].id,
                status=JobStatus.RUNNING,
                error=None,
                task_id="original-task",
                retrival_data=data if saved else None,
            ),
        ).unwrap()

        bg_algorithm_runner.retrieve_task_result.return_value = Success(AsyncReturnData(model_name="case"))
        Benchmark.load(bench.name).run(retry_uncompleted=retry)

        bg_algorithm_runner.run_async.assert_not_called()
        if saved:
            bg_algorithm_runner.retrieve_task_result.assert_not_called()
        else:
            bg_algorithm_runner.retrieve_task_result.assert_called_once_with("original-task")
        run = Benchmark.load(bench.name).get_algorithm("async").results["case"][0]
        assert run.status == JobStatus.DONE
        assert run.task_id == "original-task"
        assert run.retrival_data == data

    def test_resume_async_without_huey_result_resubmits_once(
        self, bg_algorithm_runner: MagicMock, rest_db_each_time: DaoTransaction
    ) -> None:
        """A job that left nothing in Huey cannot be recovered and is submitted again exactly once.

        This is the case when the run was stopped before the consumer ran the task: the
        result is marked failed while resuming, cleared by the reset, and queued anew.
        """
        from unittest.mock import call

        from luna_bench import Benchmark

        bench = Benchmark.create("resume-lost")
        bench.add_model(simple_model("case"))
        bench.add_algorithm("async", MockAsyncAlgorithm())
        assert bench.modelset is not None
        rest_db_each_time.algorithm.set_result(
            bench.name,
            "async",
            AlgorithmResultDomain(
                model_id=bench.modelset.models[0].id,
                status=JobStatus.RUNNING,
                error=None,
                task_id="lost-task",
                retrival_data=None,
            ),
        ).unwrap()

        bg_algorithm_runner.run_async.return_value = "new-task"
        # Nothing for the lost task while resuming; the new task delivers once the consumer runs.
        bg_algorithm_runner.retrieve_task_result.side_effect = [None, Success(AsyncReturnData(model_name="case"))]
        Benchmark.load(bench.name).run(retry_uncompleted=True)

        bg_algorithm_runner.run_async.assert_called_once()
        assert bg_algorithm_runner.retrieve_task_result.call_args_list == [call("lost-task"), call("new-task")]
        runs = Benchmark.load(bench.name).get_algorithm("async").results["case"]
        assert len(runs) == 1
        assert runs[0].status == JobStatus.DONE
        assert runs[0].task_id == "new-task"
        assert runs[0].error is None

    @staticmethod
    def _interrupted_async_run(transaction: DaoTransaction, huey: MemoryHuey, *, executed: bool) -> str:
        """Leave a RUNNING async result as an interrupted run does; return the benchmark name.

        Its task is still queued in Huey, or with ``executed`` already run by the consumer.
        """
        from luna_bench import Benchmark, _bg_task_container

        bench = Benchmark.create("interrupted")
        bench.add_model(simple_model("case"))
        bench.add_algorithm("async", MockAsyncAlgorithm())
        assert bench.modelset is not None
        model_id = bench.modelset.models[0].id
        task_id = _bg_task_container.bg_algorithm_runner().run_async(MockAsyncAlgorithm(), model_id, "async")
        if executed:
            huey.execute(huey.dequeue())
        transaction.algorithm.set_result(
            bench.name,
            "async",
            AlgorithmResultDomain(
                model_id=model_id, status=JobStatus.RUNNING, error=None, task_id=task_id, retrival_data=None
            ),
        ).unwrap()
        return bench.name

    def test_resume_async_does_not_resubmit_a_task_still_queued(
        self, real_huey: tuple[MemoryHuey, list[str]], rest_db_each_time: DaoTransaction
    ) -> None:
        """A task the consumer never ran is still in Huey's queue; queueing it again sends the job twice."""
        from luna_bench import Benchmark

        huey, submissions = real_huey
        name = self._interrupted_async_run(rest_db_each_time, huey, executed=False)

        Benchmark.load(name).run(retry_uncompleted=True)

        assert submissions == ["case"]

    def test_resume_async_keeps_the_huey_result_when_storing_it_fails(
        self,
        real_huey: tuple[MemoryHuey, list[str]],
        rest_db_each_time: DaoTransaction,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A failed write while resuming must not lose the result read from Huey, or the next retry resubmits."""
        from luna_bench import Benchmark
        from luna_bench._internal.dao.algorithm_sql_dao import AlgorithmSqlDao
        from luna_bench.errors.unknown_error import UnknownLunaBenchError

        huey, submissions = real_huey
        name = self._interrupted_async_run(rest_db_each_time, huey, executed=True)

        set_result = AlgorithmSqlDao.set_result
        failing_writes = iter(range(2))  # storing the retrieval data, then storing the error

        def locked_once(
            benchmark_name: str, algorithm_name: str, result: AlgorithmResultDomain
        ) -> Result[None, DataNotExistError | UnknownLunaBenchError]:
            if next(failing_writes, None) is not None:
                return Failure(UnknownLunaBenchError(RuntimeError("database is locked")))
            return set_result(benchmark_name, algorithm_name, result)

        monkeypatch.setattr(AlgorithmSqlDao, "set_result", staticmethod(locked_once))
        with contextlib.suppress(RuntimeError):
            Benchmark.load(name).run(retry_uncompleted=True)
        monkeypatch.setattr(AlgorithmSqlDao, "set_result", staticmethod(set_result))

        Benchmark.load(name).run(retry_uncompleted=True)

        assert submissions == ["case"]

    def test_reset_preserves_live_modelset_handle(
        self,
        usecase: UsecaseContainer,
        setup_benchmark: SetupBenchmark,
    ) -> None:
        from luna_bench import Benchmark, ModelSet

        entity = usecase.benchmark_load_uc()("existing").unwrap()
        bench = Benchmark.model_validate(entity, from_attributes=True)
        bench.set_modelset(ModelSet.load(setup_benchmark.modelset_name))
        assert isinstance(bench.modelset, ModelSet)

        bench.reset(mode="All")

        # The live handle survives the refresh, so add_model keeps working.
        assert isinstance(bench.modelset, ModelSet)
        bench.add_model(simple_model("new_model"))
        assert "new_model" in {m.name for m in bench.modelset.models}


class TestGetResetComponentNames:
    """Unit tests for ``BenchmarkResetUcImpl._get_reset_component_names``."""

    @pytest.mark.parametrize(
        ("mode", "algorithms", "features", "metrics", "exp_algos", "exp_feats", "exp_metrics"),
        [
            pytest.param(
                ResetLevel.ALL,
                [_algo("a", JobStatus.DONE)],
                [_feature("f", JobStatus.DONE)],
                [_metric("m", JobStatus.DONE)],
                ["a"],
                ["f"],
                ["m"],
                id="all-returns-all",
            ),
            pytest.param(
                ResetLevel.ALL,
                [AlgorithmEntity(name="a", algorithm=MockAlgorithm(), results={})],
                [FeatureEntity(name="f", feature=MockFeature(), results={})],
                [MetricEntity(name="m", metric=MockMetric(), results={})],
                [],
                [],
                [],
                id="all-empty-results-nothing",
            ),
            pytest.param(
                ResetLevel.UNFINISHED,
                [
                    _algo("done", JobStatus.DONE),
                    _algo("failed", JobStatus.FAILED),
                    _algo("created", JobStatus.CREATED),
                ],
                [_feature("f", JobStatus.DONE)],
                [_metric("m", JobStatus.DONE)],
                ["failed", "created"],
                [],
                [],  # the metric is DONE; what it computed from a cleared run goes with it
                id="unfinished-returns-only-non-done",
            ),
            pytest.param(
                ResetLevel.UNFINISHED,
                [_algo("a", JobStatus.DONE)],
                [_feature("f", JobStatus.DONE)],
                [_metric("m", JobStatus.DONE)],
                [],
                [],
                [],
                id="unfinished-noop-when-all-done",
            ),
            pytest.param(
                ResetLevel.FAILED,
                [
                    _algo("done", JobStatus.DONE),
                    _algo("failed", JobStatus.FAILED),
                ],
                [_feature("failed_f", JobStatus.FAILED)],
                [_metric("m", JobStatus.FAILED)],
                ["failed"],
                ["failed_f"],
                ["m"],
                id="failed-returns-only-failed",
            ),
            pytest.param(
                ResetLevel.FAILED,
                [_algo("failed", JobStatus.FAILED)],
                [_feature("f", JobStatus.DONE)],
                [_metric("m", JobStatus.DONE)],
                ["failed"],
                [],
                # Not selected on its own status - it is cleared only if the run it was
                # computed on is one of the ones deleted, which happens per row.
                [],
                id="failed-metric-not-selected-when-done",
            ),
            pytest.param(
                ResetLevel.FAILED,
                [_algo("a", JobStatus.DONE)],
                [_feature("f", JobStatus.DONE)],
                [_metric("m", JobStatus.DONE)],
                [],
                [],
                [],
                id="failed-noop-when-nothing-failed",
            ),
        ],
    )
    def test_get_reset_component_names(
        self,
        mode: ResetLevel,
        algorithms: list[AlgorithmEntity],
        features: list[FeatureEntity],
        metrics: list[MetricEntity],
        exp_algos: list[str],
        exp_feats: list[str],
        exp_metrics: list[str],
    ) -> None:
        entity = BenchmarkEntity(
            name="test",
            modelset=None,
            algorithms=algorithms,
            features=features,
            metrics=metrics,
            plots=[],
        )
        algos, feats, mets = BenchmarkResetUcImpl._get_reset_component_names(entity, mode)
        assert algos == exp_algos
        assert feats == exp_feats
        assert mets == exp_metrics


class TestBenchmarkResetFailures:
    """A failing removal is logged per component and reported as the last error."""

    @staticmethod
    def _uc_with_failing_transaction(failure: DataNotExistError) -> BenchmarkResetUcImpl:
        dao = MagicMock()
        dao.algorithm.remove_result.return_value = Failure(failure)
        dao.metric.remove_result.return_value = Failure(failure)
        dao.feature.remove_result.return_value = Failure(failure)

        transaction = MagicMock()
        transaction.__enter__.return_value = dao
        transaction.__exit__.return_value = False

        return BenchmarkResetUcImpl(transaction=transaction)

    def test_failures_in_every_component_are_reported(self, caplog: pytest.LogCaptureFixture) -> None:
        failure = DataNotExistError()
        uc = self._uc_with_failing_transaction(failure)
        entity = BenchmarkEntity(
            name="test",
            modelset=None,
            algorithms=[_algo("a", JobStatus.FAILED)],
            features=[_feature("f", JobStatus.FAILED)],
            metrics=[_metric("m", JobStatus.FAILED)],
            plots=[],
        )

        with caplog.at_level(logging.WARNING):
            result = uc(entity, mode=ResetLevel.ALL)

        assert not is_successful(result)
        assert result.failure() is failure
        assert "Failed to reset algorithm 'a'" in caplog.text
        assert "Failed to reset metric 'm'" in caplog.text
        assert "Failed to reset feature 'f'" in caplog.text

    def test_nothing_to_reset_succeeds_without_touching_the_transaction(self) -> None:
        uc = self._uc_with_failing_transaction(DataNotExistError())
        entity = BenchmarkEntity(name="test", modelset=None, algorithms=[], features=[], metrics=[], plots=[])

        assert is_successful(uc(entity, mode=ResetLevel.ALL))
