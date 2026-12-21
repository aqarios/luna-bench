from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Protocol

from luna_model import Solution
from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Collection, Generator

    from luna_bench.custom import BaseAlgorithmAsync, BaseAlgorithmSync

#: What a finished synchronous run hands back: the solution, and the metadata the algorithm
#: reported with it, already serialized. The worker encodes it rather than passing the mapping
#: on, so metadata the serializer cannot handle fails as an ordinary failed run instead of
#: breaking the queue's own result handling, where no one is left to report it.
type SyncRunPayload = tuple[Solution, bytes | None]


class BackgroundTaskClient(Protocol):
    """Protocol for managing the lifecycle of a background task consumer (worker subprocess)."""

    @classmethod
    @contextmanager
    def consumer(cls) -> Generator[None]:
        """
        Context manager that starts and stops a background task consumer subprocess.

        On ``__enter__`` a subprocess running a queue consumer (e.g. a Huey
        ``Consumer`` event loop) is spawned.  On ``__exit__`` the subprocess
        is terminated.  While the consumer is active, tasks enqueued by
        ``BackgroundAlgorithmRunner`` are picked up and executed.

        Yields
        ------
        None
        """


class BackgroundAlgorithmRunner(Protocol):
    """Protocol for submitting algorithms to a background task queue for execution."""

    @staticmethod
    def run_async[T: BaseModel](
        algorithm: BaseAlgorithmAsync[T],
        model_id: int,
        algorithm_name: str,
    ) -> str:
        """
        Enqueue an async algorithm for execution and return immediately.

        Parameters
        ----------
        algorithm: BaseAlgorithmAsync[T]
            The algorithm to execute asynchronously.
        model_id: int
            The id of the model to run the algorithm on.
        algorithm_name: str
            The name the algorithm was added to the benchmark under. Used to
            distinguish differently configured instances of the same algorithm
            class in the logs.

        Returns
        -------
        str
            The task id string for tracking the background task.
        """

    @staticmethod
    def retrieve_task_result(
        task_id: str,
    ) -> Any | None:  # noqa: ANN401 # We don't know what the return type of "random" task is.
        """
        Non-blocking lookup of a previously submitted task's result.

        Parameters
        ----------
        task_id: str
            The task id to retrieve the result for.

        The result is kept until ``discard_task_result`` removes it.

        Returns
        -------
        Any | None
            The result of the task if available, or None if not yet completed.
        """

    @staticmethod
    def discard_task_result(task_id: str) -> None:
        """Remove a task's result, once it has been stored in the database."""

    @staticmethod
    def revoke_tasks(task_ids: Collection[str]) -> None:
        """Revoke those of the tasks that are still waiting in the queue, so they never run."""

    @staticmethod
    def run_sync(
        algorithm: BaseAlgorithmSync,
        model_id: int,
        algorithm_name: str,
    ) -> str:
        """
        Enqueue a synchronous algorithm for deferred execution and return immediately.

        Despite the method name, the algorithm is **not** executed synchronously. The solution is calculated
        inside the algorithm synchronously. When the task is done, a solution object is the result of this task.

        Parameters
        ----------
        algorithm: BaseAlgorithmSync
            The algorithm to execute synchronously.
        model_id: int
            The id of the model to run the algorithm on.
        algorithm_name: str
            The name the algorithm was added to the benchmark under. Used to
            distinguish differently configured instances of the same algorithm
            class in the logs.

        Returns
        -------
        str
            The task id string for tracking the background task.
        """
