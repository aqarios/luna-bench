from collections.abc import Collection
from typing import Any

from dependency_injector.wiring import Provide, inject
from huey import MemoryHuey, SqliteHuey
from huey.api import logging
from luna_model import Model
from pydantic import BaseModel
from returns.pipeline import is_successful
from returns.result import Failure, Result, Success

from luna_bench._internal.background_tasks.protocols import BackgroundAlgorithmRunner, SyncRunPayload
from luna_bench._internal.dao import DaoTransaction
from luna_bench._internal.dao.dao_container import DaoContainer
from luna_bench.custom import BaseAlgorithmAsync, BaseAlgorithmSync
from luna_bench.errors.dao.data_not_exist_error import DataNotExistError
from luna_bench.errors.model_decoding_error import ModelDecodingError
from luna_bench.errors.run_errors.run_algorithm_runtime_error import RunAlgorithmRuntimeError
from luna_bench.errors.unknown_error import UnknownLunaBenchError
from luna_bench.helpers.metadata import encode_metadata, split_solve_outcome
from luna_bench.logging import BenchLogger

from .huey_background_task_client import HueyBackgroundTaskClient


class HueyAlgorithmRunner(BackgroundAlgorithmRunner):
    _logger = BenchLogger.get_logger(__name__)
    # The huey task wrappers, created on first use. huey is untyped, so they are Any once set.
    _sync_task: Any = None
    _async_task: Any = None

    @staticmethod
    @inject
    def _load_model(
        model_id: int, transaction: DaoTransaction = Provide[DaoContainer.transaction]
    ) -> Result[Model, ModelDecodingError | DataNotExistError | UnknownLunaBenchError]:
        HueyAlgorithmRunner._logger.debug(f"Loading model '{model_id}'.")
        with transaction as t:
            result = t.model.load(model_id)

        if not is_successful(result):
            logging.debug(f"Failed to load model {model_id}")
            return Failure(result.failure())
        model_bytes: bytes = result.unwrap()

        try:
            model = Model.decode(model_bytes)
        except Exception as e:
            logging.debug(f"Failed to decode the model {model_id}")
            return Failure(ModelDecodingError(model_bytes, e))

        return Success(model)

    @staticmethod
    def _label(algorithm: BaseAlgorithmSync | BaseAlgorithmAsync[Any], algorithm_name: str) -> str:
        """Build a log label that identifies the benchmark entry and its algorithm class."""
        return f"'{algorithm_name}' ({algorithm.__class__.__name__})"

    @staticmethod
    def _run_sync(
        algorithm: BaseAlgorithmSync,
        model_id: int,
        algorithm_name: str,
    ) -> Result[
        SyncRunPayload, ModelDecodingError | DataNotExistError | UnknownLunaBenchError | RunAlgorithmRuntimeError
    ]:
        label = HueyAlgorithmRunner._label(algorithm, algorithm_name)
        HueyAlgorithmRunner._logger.info(f"Running algorithm {label} on model '{model_id}'")

        model = HueyAlgorithmRunner._load_model(model_id)

        if not is_successful(model):
            return Failure(model.failure())

        try:
            # Splitting and serializing here, inside the process that ran the algorithm, keeps a
            # return value of the wrong shape and metadata that cannot be serialized on the same
            # footing as an algorithm that raised: a failed run with a message, rather than a
            # queue result no one can decode.
            solution, metadata = split_solve_outcome(algorithm.run(model.unwrap()), algorithm_name)
            return Success((solution, encode_metadata(metadata, algorithm_name)))
        except Exception as e:
            HueyAlgorithmRunner._logger.error(f"Algorithm {label} failed on model '{model_id}':", exc_info=True)
            return Failure(RunAlgorithmRuntimeError(e))

    @staticmethod
    def _run_sync_huey_task(
        algorithm: BaseAlgorithmSync,
        model_id: int,
        algorithm_name: str,
    ) -> Result[
        SyncRunPayload, ModelDecodingError | DataNotExistError | UnknownLunaBenchError | RunAlgorithmRuntimeError
    ]:  # pragma: no cover
        return HueyAlgorithmRunner._run_sync(algorithm, model_id, algorithm_name)

    @staticmethod
    def _run_async[T: BaseModel](
        algorithm: BaseAlgorithmAsync[T],
        model_id: int,
        algorithm_name: str,
    ) -> Result[T, ModelDecodingError | DataNotExistError | UnknownLunaBenchError | RunAlgorithmRuntimeError]:
        label = HueyAlgorithmRunner._label(algorithm, algorithm_name)
        HueyAlgorithmRunner._logger.info(f"Running algorithm {label} on model '{model_id}'")
        model = HueyAlgorithmRunner._load_model(model_id)

        if not is_successful(model):
            return Failure(model.failure())

        try:
            return Success(algorithm.run_async(model.unwrap()))
        except Exception as e:
            HueyAlgorithmRunner._logger.error(f"Algorithm {label} failed on model '{model_id}':", exc_info=True)
            return Failure(RunAlgorithmRuntimeError(e))

    @staticmethod
    # @HueyBackgroundTaskClient.huey.task()  # type: ignore[untyped-decorator] # Huey doesn't support type hints
    def _run_async_huey_task[T: BaseModel](
        algorithm: BaseAlgorithmAsync[T],
        model_id: int,
        algorithm_name: str,
    ) -> Result[
        T, ModelDecodingError | DataNotExistError | UnknownLunaBenchError | RunAlgorithmRuntimeError
    ]:  # pragma: no cover
        return HueyAlgorithmRunner._run_async(algorithm, model_id, algorithm_name)

    @staticmethod
    def register_tasks(
        huey: SqliteHuey | MemoryHuey,
    ) -> None:  # pragma: no cover # registration is a side-effect, called from child process
        """Register algorithm tasks with a Huey instance so the consumer can run them.

        Called from the consumer subprocess, which starts with an empty
        registry and needs these entries to resolve queued task names.
        """
        _ = huey.task()(HueyAlgorithmRunner._run_sync_huey_task)
        _ = huey.task()(HueyAlgorithmRunner._run_async_huey_task)

    @staticmethod
    def run_sync(
        algorithm: BaseAlgorithmSync,
        model_id: int,
        algorithm_name: str,
    ) -> str:  # pragma: no cover
        task = HueyAlgorithmRunner._sync_task
        if task is None:
            task = HueyBackgroundTaskClient.huey().task()(HueyAlgorithmRunner._run_sync_huey_task)
            HueyAlgorithmRunner._sync_task = task

        return str(task(algorithm, model_id, algorithm_name).id)  # Different type because of the Huey task decorator

    @staticmethod
    def run_async[T: BaseModel](
        algorithm: BaseAlgorithmAsync[T],
        model_id: int,
        algorithm_name: str,
    ) -> str:  # pragma: no cover
        task = HueyAlgorithmRunner._async_task
        if task is None:
            task = HueyBackgroundTaskClient.huey().task()(HueyAlgorithmRunner._run_async_huey_task)
            HueyAlgorithmRunner._async_task = task

        return str(task(algorithm, model_id, algorithm_name).id)  # Different type because of the Huey task decorator

    @staticmethod
    def retrieve_task_result(
        task_id: str,
    ) -> Any | None:  # noqa: ANN401 # We dont know here what type the result of the task has. We don't know what funktion the task was running on.
        # preserve=True: without it Huey deletes the result as it reads it, and it is lost if storing it fails.
        return HueyBackgroundTaskClient.huey().result(
            task_id, blocking=False, preserve=True
        )  # pragma: no cover # Hard to cover, it's just a wrapper for an api call so we can mock it more easily.

    @staticmethod
    def discard_task_result(task_id: str) -> None:  # pragma: no cover # thin wrapper around the huey api
        HueyBackgroundTaskClient.huey().delete(task_id)

    @staticmethod
    def revoke_tasks(task_ids: Collection[str]) -> None:
        huey = HueyBackgroundTaskClient.huey()
        # Raw queue entries, since huey.pending() returns nothing for tasks not registered in this process.
        queued = {huey.serializer.deserialize(raw).id for raw in huey.storage.enqueued_items()}
        for task_id in queued.intersection(task_ids):
            huey.revoke_by_id(task_id, revoke_once=True)  # revoke_once: the flag is removed when the task is skipped
