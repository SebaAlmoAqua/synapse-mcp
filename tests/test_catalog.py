"""Behavioral tests for the pure Synapse catalog domain and demo source."""

from __future__ import annotations

import hashlib
import json

import pytest

from synapse_reader.catalog import (
    SqlTokenizationError,
    _sql_tokens,
    extract_select_columns,
    extract_sql_references,
    sql_sha256,
    format_catalog_status,
    format_columns_page,
    format_tables_page,
    format_view_definition,
    validate_object_name,
    validate_pagination,
    validate_query_fragment,
    validate_schema,
    validate_table_type,
)
from synapse_reader.contracts import (
    ALLOWED_SCHEMAS,
    ALLOWED_TABLE_TYPES,
    SYNAPSE_REVEAL_SQL_ENV,
    CatalogSource,
    ColumnInfo,
    SchemaObjectCount,
    SynapseQueryError,
    TableSummary,
    ViewDefinition,
)
from synapse_reader.demo import DemoCatalog


class _Source:
    def __init__(
        self,
        *,
        is_demo: bool,
        available: bool = True,
        server_name: str = "demo-synapse",
        database_name: str = "ondemand",
    ) -> None:
        self.is_demo = is_demo
        self._available = available
        self.server_name = server_name
        self.database_name = database_name

    def live_available(self) -> bool:
        return self._available


def _error_code(callable_obj, *args, **kwargs) -> str:
    with pytest.raises(SynapseQueryError) as caught:
        callable_obj(*args, **kwargs)
    return caught.value.code


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("BW", "BW"),
        ("bw", "BW"),
        ("Ind", "IND"),
        ("ind_gold", "IND_GOLD"),
        ("IND_GOLD", "IND_GOLD"),
    ],
)
def test_validate_schema_normalizes_allowed_schemas(raw, canonical):
    assert validate_schema(raw) == canonical
    assert canonical in ALLOWED_SCHEMAS


def test_validate_schema_accepts_none_only_when_allowed():
    assert validate_schema(None, allow_none=True) is None
    assert _error_code(validate_schema, None) == "invalid_schema"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "  BW",
        "BW ",
        "dbo",
        "BW;DROP",
        "BW\x00",
        "BW\n",
        1,
        True,
        b"BW",
        ["BW"],
    ],
)
def test_validate_schema_rejects_invalid_values(value):
    assert _error_code(validate_schema, value) == "invalid_schema"
    assert _error_code(validate_schema, value, allow_none=True) == "invalid_schema"


def test_validate_object_name_accepts_hyphenated_and_normal_names():
    assert validate_object_name("ListaMateriales_OH08-1") == "ListaMateriales_OH08-1"
    assert validate_object_name("consolidadoMaterialesXLS") == "consolidadoMaterialesXLS"
    assert validate_object_name("Informe Stock RIM") == "Informe Stock RIM"
    assert validate_object_name("vMB51") == "vMB51"
    assert validate_object_name("A" * 128) == "A" * 128


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        " ListaMateriales_OH08-1",
        "ListaMateriales_OH08-1 ",
        "A" * 129,
        "a;DROP TABLE x",
        "a'b",
        'a"b',
        "a[b",
        "a]b",
        "a--b",
        "a/*b",
        "a*/b",
        "a\\b",
        "a/b",
        "a%b",
        "a*b",
        "a\x00b",
        "a\nb",
        "a\tb",
        True,
        b"table",
    ],
)
def test_validate_object_name_rejects_injection_controls_and_non_strings(value):
    assert _error_code(validate_object_name, value, field="table") == "invalid_table"
    assert _error_code(validate_object_name, value, field="name") == "invalid_name"


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("ALL", "ALL"),
        ("all", "ALL"),
        ("BASE TABLE", "BASE TABLE"),
        ("base table", "BASE TABLE"),
        ("View", "VIEW"),
        ("view", "VIEW"),
    ],
)
def test_validate_table_type_is_case_insensitive(raw, canonical):
    assert validate_table_type(raw) == canonical
    assert canonical in ALLOWED_TABLE_TYPES


