from collections.abc import Iterable
from functools import partial
from multiprocessing.pool import ThreadPool
from typing import TYPE_CHECKING, Any

from dependency_injector.wiring import Provide, inject
from luna_model import Model, Solution
from returns.pipeline import is_successful
from returns.result import Failure, Result, Success

from luna_bench._internal.dao import DaoContainer, DaoTransaction
from luna_bench._internal.domain_models.arbitrary_data_domain import ArbitraryDataDomain
from luna_bench._internal.mappers.algorithm_mapper import AlgorithmMapper
from luna_bench._internal.usecases.benchmark.protocols import AlgorithmRetrieveAsyncSolutionsUc
from luna_bench.configs.config import config
from luna_bench.custom import BaseAlgorithmAsync
from luna_bench.entities import AlgorithmEntity, AlgorithmResultEntity, BenchmarkEntity
from luna_bench.entities.enums.job_status_enum import JobStatus
from luna_bench.errors.dao.data_not_exist_error import DataNotExistError
from luna_bench.errors.unknown_error import UnknownLunaBenchError
from luna_bench.helpers.metadata import encode_metadata, split_solve_outcome
from luna_bench.logging import BenchLogger

if TYPE_CHECKING:
    from luna_bench.custom.types import SolveOutcome


class AlgorithmRetrieveAsyncSolutionsUcImpl(AlgorithmRetrieveAsyncSolutionsUc):
    _transaction: DaoTransaction
    _logger = BenchLogger.get_logger(__name__)

    @inject
    def __init__(
        self,
        transaction: DaoTransaction = Provide[DaoContainer.transaction],
    ) -> None:
        """
        Initialize the AlgorithmRetrieveAsyncSolutionsUc with a dao transaction.

        Parameters
        ----------
        transaction : DaoTransaction
            The transaction object used to interact with the dao.
        """
        self._transaction = transaction

    @classmethod
    def _fetch(
        cls,
        algorithm: BaseAlgorithmAsync[Any],
        algorithm_name: str,
        retrival_data: ArbitraryDataDomain | None,
        model_binary: Result[bytes, DataNotExistError | UnknownLunaBenchError],
    ) -> Result[tuple[Solution, dict[str, Any] | None], str]:
        if retrival_data is None:
            return Failure("No retrival data provided")
        if not is_successful(model_binary):
            error = model_binary.failure()
            return Failure(f"{error.__class__.__name__}: {error}")

        try:
            result: SolveOutcome | str | Result[SolveOutcome, str] = algorithm.fetch_result(
                Model.decode(model_binary.unwrap()), retrival_data
            )
            if not isinstance(result, Result):
                result = Failure(result) if isinstance(result, str) else Success(result)
            split_result = result.map(partial(split_solve_outcome, algorithm_name=algorithm_name))
            if is_successful(split_result):
                # Metadata that cannot be stored fails this result here instead of the whole run later.
                encode_metadata(split_result.unwrap()[1], algorithm_name)
        except Exception as e:
            cls._logger.error(f"Failed to fetch the result of algorithm '{algorithm_name}':", exc_info=True)
            return Failure(f"{e.__class__.__name__}: {e}")
        return split_result

    def __call__(
        self,
        benchmark: BenchmarkEntity,
        retrieved: Iterable[
            Result[tuple[AlgorithmEntity, AlgorithmResultEntity], DataNotExistError | UnknownLunaBenchError]
        ],
    ) -> Result[None, DataNotExistError | UnknownLunaBenchError]:
        outcome: Result[None, DataNotExistError | UnknownLunaBenchError] = Success(None)
        # ThreadPool over ThreadPoolExecutor: its threads are daemons, so an interrupt does not wait for running jobs.
        with ThreadPool(config.LB_ASYNC_FETCH_CONCURRENCY) as pool:
            fetches = []
            for item in retrieved:
                if not is_successful(item):
                    outcome = Failure(item.failure())
                    continue
                a, r = item.unwrap()

                with self._transaction as t:
                    model_binary = t.model.load(r.model_id)
                fetch = pool.apply_async(self._fetch, (a.algorithm, a.name, r.retrival_data, model_binary))
                fetches.append((a, r, fetch))

            for a, r, fetch in fetches:
                result = fetch.get()
                if is_successful(result):
                    r.solution, r.metadata = result.unwrap()
                    r.status = JobStatus.DONE
                else:
                    r.error = result.failure()
                    r.status = JobStatus.FAILED

                domain_model = AlgorithmMapper.result_to_domain_model(r)

                with self._transaction as t:
                    storage_result = t.algorithm.set_result(
                        benchmark_name=benchmark.name,
                        algorithm_name=a.name,
                        result=domain_model,
                    )
                    if not is_successful(storage_result):
                        self._logger.warning(
                            f"Failed to store the result of algorithm '{a.name}': {storage_result.failure()}"
                        )
                        outcome = Failure(storage_result.failure())

        return outcome
