from ..action.payloads import SQLInput
from ..core.base_agent import ConversableAgent
from ..core.message import AgentReviewInfo


class SQLAnalystAgent(ConversableAgent):
    def act(self, response):
        """将本次模型输出绑定到当前候选，复用团队的只读执行入口。"""
        return self.team.execute_sql(SQLInput(response.sql, self.team.state.candidate_id))

    def review(self, output):
        return AgentReviewInfo(bool(output.columns), "COLUMN_COUNT" if not output.columns else "")
