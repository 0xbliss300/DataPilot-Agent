"""权限收紧时提示、数据库与缓存必须同时生效。"""
from tests.test_team import SessionCase
from datapilot_agent.resource.policy import ResourcePolicy
from datapilot_agent.resource.sqlite_db import SQLiteResource
from datapilot_agent.resource.base import QueryDenied


class PolicyTests(SessionCase):
    def test_restricted(self):
        policy = ResourcePolicy(allowed_columns={"orders": ("day",)}, allowed_functions=())
        db = SQLiteResource(self.path, policy=policy)
        self.assertEqual(db.schema.tables(), ["orders(day)"])
        self.assertFalse(db.schema.get_relations())
        self.assertNotIn("退款", db.schema.to_prompt())
        for sql in ("SELECT paid_cents FROM orders", "SELECT count(*) FROM orders",
                    "SELECT * FROM refunds"):
            with self.assertRaises(QueryDenied):
                db.execute(sql)
        self.assertEqual(len(db.execute("SELECT day FROM orders").rows), 3)

    def test_intersection(self):
        supplied = {"orders": ["id", "day"]}
        parent = ResourcePolicy(allowed_columns=supplied, allowed_tools={"month_offset"}, max_rows=2)
        supplied["orders"].append("paid_cents")
        child = parent.restrict(ResourcePolicy(allowed_columns={"orders": ("day", "paid_cents")},
                                               timeout_seconds=0.25))
        self.assertEqual(child.allowed_columns["orders"], ("day",))
        self.assertEqual((child.timeout_seconds, child.max_rows), (0.25, 2))
        self.assertFalse(child.allowed_tools)

    def test_limits(self):
        for kwargs in ({"max_rows": 101}, {"timeout_seconds": 3}, {"read_only": False},
                       {"allowed_tables": {"unknown"}}):
            with self.assertRaises(ValueError):
                ResourcePolicy(**kwargs)