@pytest.mark.parametrize("value", [None, "", "TABLE", "PROCEDURE", " all ", 1, False])
def test_validate_table_type_rejects_unknown_values(value):
    assert _error_code(validate_table_type, value) == "invalid_table_type"


def test_validate_query_fragment_allows_none_and_blank_and_strips():
    assert validate_query_fragment(None) is None
    assert validate_query_fragment("") is None
    assert validate_query_fragment("   ") is None
    assert validate_query_fragment("  Materiales  ") == "Materiales"
    assert validate_query_fragment("x" * 120) == "x" * 120


@pytest.mark.parametrize(
    "value",
    [
        "x" * 121,
        "a\x00b",
        "a\nb",
        "a\tb",
        1,
        True,
        b"query",
    ],
)
def test_validate_query_fragment_rejects_invalid_values(value):
    assert _error_code(validate_query_fragment, value) == "invalid_query"


def test_validate_pagination_accepts_boundaries_and_returns_pair():
    assert validate_pagination(1, 1) == (1, 1)
    assert validate_pagination(1000, 100) == (1000, 100)
    assert validate_pagination(2, 25, max_page_size=25) == (2, 25)


@pytest.mark.parametrize(
    ("page", "page_size"),
    [
        (True, 10),
        (False, 10),
        (1, True),
        (1, False),
        (0, 10),
        (-1, 10),
        (1001, 10),
        (1, 0),
        (1, -1),
        (1, 101),
        (1, 26),
        ("1", 10),
        (1, "10"),
        (1.0, 10),
        (None, 10),
        (10**40, 10),
    ],
)
def test_validate_pagination_rejects_booleans_and_out_of_range(page, page_size):
    assert (
        _error_code(
            validate_pagination, page, page_size, max_page_size=100 if page_size != 26 else 25
        )
        == "invalid_pagination"
    )


def test_extract_sql_references_finds_from_and_join_pairs():
    sql = (
        "SELECT l.material_id FROM [BW].[ListaMateriales_OH08-1] AS l "
        "INNER JOIN IND.consolidadoMaterialesXLS c ON c.material_id = l.material_id "
        "LEFT JOIN [Ind].[vMB51] AS m ON m.material_id = l.material_id"
    )
    assert extract_sql_references(sql) == [
        "BW.ListaMateriales_OH08-1",
        "IND.consolidadoMaterialesXLS",
        "IND.vMB51",
    ]


def test_extract_sql_references_ignores_comments_and_string_literals():
    sql = (
        "-- FROM BW.FakeCommentTable\n"
        "SELECT * FROM [BW].[Stock_PT_Acuicola_OH20] s\n"
        "/* FROM BW.FakeBlockTable /* nested FROM BW.FakeNestedTable */ "
        "JOIN IND.FakeStillComment */\n"
        "WHERE s.note <> 'IND.FakeLiteralTable'\n"
        "  AND s.other <> 'it''s FROM BW.FakeEscapedLiteral'\n"
        "  AND s.schema_name = 'BW'\n"
    )
    assert extract_sql_references(sql) == ["BW.Stock_PT_Acuicola_OH20"]


def test_extract_sql_references_deduplicates_sorts_and_survives_unterminated_tokens():
    sql = (
        "from [bw].[ListaMateriales_OH08-1]\n"
        "JOIN [BW].[ListaMateriales_OH08-1] ON 1=1\n"
        "/* unterminated FROM BW.HiddenRemainder"
    )
    assert extract_sql_references(sql) == ["BW.ListaMateriales_OH08-1"]
    assert extract_sql_references("SELECT 'unterminated FROM BW.Hidden") == []
    assert extract_sql_references("") == []
    assert extract_sql_references("SELECT * FROM dbo.NotInScope") == []


def test_extract_sql_references_handles_newlines_and_functions():
    sql = "SELECT *\nFROM\t[BW].[InformeStockRIM_OH13]\nWHERE EXISTS (SELECT 1 FROM IND.vListaMateriales_OH08 x)"
    assert extract_sql_references(sql) == [
        "BW.InformeStockRIM_OH13",
        "IND.vListaMateriales_OH08",
    ]


