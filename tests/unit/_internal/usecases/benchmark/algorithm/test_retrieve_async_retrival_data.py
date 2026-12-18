from unittest.mock import MagicMock, call

import pytest
from returns.maybe import Maybe, Nothing, Some
from returns.pipeline import is_successful
from returns.result import Failure, Result, Success

from luna_bench import MapperContainer  # type: ignore[attr-defined]
from luna_bench._internal.domain_models import AlgorithmResultDomain
from luna_bench._internal.domain_models.arbitrary_data_domain import ArbitraryDataDomain
from luna_bench._internal.usecases.benchmark import AlgorithmRetrieveAsyncRetrivalDataUcImpl
from luna_bench._internal.usecases.benchmark.protocols import (
    BackgroundRetrieveAlgorithmAsyncUc,
)
from luna_bench.custom import BaseAlgorithmAsync
from luna_bench.entities import JobStatus
from luna_bench.entities.algorithm_result_entity import AlgorithmResultEntity
from luna_bench.entities.benchmark_entity import BenchmarkEntity
from luna_bench.errors.dao.data_not_exist_error import DataNotExistError
from luna_bench.errors.model_decoding_error import ModelDecodingError
from luna_bench.errors.run_errors.run_algorithm_runtime_error import RunAlgorithmRuntimeError
from luna_bench.errors.unknown_error import UnknownLunaBenchError
from tests.unit.fixtures.mock_database import SetupBenchmark


