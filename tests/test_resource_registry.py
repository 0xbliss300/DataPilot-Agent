"""注册、角色隔离与结构化 Schema。"""
from tests.test_team import SessionCase
from datapilot_agent.resource import Resource, ResourceRegistry, ResourceType, SQLResource
from datapilot_agent.resource.errors import ResourceAlreadyRegistered, ResourceDenied, ResourceNotFound
from datapilot_agent.resource.probe import ProbeResource
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.resource.tool import date_tools
from datapilot_agent.action.results import QueryResult
from datapilot_agent.resource.types import QueryResult as SharedResult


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
