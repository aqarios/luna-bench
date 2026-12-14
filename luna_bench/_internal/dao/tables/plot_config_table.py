from peewee import AutoField, CharField, ForeignKeyField
from playhouse.sqlite_ext import JSONField
from pydantic import BaseModel

from luna_bench._internal.dao.tables import BenchmarkTable
from luna_bench._internal.dao.tables.base_table import BaseTable
from luna_bench._internal.domain_models.arbitrary_data_domain import ArbitraryDataDomain


class PlotConfigTable(BaseTable):
    id = AutoField(primary_key=True)
    name = CharField(max_length=45, collation="NOCASE")

    registered_id = CharField(max_length=255)

    config_data: BaseModel = JSONField(  # type: ignore[assignment]
        json_dumps=lambda x: x.model_dump_json(),
        json_loads=ArbitraryDataDomain.model_validate_json,
    )

    benchmark = ForeignKeyField(
        BenchmarkTable,
        backref="plots",
        on_delete="CASCADE",
    )

    class Meta:
        # Ensures uniqueness of name within each benchmark
        indexes = ((("benchmark", "name"), True),)
