from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field

from luna_bench.custom.base_results.metric_result import MetricResult
from luna_bench.custom.types import MetricClass, MetricComputed, MetricName
from luna_bench.errors.components.metrics.metric_result_unknown_name_error import MetricResulUnknownNameError
from luna_bench.errors.components.metrics.metric_result_wrong_class_error import MetricResultWrongClassError

if TYPE_CHECKING:
    from luna_bench.custom import BaseMetric


class MetricResultContainer(BaseModel):
    """Metric results container.

    Holds the metrics computed on a single run: an algorithm added with ``repetitions``
    has one container per repetition for the same (model, algorithm) pair, told apart by
    :attr:`repetition`.

    A run that has no value for a metric - its algorithm failed or has not finished,
    or the metric raised on it - lists that metric under :attr:`missing` instead of
    under :attr:`data`, so a plot can count it as a missing value rather than never
    learning the run existed.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    data: Mapping[MetricClass, Mapping[MetricName, MetricComputed]]

    #: The run of the algorithm these metrics were computed on, counted from 0.
    repetition: int = 0

    #: The metrics this run should have a value for but has not, by class, then name.
    missing: Mapping[MetricClass, tuple[MetricName, ...]] = Field(default_factory=dict)

    def __contains__(self, metric_cls: object) -> bool:
        """Return whether this container holds any result of *metric_cls*.

        A metric that failed on one model and algorithm leaves no result for that pair,
        so a caller sweeping over every pair - a plot collecting its rows - asks before
        reaching in rather than treating the gap as the programming error
        :meth:`get_all_with_config` raises on.

        Parameters
        ----------
        metric_cls : object
            The metric class to look for.

        Returns
        -------
        bool
            Whether the container holds results of that class.
        """
        return metric_cls in self.data

    def get_all_with_config[TMetricResult: MetricResult](
        self, metric_cls: MetricClass[TMetricResult]
    ) -> Mapping[MetricName, tuple[TMetricResult, BaseMetric[TMetricResult]]]:
        """
        Get all results for a given metric class with their configurations.

        Parameters
        ----------
        metric_cls : MetricClass
            The metric class to retrieve results for.

        Returns
        -------
        Mapping[MetricName, MetricComputed]
            A mapping of metric names to their corresponding results and configurations.

        Raises
        ------
        MetricResultWrongClassError
            If the provided metric class is not allowed in this MetricResults instance.
        """
        if metric_cls not in self.data:
            raise MetricResultWrongClassError(metric_cls, list(self.data.keys()))
        return cast(
            "Mapping[MetricName, tuple[TMetricResult, BaseMetric[TMetricResult]]]",
            self.data[cast("MetricClass", metric_cls)],
        )

    def get_all[TMetricResult: MetricResult](
        self, metric_cls: MetricClass[TMetricResult]
    ) -> Mapping[MetricName, TMetricResult]:
        """
        Get all results for a given metric class.

        Parameters
        ----------
        metric_cls : MetricClass
            The metric class to retrieve results for.

        Returns
        -------
        Mapping[MetricName, MetricResult]
            A mapping of metric names to their corresponding results (without configurations).

        Raises
        ------
        MetricResultWrongClassError
            If the provided metric class is not allowed in this MetricResults instance.
        """
        return cast(
            "Mapping[MetricName, TMetricResult]",
            {name: result for name, (result, _) in self.get_all_with_config(metric_cls).items()},
        )

    def get[TMetricResult: MetricResult](
        self, metric_cls: MetricClass[TMetricResult], metric_name: MetricName
    ) -> TMetricResult:
        """
        Get a single result for a given metric class and name.

        Parameters
        ----------
        metric_cls : MetricClass
            The metric class to retrieve the result for.
        metric_name : MetricName
            The name of the metric to retrieve the result for.

        Returns
        -------
        MetricResult
            The result for the specified metric (without configuration).

        Raises
        ------
        MetricResultWrongClassError
            If the provided metric class is not allowed.
        MetricResulUnknownNameError
            If the provided metric name is not found for the given class.
        """
        return self.get_with_config(metric_cls=metric_cls, metric_name=metric_name)[0]

    def get_with_config[TMetricResult: MetricResult](
        self, metric_cls: MetricClass[TMetricResult], metric_name: MetricName
    ) -> tuple[TMetricResult, BaseMetric[TMetricResult]]:
        """
        Get a single result with its configuration for a given metric class and name.

        Parameters
        ----------
        metric_cls : MetricClass
            The metric class to retrieve the result for.
        metric_name : MetricName
            The name of the metric to retrieve the result for.

        Returns
        -------
        MetricComputed
            The result and configuration for the specified metric.

        Raises
        ------
        MetricResultWrongClassError
            If the provided metric class is not allowed.
        MetricResulUnknownNameError
            If the provided metric name is not found for the given class.
        """
        if metric_cls not in self.data:
            raise MetricResultWrongClassError(metric_cls, list(self.data.keys()))
        if metric_name not in self.data[cast("MetricClass", metric_cls)]:
            raise MetricResulUnknownNameError(
                metric_class=cast("MetricClass", metric_cls),
                metric_name=metric_name,
                known_names=list(self.data[cast("MetricClass", metric_cls)].keys()),
            )

        return cast(
            "tuple[TMetricResult, BaseMetric[TMetricResult]]",
            self.data[cast("MetricClass", metric_cls)][metric_name],
        )

    def first[TMetricResult: MetricResult](self, metric_cls: MetricClass[TMetricResult]) -> TMetricResult:
        """
        Retrieve the first result for a given metric class.

        Parameters
        ----------
        metric_cls: MetricClass
            The class for which the first result should be retrieved.

        Returns
        -------
        MetricResult
            The first metric result for the given class (without configuration).

        Raises
        ------
        MetricResultWrongClassError
            If the provided metric class is not allowed.
        """
        return self.first_with_config(metric_cls=metric_cls)[0]

    def first_with_config[TMetricResult: MetricResult](
        self, metric_cls: MetricClass[TMetricResult]
    ) -> tuple[TMetricResult, BaseMetric[TMetricResult]]:
        """
        Retrieve the first result with its configuration for a given metric class.

        Parameters
        ----------
        metric_cls: MetricClass
            The class for which the first result should be retrieved.

        Returns
        -------
        MetricComputed
            A tuple containing the first metric result and its configuration for the given class.

        Raises
        ------
        MetricResultWrongClassError
            If the provided metric class is not allowed.
        """
        return next(iter(self.get_all_with_config(metric_cls).values()))
