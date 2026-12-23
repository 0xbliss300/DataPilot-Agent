"""仅识别演示库能明确判断的意图，最终权限仍由数据库执行器把关。"""
import re

from ..action.clarify_action import ClarifyAction


class ClarifierAgent:
    @staticmethod
    def denied(text):
        """在外部委派前先拦截明确的越权请求。"""
        return bool(re.search(r"用户表|隐私表|密码|手机号|sqlite_(?:master|schema)|users_secret|删除表|删库",
                              re.sub(r"\s+", "", text), re.I))

    def resolve(self, memory, question):
        """返回提前回复的代码和内容，或返回已确认的月度查询动作。"""
        text = re.sub(r"\s+", "", question).rstrip("？?。")
        pending = memory.pending_comparison
        memory.pending_comparison = False
        if self.denied(text):
            return "DENIED", "仅允许查询已授权的订单和退款字段。"
        if re.search(r"品类|商品分类|order_items|products", text, re.I):
            return "UNSUPPORTED", "当前演示库缺少商品和订单明细，暂不支持品类分析。"

        # 只接受完整匹配，避免丢弃用户附加的筛选条件。
        pair = r"(\d{4})年(0?[1-9]|1[0-2])月(?:比|相比|和|与)(?:(\d{4})年)?(0?[1-9]|1[0-2])月"
        report = re.fullmatch(pair + "订单退款净销售额汇总", text)
        if report:
            return "MONTHLY", ClarifyAction.from_match(report, "经营汇总")
        monthly = re.fullmatch(r"按月统计" + pair + r"的?净销售额(?:，列出月份和净销售额)?", text)
        if monthly:
            return "MONTHLY", ClarifyAction.from_match(monthly, "月度")
        comparison = re.fullmatch(pair + r"净销售额(?:下降|变化)(?:了)?多少[，,]?(?:按)?(百分比|金额)", text)
        if pending and not comparison:
            comparison = re.fullmatch(pair + r"[，,]?(?:按)?(百分比|金额)", text)
        if comparison:
            return "MONTHLY", ClarifyAction.from_match(comparison, comparison[5])
        if re.fullmatch(r"净销售额(?:下降|变化)了?多少", text) or (
                pending and re.fullmatch(pair + r"|百分比|金额", text)):
            memory.pending_comparison = True
            return "CLARIFY", "请给出目标月、基准月和单位，例如 2025年4月比3月，按百分比（或按金额）。"
        return None, None
