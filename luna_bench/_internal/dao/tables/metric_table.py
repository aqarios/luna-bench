from typing import TYPE_CHECKING

from peewee import AutoField, CharField, ForeignKeyField, ModelSelect
from playhouse.sqlite_ext import JSONField
from pydantic import BaseModel

from luna_bench._internal.dao.tables.base_table import BaseTable
from luna_bench._internal.domain_models.arbitrary_data_domain import ArbitraryDataDomain

from .benchmark_table import BenchmarkTable

if TYPE_CHECKING:
    from luna_bench._internal.dao.tables.metric_result_table import MetricResultTable


class MetricTable(BaseTable):
    id = AutoField(primary_key=True)
    name = CharField(max_length=45, collation="NOCASE")

    registered_id = CharField(max_length=255)

    benchmark = ForeignKeyField(
        BenchmarkTable,
        backref="metrics",
        on_delete="CASCADE",
    )

    config_data: BaseModel = JSONField(  # type: ignore[assignment]
        json_dumps=lambda x: x.model_dump_json(),
        json_loads=ArbitraryDataDomain.model_validate_json,
    )

    if TYPE_CHECKING:
        results: ModelSelect[MetricResultTable]

    class Meta:
        # Ensures uniqueness of name within each benchmark
        indexes = ((("benchmark", "name"), True),)
