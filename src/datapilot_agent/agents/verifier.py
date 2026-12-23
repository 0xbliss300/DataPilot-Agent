"""月度结果核对。只验证当前快照，不推断其他数据分布下的正确性。"""
from dataclasses import replace


class VerifierAgent:
    @staticmethod
    def select_monthly(candidate, reference):
        """逐行比较月份与整数指标，允许顺序和别名不同，保留重复行。"""
        if (candidate is not None and len(candidate.columns) == len(reference.columns)
                and all(isinstance(row[0], str) and all(type(v) is int for v in row[1:])
                        for row in candidate.rows)
                and tuple(sorted(candidate.rows)) == reference.rows):
            return replace(candidate, columns=reference.columns, rows=tuple(sorted(candidate.rows))), "model"
        return reference, "fallback"
