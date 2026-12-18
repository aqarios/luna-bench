from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

from luna_bench.logging.log_level import LogLevel


class Config(BaseSettings):
    """
    Configuration for the application.

    Attributes
    ----------
    LB_DB_CONNECTION_STRING : str
        Connection string for the database. Example: "luna_bench.db".
    LB_HUEY_WORKER_TYPE : Literal["process", "thread", "greenlet"] | None
        Override the automatically detected worker type for Huey background tasks.
        Valid values: "process", "thread", or "greenlet". If not set, the worker type
        is auto-detected based on the operating system (process for Unix/Linux, thread for Windows).
    LB_ASYNC_FETCH_CONCURRENCY : int
        How many results of asynchronous algorithms are fetched at the same time.
    """

    LB_DB_CONNECTION_STRING: str = ""
    LB_DB_JOBS_CONNECTION_STRING: str = ""

    LB_ALGORITHM_INTERNAL_BACKOFF_TIME: float = 0.001

    LB_ASYNC_WORKER_COUNT: int = 2
    LB_ASYNC_FETCH_CONCURRENCY: int = Field(default=5, ge=1)

    LB_LOG_DEFAULT_LEVEL: LogLevel = LogLevel.INFO
    LB_LOG_DISABLE_SPINNER: bool = False
    LB_LOG_DIR: str = ""
    LB_LOG_FILE: str = "main.txt"

    LB_HUEY_WORKER_TYPE: Literal["process", "thread", "greenlet"] | None = None
    LB_HUEY_JOIN_TIMEOUT: int = 10

    LB_DATA_DIR: str = "./benchmark_data"

    @field_validator("LB_LOG_DEFAULT_LEVEL", mode="before")
    @classmethod
    def _coerce_log_level(cls, v: object) -> object:
        """Allow env-var strings like "DEBUG" to be resolved by name."""
        if isinstance(v, str):
            try:
                return LogLevel[v.upper()]
            except KeyError as e:
                raise ValueError(v) from e
        return v

    @property
    def resolved_db_connection_string(self) -> str:
        """Full path for the main benchmark database."""
        if self.LB_DB_CONNECTION_STRING:
            return self.LB_DB_CONNECTION_STRING
        return str(Path(self.LB_DATA_DIR) / "database" / "luna_bench.db")

    @property
    def resolved_jobs_db_connection_string(self) -> str:
        """Full path for the Huey jobs database."""
        if self.LB_DB_JOBS_CONNECTION_STRING:
            return self.LB_DB_JOBS_CONNECTION_STRING
        return str(Path(self.LB_DATA_DIR) / "database" / "luna_bench-jobs.db")


config = Config()
