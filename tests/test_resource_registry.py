"""注册、角色隔离与结构化 Schema。"""
from unittest import TestCase

from tests.test_team import SessionCase
from datapilot_agent.resource import Resource, ResourceInfo, ResourcePolicy, ResourceRegistry, ResourceType, SQLResource
from datapilot_agent.resource.errors import ResourceAlreadyRegistered, ResourceDenied, ResourceNotFound
from datapilot_agent.resource.pack import ResourcePack
from datapilot_agent.resource.probe import ProbeResource
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.resource.tool import MonthOffsetInput, MonthOffsetResult, ToolResource, ToolSpec, date_tools, month_offset
from datapilot_agent.action.results import QueryResult
from datapilot_agent.resource.types import QueryResult as SharedResult


class LegacySQL:
    info = ResourceInfo("legacy_db", ResourceType.SQL, "旧查询接口")

    def execute(self, sql, **limits):
        return QueryResult(("n",), ((1,),), 0)


class RegistryBoundaryTests(TestCase):
    def test_requires_instances_with_declared_capabilities(self):
        for resource_type in ResourceType:
            declaration = type("Declaration", (), {"info": ResourceInfo("declared", resource_type, "声明")})()
            with self.subTest(resource_type=resource_type), self.assertRaises(TypeError):
                ResourceRegistry().register(declaration)
            with self.subTest(pack_type=resource_type), self.assertRaises(TypeError):
                ResourcePack({"declared": declaration})
        for resource in (LegacySQL, SchemaResource, ProbeResource, ToolResource):
            with self.subTest(resource=resource), self.assertRaises(TypeError):
                ResourceRegistry().register(resource)

    def test_legacy_sql_requires_both_limit_keywords(self):
        class UnboundedSQL(LegacySQL):
            def execute(self, sql, *, timeout_seconds):
                raise AssertionError("注册时不得执行查询")

        registry = ResourceRegistry()
        with self.assertRaises(TypeError):
            registry.register(UnboundedSQL())
        resource = LegacySQL()
        registry.register(resource)
        registry.freeze()
        pack = registry.create_pack({resource.info.name})
        self.assertIs(pack.get(resource.info.name, ResourceType.SQL), resource)

    def test_registered_name_and_type_cannot_drift(self):
        resource = LegacySQL()
        registry = ResourceRegistry()
        registry.register(resource)
        registry.freeze()
        original = resource.info
        pack = registry.create_pack({original.name})
        with self.assertRaises(ResourceDenied):
            ResourcePack({"alias": resource})

        for info in (ResourceInfo("renamed", ResourceType.SQL, "改名"),
                     ResourceInfo(original.name, ResourceType.TOOL, "改类型"),
                     ResourceInfo(original.name, ResourceType.SQL, "改版本", "2")):
            with self.subTest(info=info):
                resource.info = info
                self.assertEqual(registry.list_resources(), (original,))
                with self.assertRaises(ResourceDenied):
                    registry.get(original.name)
                with self.assertRaises(ResourceDenied):
                    pack.get(original.name, info.resource_type)
                with self.assertRaises(ResourceDenied):
                    pack.restrict({original.name})

    def test_registry_freezes_tool_definitions_and_policy(self):
        tools = ToolResource(ResourcePolicy())
        spec = ToolSpec("month_offset", "月份", MonthOffsetInput, MonthOffsetResult, month_offset)
        tools.register(spec)
        registry = ResourceRegistry()
        registry.register(tools)
        registry.freeze()
        pack = registry.create_pack({tools.info.name})
        granted = pack.get(tools.info.name, ResourceType.TOOL)
        with self.assertRaises(ResourceDenied):
            granted.policy = ResourcePolicy(allowed_tools={spec.name})
        with self.assertRaises(ResourceDenied):
            granted.register(spec)
        self.assertEqual(granted.list_tools(), ())


class RegistryTests(SessionCase):
    def test_protocol(self):
        self.assertIs(QueryResult, SharedResult)
        self.assertIsInstance(self.db, SQLResource)
        self.assertIsInstance(date_tools(), Resource)
        self.assertNotIsInstance(date_tools(), SQLResource)

    def test_freeze(self):
        r = ResourceRegistry()
        r.register(self.db)
        self.assertTrue(r.contains("business_db"))
        self.assertEqual(r.list_resources(), (self.db.info,))
        with self.assertRaises(ResourceAlreadyRegistered):
            r.register(self.db)
        with self.assertRaises(ResourceNotFound):
            r.get("missing")
        r.freeze()
        with self.assertRaises(ResourceDenied):
            r.register(date_tools())

    def test_no_escalation(self):
        r = ResourceRegistry()
        r.register(self.db)
        r.register(ProbeResource())
        r.register(SchemaResource())
        r.freeze()
        p = r.create_pack({"probe_db", "sales_schema"})
        self.assertIsInstance(p.get("probe_db", ResourceType.PROBE), ProbeResource)
        with self.assertRaises(ResourceDenied):
            p.get("probe_db", ResourceType.SQL)
        with self.assertRaises(ResourceDenied):
            p.get("business_db")
        with self.assertRaises(ResourceDenied):
            p.restrict({"probe_db"}).restrict({"sales_schema"})

    def test_schema_metadata(self):
        schema = self.db.schema
        self.assertEqual(schema.get_table("orders").primary_key, "id")
        self.assertEqual(schema.get_columns("orders")[2].dtype, "INTEGER")
        self.assertEqual(schema.get_relations()[0].cardinality, "one_to_many")
        self.assertEqual(schema.tables(), SchemaResource.tables())
        self.assertIn("YYYY-MM-DD", schema.to_prompt())
        with self.assertRaises(TypeError):
            schema.columns["hidden"] = ()

    def test_snapshot_isolation(self):
        db = ProbeResource().snapshot([(123, "2025-03-01", 100)], [])
        self.assertFalse(hasattr(db, "uri"))
        for _ in range(2):
            self.assertEqual(db.execute("SELECT id FROM orders").rows, ((123,),))
        self.assertEqual(self.db.executions, 0)
