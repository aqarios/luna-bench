from threading import Barrier, Event, Lock
from typing import TYPE_CHECKING
from unittest.mock import patch

from luna_model import Solution
from returns.pipeline import is_successful
from returns.result import Failure, Success

from luna_bench import MapperContainer  # type: ignore[attr-defined]
from luna_bench._internal.dao.algorithm_sql_dao import AlgorithmSqlDao
from luna_bench._internal.dao.model_sql_dao import ModelSqlDao
from luna_bench._internal.domain_models import AlgorithmResultDomain
from luna_bench._internal.domain_models.arbitrary_data_domain import ArbitraryDataDomain
from luna_bench._internal.usecases.benchmark import (
    AlgorithmRetrieveAsyncSolutionsUcImpl,
)
from luna_bench.configs.config import config
from luna_bench.custom import BaseAlgorithmAsync
from luna_bench.entities import AlgorithmEntity, JobStatus
from luna_bench.entities.algorithm_result_entity import AlgorithmResultEntity
from luna_bench.entities.benchmark_entity import BenchmarkEntity
from luna_bench.errors.dao.data_not_exist_error import DataNotExistError
from tests.unit.fixtures.mock_components import MockAsyncAlgorithm
from tests.unit.fixtures.mock_database import SetupBenchmark

if TYPE_CHECKING:
    from collections.abc import Iterator

    from returns.result import Result

    from luna_bench.errors.unknown_error import UnknownLunaBenchError

_solution = Solution([])


