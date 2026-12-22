from ..core.base_agent import ConversableAgent
from ..core.message import AgentReviewInfo


class SQLAnalystAgent(ConversableAgent):
    def review(self, output):
        return AgentReviewInfo(bool(output.columns), "COLUMN_COUNT" if not output.columns else "")
