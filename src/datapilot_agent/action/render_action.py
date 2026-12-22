from .base import QueryResult


class RenderAction:
    def __init__(self, labels=None):
        self.labels = labels

    def run(self, output: QueryResult) -> str:
        """渲染缓存结果，保留原始金额单位和 NULL。"""
        def row(values):
            cells = ("NULL" if x is None else str(x).replace("|", "\\|").replace("\n", " ")
                     for x in values)
            return "| " + " | ".join(cells) + " |"

        lines = [row(self.labels or output.columns), row(["---:"] * len(output.columns))]
        lines.extend(row(values) for values in output.rows)
        if not output.rows:
            lines.append("没有匹配记录")
        return "\n".join(lines)