class TestRetrieveAsyncRetrivalData:
    @classmethod
    def _configure_benchmark(
        cls,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> BenchmarkEntity:
        benchmark_result = mapper.benchmark_mapper().to_user_model(setup_benchmark.benchmark)
        assert is_successful(benchmark_result), "Failed to load benchmark"
        benchmark = benchmark_result.unwrap()
        assert benchmark.modelset is not None, "Failed to load modelset"

        fake_result_data = AlgorithmResultEntity(
            metadata=None,
            status=JobStatus.RUNNING,
            error=None,
            solution=None,
            task_id="an id",
            retrival_data=None,
            model_id=benchmark.modelset.models[0].id,
        )

        for m in setup_benchmark.modelset.models:
            for a in setup_benchmark.benchmark.algorithms:
                with setup_benchmark.transaction as t:
                    t.algorithm.set_result(
                        m.name, a.name, AlgorithmResultDomain.model_construct(**fake_result_data.model_dump())
                    )

        for b in benchmark.algorithms:
            b.results = {"default_model": [fake_result_data.model_copy()]}
        return benchmark

    @pytest.mark.parametrize(
        ("return_values", "exp"),
        [
            ([Nothing, Some(Success(ArbitraryDataDomain()))], Success(None)),
            ([Nothing, Some(Failure(RuntimeError("an error")))], Failure("RuntimeError: an error")),
            (
                [Nothing, Some(Failure(RunAlgorithmRuntimeError(RuntimeError("an error"))))],
                Failure("RunAlgorithmRuntimeError with: RuntimeError: an error"),
            ),
            (
                [Nothing, Some(Success(None))],
                Failure("UnknownLunaBenchError with: AttributeError: 'NoneType' object has no attribute 'model_dump'"),
            ),
        ],
    )
    def test_retrieve_sync_solution(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
        return_values: list[
            Maybe[
                Result[
                    ArbitraryDataDomain,
                    ModelDecodingError | DataNotExistError | UnknownLunaBenchError | RunAlgorithmRuntimeError,
                ]
            ]
        ],
        exp: Result[None, str],
    ) -> None:
        benchmark = TestRetrieveAsyncRetrivalData._configure_benchmark(
            setup_benchmark=setup_benchmark,
            mapper=mapper,
        )
        mock_bg_retrieval = MagicMock(spec=BackgroundRetrieveAlgorithmAsyncUc)
        mock_bg_retrieval.side_effect = return_values

        uc = AlgorithmRetrieveAsyncRetrivalDataUcImpl(
            background_retrieve_async=mock_bg_retrieval,
            transaction=setup_benchmark.transaction,
        )

        retrieved = [r.unwrap() for r in uc(benchmark=benchmark)]

        assert retrieved == [
            (a, a.results["default_model"][0])
            for a in benchmark.algorithms
            if isinstance(a.algorithm, BaseAlgorithmAsync) and is_successful(exp)
        ]

        # Check user model set correct
        for a in benchmark.algorithms:
            if is_successful(exp):
                if isinstance(a.algorithm, BaseAlgorithmAsync):
                    assert a.results["default_model"][0].solution is None
                    assert a.results["default_model"][0].retrival_data == return_values[1].unwrap().unwrap()
                    assert a.results["default_model"][0].status is JobStatus.RUNNING
                else:
                    assert a.results["default_model"][0].solution is None
                    assert a.results["default_model"][0].retrival_data is None
                    assert a.results["default_model"][0].status is JobStatus.RUNNING
            else:
                if isinstance(a.algorithm, BaseAlgorithmAsync):
                    assert a.results["default_model"][0].solution is None
                    assert a.results["default_model"][0].retrival_data is None
                    assert a.results["default_model"][0].status is JobStatus.FAILED
                    assert a.results["default_model"][0].error == exp.failure()
                else:
                    assert a.results["default_model"][0].solution is None
                    assert a.results["default_model"][0].retrival_data is None
                    assert a.results["default_model"][0].status is JobStatus.RUNNING

    @pytest.mark.parametrize("ready", [True, False])
    def test_no_wait_checks_each_result_once(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
        monkeypatch: pytest.MonkeyPatch,
        *,
        ready: bool,
    ) -> None:
        """With ``wait=False`` every missing result is looked up once: no requeue and no sleep.

        This is the mode used before the consumer has started. A result that is not in the
        store yet cannot arrive, so waiting for it would never end.
        """
        benchmark = TestRetrieveAsyncRetrivalData._configure_benchmark(
            setup_benchmark=setup_benchmark,
            mapper=mapper,
        )
        async_results = [
            r
            for a in benchmark.algorithms
            if isinstance(a.algorithm, BaseAlgorithmAsync)
            for runs in a.results.values()
            for r in runs
        ]
        assert async_results, "The fixture needs at least one async result"

        data = ArbitraryDataDomain()
        mock_bg_retrieval = MagicMock(spec=BackgroundRetrieveAlgorithmAsyncUc)
        mock_bg_retrieval.return_value = Some(Success(data)) if ready else Nothing
        mock_sleep = MagicMock()
        monkeypatch.setattr(
            "luna_bench._internal.usecases.benchmark.algorithm.algorithm_retrieve_async_retrival_data.sleep",
            mock_sleep,
        )

        uc = AlgorithmRetrieveAsyncRetrivalDataUcImpl(
            background_retrieve_async=mock_bg_retrieval,
            transaction=setup_benchmark.transaction,
        )
        r = uc(benchmark=benchmark, wait=False)

        assert is_successful(r)
        assert mock_bg_retrieval.call_args_list == [call(res.task_id) for res in async_results]
        mock_sleep.assert_not_called()
        for res in async_results:
            assert res.status is JobStatus.RUNNING
            assert res.retrival_data == (data if ready else None)

    def test_saved_retrival_data_is_not_fetched_again(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        """Huey hands a result out only once, so a result whose data is saved must not be polled again."""
        benchmark = TestRetrieveAsyncRetrivalData._configure_benchmark(
            setup_benchmark=setup_benchmark,
            mapper=mapper,
        )
        for a in benchmark.algorithms:
            for runs in a.results.values():
                for res in runs:
                    res.retrival_data = ArbitraryDataDomain()

        mock_bg_retrieval = MagicMock(spec=BackgroundRetrieveAlgorithmAsyncUc)
        uc = AlgorithmRetrieveAsyncRetrivalDataUcImpl(
            background_retrieve_async=mock_bg_retrieval,
            transaction=setup_benchmark.transaction,
        )

        assert is_successful(uc(benchmark=benchmark))
        mock_bg_retrieval.assert_not_called()

    def test_failure_to_store_is_yielded(self, setup_benchmark: SetupBenchmark, mapper: MapperContainer) -> None:
        benchmark = self._configure_benchmark(setup_benchmark=setup_benchmark, mapper=mapper)
        benchmark.name = "missing"
        algorithm = next(a for a in benchmark.algorithms if isinstance(a.algorithm, BaseAlgorithmAsync))
        result = algorithm.results["default_model"][0]
        algorithm.results = {"default_model": [result, result.model_copy(update={"repetition": 1})]}
        mock_bg_retrieval = MagicMock(spec=BackgroundRetrieveAlgorithmAsyncUc)
        mock_bg_retrieval.return_value = Some(Success(ArbitraryDataDomain()))

        uc = AlgorithmRetrieveAsyncRetrivalDataUcImpl(
            background_retrieve_async=mock_bg_retrieval, transaction=setup_benchmark.transaction
        )
        results = list(uc(benchmark=benchmark))

        assert len(results) == len(algorithm.results["default_model"])
        assert all(isinstance(r.failure(), DataNotExistError) for r in results)

    def test_existing_retrieval_data_is_not_polled_again(
        self, setup_benchmark: SetupBenchmark, mapper: MapperContainer
    ) -> None:
        benchmark = self._configure_benchmark(setup_benchmark=setup_benchmark, mapper=mapper)
        algorithm = next(a for a in benchmark.algorithms if isinstance(a.algorithm, BaseAlgorithmAsync))
        result = algorithm.results["default_model"][0]
        result.retrival_data = ArbitraryDataDomain()
        mock_bg_retrieval = MagicMock(spec=BackgroundRetrieveAlgorithmAsyncUc)

        uc = AlgorithmRetrieveAsyncRetrivalDataUcImpl(
            background_retrieve_async=mock_bg_retrieval, transaction=setup_benchmark.transaction
        )

        assert [r.unwrap() for r in uc(benchmark=benchmark)] == [(algorithm, result)]
        mock_bg_retrieval.assert_not_called()