def test_format_catalog_status_reports_mode_schemas_and_switches():
    counts = (
        SchemaObjectCount(schema="BW", table_type="BASE TABLE", count=2),
        SchemaObjectCount(schema="BW", table_type="VIEW", count=1),
    )
    payload = format_catalog_status(
        source=_Source(is_demo=True),
        live_allowed=False,
        reveal_allowed=True,
        counts=counts,
        status="ok",
    )
    assert payload["status"] == "ok"
    assert payload["mode"] == "demo"
    assert payload["demo"] is True
    assert payload["live_sql_enabled"] is False
    assert payload["reveal_sql_enabled"] is True
    assert payload["server_name"] == "demo-synapse"
    assert payload["database_name"] == "ondemand"
    assert payload["schemas"] == [
        {"schema": "BW", "table_type": "BASE TABLE", "count": 2},
        {"schema": "BW", "table_type": "VIEW", "count": 1},
    ]
    assert isinstance(payload["warning"], str) and payload["warning"]

    unavailable = format_catalog_status(
        source=_Source(is_demo=False, available=False, server_name="srv", database_name="db"),
        live_allowed=False,
        reveal_allowed=False,
        counts=None,
        status="source_unavailable",
    )
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["mode"] == "unavailable"
    assert unavailable["demo"] is False
    assert unavailable["schemas"] == []

    live = format_catalog_status(
        source=_Source(is_demo=False, available=True, server_name="srv", database_name="db"),
        live_allowed=True,
        reveal_allowed=False,
        counts=(),
        status="ok",
    )
    assert live["mode"] == "live"
    assert live["demo"] is False
    assert live["live_sql_enabled"] is True


