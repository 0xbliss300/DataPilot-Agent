import unittest

from datapilot_agent.action.payloads import RenderInput
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.results import QueryResult
from datapilot_agent.core.context import AgentContext


class RenderTests(unittest.TestCase):
    def render(self, rows, **kwargs):
        payload = RenderInput(QueryResult(("v",), rows, 0), **kwargs)
        return RenderAction().run(AgentContext("c", "r", "test"), payload)

    def test_null_escaping_and_warning(self):
        output = self.render(((None,), ("A|B\nC",)), labels=("金额分",),
                             summary="汇总", warnings=("PROBE_ERROR",))
        self.assertEqual(output.data.content, "| 金额分 |\n| ---: |\n| NULL |\n| A\\|B C |\n汇总"
                                      "\n\n探针运行失败，未完成复查。")
        self.assertEqual(output.warning_codes, ("PROBE_ERROR",))

    def test_empty(self):
        self.assertIn("没有匹配记录", self.render(()).data.content)