class TestRetrieveAsyncSolution:
    @classmethod
    def _configure_benchmark(
        cls,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
        retrival_data: ArbitraryDataDomain | None,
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
            retrival_data=retrival_data,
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

    @staticmethod
    def _retrieved(
        benchmark: BenchmarkEntity,
    ) -> "list[Result[tuple[AlgorithmEntity, AlgorithmResultEntity], DataNotExistError | UnknownLunaBenchError]]":
        return [
            Success((a, r))
            for a in benchmark.algorithms
            if isinstance(a.algorithm, BaseAlgorithmAsync)
            for runs in a.results.values()
            for r in runs
        ]

    def test_retrieve_async_solution(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark,
            mapper=mapper,
            retrival_data=ArbitraryDataDomain(),
        )

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(
            transaction=setup_benchmark.transaction,
        )

        r: Result[None, DataNotExistError | UnknownLunaBenchError] = uc(
            benchmark=benchmark, retrieved=self._retrieved(benchmark)
        )

        assert is_successful(r)

        # Check user model set correct
        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                solution = a.results["default_model"][0].solution
                fetch_result = MockAsyncAlgorithm().fetch_result(None, None)  # type: ignore[arg-type] # Using none for simplicity. The fake algorithm does nothing with this data anyway.
                assert solution is not None
                assert is_successful(fetch_result)
                assert solution == fetch_result.unwrap()
                assert a.results["default_model"][0].status is JobStatus.DONE
            else:
                assert a.results["default_model"][0].solution is None
                assert a.results["default_model"][0].status is JobStatus.RUNNING

    def test_metadata_travels_with_the_fetched_solution(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        """An async algorithm reports metadata by returning it next to the solution."""
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark,
            mapper=mapper,
            retrival_data=ArbitraryDataDomain(),
        )
        metadata = {"device": "qpu-7", "queue_time_s": 12.5}

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)

        with patch.object(MockAsyncAlgorithm, "fetch_result", lambda *_: Success((_solution, metadata))):
            assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                assert a.results["default_model"][0].metadata == metadata
                assert a.results["default_model"][0].status is JobStatus.DONE

    def test_a_plain_solution_is_accepted(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        """An async algorithm may return the solution itself instead of a Result."""
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with patch.object(MockAsyncAlgorithm, "fetch_result", lambda *_: _solution):
            assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                assert a.results["default_model"][0].solution == _solution
                assert a.results["default_model"][0].status is JobStatus.DONE

    def test_a_solution_without_metadata_leaves_it_empty(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        """The shape every async algorithm had before metadata existed still works."""
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark,
            mapper=mapper,
            retrival_data=ArbitraryDataDomain(),
        )

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                assert a.results["default_model"][0].metadata is None
                assert a.results["default_model"][0].status is JobStatus.DONE

    def test_missing_retrieval_data(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=None
        )

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(
            transaction=setup_benchmark.transaction,
        )

        r: Result[None, DataNotExistError | UnknownLunaBenchError] = uc(
            benchmark=benchmark, retrieved=self._retrieved(benchmark)
        )

        assert is_successful(r)

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                assert a.results["default_model"][0].error is not None
                assert a.results["default_model"][0].status is JobStatus.FAILED
            else:
                assert a.results["default_model"][0].solution is None
                assert a.results["default_model"][0].status is JobStatus.RUNNING

    def test_fetches_several_results_at_the_same_time(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )
        algorithm = next(a for a in benchmark.algorithms if isinstance(a.algorithm, BaseAlgorithmAsync))
        result = algorithm.results["default_model"][0]
        runs = [result.model_copy(update={"repetition": i}) for i in range(3)]
        algorithm.results = {"default_model": runs}
        all_fetching = Barrier(len(runs), timeout=10)

        def fetch_result(*_: object) -> Success[Solution]:
            all_fetching.wait()
            return Success(_solution)

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with (
            patch.object(config, "LB_ASYNC_FETCH_CONCURRENCY", len(runs)),
            patch.object(MockAsyncAlgorithm, "fetch_result", fetch_result),
        ):
            assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        assert all(r.status is JobStatus.DONE for r in runs)

    def test_failed_retrieval_is_returned(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )
        error = DataNotExistError()

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)

        assert uc(benchmark=benchmark, retrieved=[Failure(error), *self._retrieved(benchmark)]) == Failure(error)
        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                assert a.results["default_model"][0].status is JobStatus.DONE

    def test_exception_while_fetching_is_stored_as_failure(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )

        def fetch_result(*_: object) -> Success[Solution]:
            msg = "server unavailable"
            raise ConnectionError(msg)

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with patch.object(MockAsyncAlgorithm, "fetch_result", fetch_result):
            assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                assert a.results["default_model"][0].status is JobStatus.FAILED
                assert a.results["default_model"][0].error == "ConnectionError: server unavailable"

    def test_invalid_outcome_is_stored_as_failure(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with patch.object(MockAsyncAlgorithm, "fetch_result", lambda *_: Success((_solution, {}, None))):
            assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                result = a.results["default_model"][0]
                assert result.status is JobStatus.FAILED
                assert result.error is not None
                assert result.error.startswith("InvalidReturnTypeError")

    def test_missing_model_is_stored_as_failure(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with patch.object(ModelSqlDao, "load", lambda *_: Failure(DataNotExistError())):
            assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                result = a.results["default_model"][0]
                assert result.status is JobStatus.FAILED
                assert result.error is not None
                assert result.error.startswith("DataNotExistError")

    def test_metadata_that_cannot_be_stored_is_stored_as_failure(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with patch.object(MockAsyncAlgorithm, "fetch_result", lambda *_: Success((_solution, {"lock": Lock()}))):
            assert is_successful(uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)))

        for a in benchmark.algorithms:
            if isinstance(a.algorithm, BaseAlgorithmAsync):
                result = a.results["default_model"][0]
                assert result.status is JobStatus.FAILED
                assert result.error is not None
                assert result.error.startswith("MetadataEncodingError")

    def test_failure_to_store_a_result_is_returned(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )
        error = DataNotExistError()

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with patch.object(AlgorithmSqlDao, "set_result", lambda *_, **__: Failure(error)):
            assert uc(benchmark=benchmark, retrieved=self._retrieved(benchmark)) == Failure(error)

    def test_fetching_starts_before_all_results_are_retrieved(
        self,
        setup_benchmark: SetupBenchmark,
        mapper: MapperContainer,
    ) -> None:
        benchmark = TestRetrieveAsyncSolution._configure_benchmark(
            setup_benchmark=setup_benchmark, mapper=mapper, retrival_data=ArbitraryDataDomain()
        )
        fetching = Event()

        def fetch_result(*_: object) -> Success[Solution]:
            fetching.set()
            return Success(_solution)

        def retrieved() -> (
            "Iterator[Result[tuple[AlgorithmEntity, AlgorithmResultEntity], DataNotExistError | UnknownLunaBenchError]]"
        ):
            yield from self._retrieved(benchmark)
            assert fetching.wait(timeout=10)

        uc = AlgorithmRetrieveAsyncSolutionsUcImpl(transaction=setup_benchmark.transaction)
        with patch.object(MockAsyncAlgorithm, "fetch_result", fetch_result):
            assert is_successful(uc(benchmark=benchmark, retrieved=retrieved()))