def test_format_tables_page_shapes_items_filters_and_pagination():
    items = (
        TableSummary(schema="BW", name="ListaMateriales_OH08-1", table_type="BASE TABLE"),
        TableSummary(schema="BW", name="vStock_PT_Acuicola_OH20", table_type="VIEW"),
    )
    payload = format_tables_page(
        items,
        total=5,
        has_more=True,
        page=1,
        page_size=2,
        schema="BW",
        query="Stock",
        table_type="ALL",
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["total"] == 5
    assert payload["returned"] == 2
    assert payload["page"] == 1
    assert payload["page_size"] == 2
    assert payload["has_more"] is True
    assert payload["schema"] == "BW"
    assert payload["query"] == "Stock"
    assert payload["table_type"] == "ALL"
    assert payload["items"] == [
        {
            "schema": "BW",
            "name": "ListaMateriales_OH08-1",
            "full_name": "BW.ListaMateriales_OH08-1",
            "table_type": "BASE TABLE",
        },
        {
            "schema": "BW",
            "name": "vStock_PT_Acuicola_OH20",
            "full_name": "BW.vStock_PT_Acuicola_OH20",
            "table_type": "VIEW",
        },
    ]


def test_format_columns_page_shapes_column_metadata():
    columns = (
        ColumnInfo(
            position=1,
            name="material_id",
            data_type="int",
            max_length=None,
            precision=10,
            scale=0,
            nullable=False,
        ),
        ColumnInfo(
            position=2,
            name="descripcion",
            data_type="nvarchar",
            max_length=200,
            precision=None,
            scale=None,
            nullable=True,
        ),
    )
    payload = format_columns_page(
        columns,
        schema="BW",
        table="ListaMateriales_OH08-1",
        total=4,
        has_more=True,
        page=1,
        page_size=2,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["schema"] == "BW"
    assert payload["table"] == "ListaMateriales_OH08-1"
    assert payload["full_name"] == "BW.ListaMateriales_OH08-1"
    assert payload["total"] == 4
    assert payload["returned"] == 2
    assert payload["has_more"] is True
    assert payload["columns"][0] == {
        "position": 1,
        "name": "material_id",
        "data_type": "int",
        "max_length": None,
        "precision": 10,
        "scale": 0,
        "nullable": False,
    }


def test_format_view_definition_computes_hashes_and_references_without_sql():
    sql = "SELECT * FROM [BW].[Stock_PT_Acuicola_OH20] -- BW.Hidden\nWHERE x <> 'IND.Hidden'"
    defn = ViewDefinition(
        schema="BW",
        name="vStock_PT_Acuicola_OH20",
        table_type="VIEW",
        definition_sql=sql,
    )
    payload = format_view_definition(
        defn, include_sql=False, reveal_allowed=True, demo=True
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["schema"] == "BW"
    assert payload["name"] == "vStock_PT_Acuicola_OH20"
    assert payload["full_name"] == "BW.vStock_PT_Acuicola_OH20"
    assert payload["table_type"] == "VIEW"
    assert payload["sql_detected"] is True
    assert payload["sql_length"] == len(sql)
    assert payload["sql_sha256"] == hashlib.sha256(sql.encode("utf-8")).hexdigest()
    assert payload["referenced_objects"] == ["BW.Stock_PT_Acuicola_OH20"]
    assert payload["sql_revealed"] is False
    assert payload["sql_redacted"] is False
    assert "definition_sql" not in payload


def test_format_view_definition_redacts_when_reveal_env_is_not_allowed():
    sql = "SELECT * FROM [BW].[Stock_PT_Acuicola_OH20]"
    defn = ViewDefinition(
        schema="BW", name="vStock", table_type="VIEW", definition_sql=sql
    )
    payload = format_view_definition(
        defn, include_sql=True, reveal_allowed=False, demo=True
    )
    assert payload["sql_revealed"] is False
    assert payload["sql_redacted"] is True
    assert payload["sql_reveal_env"] == SYNAPSE_REVEAL_SQL_ENV
    assert "definition_sql" not in payload
    assert payload["sql_sha256"] == hashlib.sha256(sql.encode("utf-8")).hexdigest()
    assert "SELECT" not in json.dumps(payload)


def test_format_view_definition_reveals_only_with_both_request_and_env():
    sql = "SELECT * FROM [IND].[consolidadoMaterialesXLS]"
    defn = ViewDefinition(
        schema="IND", name="vThing", table_type="VIEW", definition_sql=sql
    )
    payload = format_view_definition(
        defn, include_sql=True, reveal_allowed=True, demo=True
    )
    assert payload["sql_revealed"] is True
    assert payload["sql_redacted"] is False
    assert payload["definition_sql"] == sql
    assert "sql_reveal_env" not in payload


def test_format_view_definition_handles_non_views_and_missing_sql():
    for defn in (
        ViewDefinition(
            schema="BW", name="ListaMateriales_OH08-1", table_type="BASE TABLE", definition_sql=None
        ),
        ViewDefinition(
            schema="BW", name="vEmpty", table_type="VIEW", definition_sql=None
        ),
        ViewDefinition(
            schema="BW", name="vBlank", table_type="VIEW", definition_sql="   "
        ),
        ViewDefinition(
            schema="BW", name="tHidden", table_type="BASE TABLE", definition_sql="SELECT 1 FROM BW.X"
        ),
    ):
        payload = format_view_definition(
            defn, include_sql=True, reveal_allowed=True, demo=True
        )
        assert payload["sql_detected"] is False
        assert payload["sql_length"] == 0
        assert payload["sql_sha256"] is None
        assert payload["referenced_objects"] == []
        assert "definition_sql" not in payload


def test_demo_catalog_satisfies_protocol_and_is_deterministic():
    demo = DemoCatalog()
    assert isinstance(demo, CatalogSource)
    assert demo.is_demo is True
    assert demo.server_name == "demo-synapse"
    assert demo.database_name == "ondemand"
    assert demo.live_available() is True
    assert demo.schema_counts() == DemoCatalog().schema_counts()


def test_demo_catalog_contains_required_objects_and_columns():
    demo = DemoCatalog()
    counts = demo.schema_counts()
    assert sum(item.count for item in counts) == 8
    assert {
        (item.schema, item.table_type, item.count) for item in counts
    } == {
        ("BW", "BASE TABLE", 2),
        ("BW", "VIEW", 1),
        ("IND", "BASE TABLE", 1),
        ("IND", "VIEW", 3),
        ("IND_GOLD", "VIEW", 1),
    }

    bw_items, total, has_more = demo.list_tables(schema="BW", page=1, page_size=50)
    assert total == 3
    assert has_more is False
    assert {item.name: item.table_type for item in bw_items} == {
        "ListaMateriales_OH08-1": "BASE TABLE",
        "vStock_PT_Acuicola_OH20": "VIEW",
        "InformeStockRIM_OH13": "BASE TABLE",
    }

    columns, col_total, col_more = demo.list_columns(
        schema="IND", table="vMB51", page=1, page_size=100
    )
    assert col_more is False
    assert col_total == len(columns)
    assert any(column.name == "id_usuario" for column in columns)

    view = demo.get_view_definition(schema="BW", name="vStock_PT_Acuicola_OH20")
    assert view is not None
    assert view.table_type == "VIEW"
    assert view.definition_sql is not None
    assert extract_sql_references(view.definition_sql) == ["BW.Stock_PT_Acuicola_OH20"]
    assert "BW.FakeCommentTable" in view.definition_sql
    assert "IND.FakeLiteralTable" in view.definition_sql

    lista_view = demo.get_view_definition(schema="IND", name="vListaMateriales_OH08")
    assert lista_view is not None and lista_view.definition_sql is not None
    assert extract_sql_references(lista_view.definition_sql) == [
        "BW.ListaMateriales_OH08-1"
    ]

    base = demo.get_view_definition(schema="BW", name="ListaMateriales_OH08-1")
    assert base is not None
    assert base.table_type == "BASE TABLE"
    assert base.definition_sql is None
    assert demo.get_view_definition(schema="BW", name="Missing") is None
    assert demo.list_columns(schema="BW", table="Missing", page=1, page_size=10) is None


def test_demo_catalog_filters_and_has_more_boundaries_are_exact():
    demo = DemoCatalog()

    items, total, has_more = demo.list_tables(page=1, page_size=8)
    assert total == 8 and len(items) == 8 and has_more is False

    items, total, has_more = demo.list_tables(page=1, page_size=7)
    assert total == 8 and len(items) == 7 and has_more is True
    items, total, has_more = demo.list_tables(page=2, page_size=7)
    assert total == 8 and len(items) == 1 and has_more is False
    items, total, has_more = demo.list_tables(page=3, page_size=7)
    assert total == 8 and len(items) == 0 and has_more is False

    items, total, has_more = demo.list_tables(page=2, page_size=4)
    assert total == 8 and len(items) == 4 and has_more is False

    ind_items, ind_total, ind_more = demo.list_tables(
        schema="ind", table_type="VIEW", page=1, page_size=3
    )
    assert ind_total == 3
    assert len(ind_items) == 3
    assert ind_more is False
    assert {item.name for item in ind_items} == {
        "vListaMateriales_OH08",
        "vMB51",
        "vZPR_CONSULTA_ETIQ_N",
    }

    found, found_total, found_more = demo.list_tables(query="materiales", page=1, page_size=10)
    assert found_total == 3
    assert found_more is False
    assert {item.name for item in found} == {
        "ListaMateriales_OH08-1",
        "consolidadoMaterialesXLS",
        "vListaMateriales_OH08",
    }

    cols, total, has_more = demo.list_columns(
        schema="BW", table="ListaMateriales_OH08-1", page=1, page_size=2
    )
    assert total > 2
    assert len(cols) == 2
    assert has_more is True
    last_cols, total2, more2 = demo.list_columns(
        schema="BW", table="ListaMateriales_OH08-1", page=2, page_size=total - 2
    )
    assert len(last_cols) == 2
    assert total2 == total
    assert more2 is False


@pytest.mark.parametrize("sql,expected", [
    ("SELECT 1 AS \"O'Brien\", 'FROM BW.Hidden' FROM IND.Real", ["IND.Real"]),
    ("SELECT 1 AS [FROM BW.Fake] FROM IND.Real", ["IND.Real"]),
    ("SELECT * FROM ondemand.BW.[ListaMateriales_OH08-1] CROSS APPLY IND.vMB51",
     ["BW.ListaMateriales_OH08-1", "IND.vMB51"]),
    ("SELECT * FROM BW.IND.T", ["IND.T"]),
    ('FROM "bw"."A""B" JOIN IND.[X]]Y] -- FROM BW.Hidden', ['BW.A"B', 'IND.X]Y']),
    ("FROM (SELECT * FROM BW.Real) t JOIN [\u0131nd].Fake", ["BW.Real"]),
])
def test_lexical_references(sql, expected):
    assert extract_sql_references(sql) == expected


def test_ascii_only_filters():
    assert _error_code(validate_schema, "\u0131nd") == "invalid_schema"
    assert _error_code(validate_table_type, "v\u0131ew") == "invalid_table_type"


@pytest.mark.parametrize("sql", [
    "SELECT 'unterminated",
    'SELECT "unterminated',
    "SELECT [unterminated",
    "SELECT /* unterminated",
    "SELECT /* outer /* inner */ still open",
])
def test_sql_tokens_raise_on_unterminated_constructs(sql):
    with pytest.raises(SqlTokenizationError):
        list(_sql_tokens(sql))


def test_extract_sql_references_survives_quoted_and_bracketed_unterminated_tail():
    assert extract_sql_references(
        "SELECT * FROM BW.Real WHERE note = 'unterminated"
    ) == ["BW.Real"]
    assert extract_sql_references(
        "SELECT * FROM BW.Real WHERE note = [unterminated"
    ) == ["BW.Real"]
    assert extract_sql_references(
        'SELECT * FROM BW.Real WHERE note = "unterminated'
    ) == ["BW.Real"]


def test_sql_sha256_matches_utf8_lowercase_hex():
    sql = "SELECT 'ñ' AS [alias]"
    digest = sql_sha256(sql)
    assert digest == hashlib.sha256(sql.encode("utf-8")).hexdigest()
    assert digest == digest.lower()


@pytest.mark.parametrize("sql,expected", [
    (
        "SELECT TOP (10) material_id, m.lot AS lote, COUNT(*) cajas, "
        "SUM(m.kg) AS [Peso Real] FROM IND.vMB51 m WHERE m.material_id = '1'",
        ["material_id", "lote", "cajas", "Peso Real"],
    ),
    ("SELECT material_id, lot lote FROM IND.vMB51", ["material_id", "lote"]),
    ("SELECT cajas = COUNT(*) FROM IND.vMB51", ["cajas"]),
    ("SELECT DISTINCT TOP 5 material_id FROM IND.vMB51", ["material_id"]),
    ("SELECT * FROM IND.vMB51", []),
    ("SELECT t.*, material_id FROM IND.vMB51 t", ["material_id"]),
    ("SELECT COUNT(*), a + b FROM IND.vMB51", []),
    ("SELECT COUNT(*), material_id FROM IND.vMB51", ["material_id"]),
    ("SELECT 1 AS uno, 'texto' AS etiqueta", ["uno", "etiqueta"]),
    ("SELECT 1, 'x'", []),
    (
        "WITH q (n) AS (SELECT 1) "
        "SELECT n, n + 1 AS siguiente FROM q",
        ["n", "siguiente"],
    ),
    ("SELECT a FROM IND.t UNION ALL SELECT b FROM IND.u", ["a"]),
    ("SELECT a, A, b FROM IND.t", ["a", "b"]),
    ("SELECT [Delete], [Update] AS [Select] FROM IND.t", ["Delete", "Select"]),
    ("SELECT 1 AS [Peso Real] FROM IND.t", ["Peso Real"]),
    ("SELECT 1 AS [x;y] FROM IND.t", []),
    ("SELECT 'unterminated", []),
    ("", []),
    ("DELETE FROM IND.t", []),
])
def test_extract_select_columns(sql, expected):
    assert extract_select_columns(sql) == expected


@pytest.mark.parametrize("enabled", [True, False])
def test_status_keeps_endpoint_private(enabled):
    source = _Source(is_demo=False, available=enabled, server_name="private-endpoint")
    result = format_catalog_status(source=source, live_allowed=enabled,
                                   reveal_allowed=False, counts=None)
    assert "private-endpoint" not in str(result)
    assert result["server_name"] == "synapse-ondemand"
