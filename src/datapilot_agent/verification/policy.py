"""单题按阈值，批次按冻结首轮的共同题集分配。"""
from random import Random


class Policy:
    def __init__(self, strategy="F", *, threshold=.5, seed=None, ratio=.3):
        """在线 I 使用风险阈值，H 按比例抽样。参数越界拒绝运行。"""
        if strategy not in ("F", "H", "I") or not 0 <= threshold <= 1 or not 0 <= ratio <= 1:
            raise ValueError("策略须为 F/H/I，阈值和比例须在 [0,1]")
        self.strategy = strategy
        self.threshold = threshold
        self.ratio = ratio
        self.random = Random(seed)
        self.selected = None
        self.used = set()

    @classmethod
    def batch(cls, strategy, scores, *, ratio=.3, seed=42):
        """scores 为成功、非空且探针适用的题号到风险分映射。每组共享一个实例。"""
        policy = cls(strategy, ratio=ratio, seed=seed)
        ids = sorted(scores)
        quota = int(len(ids) * ratio)
        if strategy == "H":
            selected = policy.random.sample(ids, quota)
        elif strategy == "I":
            selected = sorted(ids, key=lambda key: -scores[key])[:quota]
        else:
            selected = []
        policy.selected = frozenset(selected)
        return policy

    def claim(self, item_id, risk):
        """同步编排中每道入选题最多消耗一次双快照资格，包括探针失败。"""
        if self.selected is not None:
            if item_id not in self.selected or item_id in self.used:
                return False
            self.used.add(item_id)
            return True
        if self.strategy == "H":
            return self.random.random() < self.ratio
        return self.strategy == "I" and risk >= self.threshold


def revision_stats(outcomes):
    """仅供离线评测，输入已修订题的首轮与最终判分布尔对。"""
    revised = fixed = regressed = 0
    for before, after in outcomes:
        revised += 1
        fixed += int(not before and after)
        regressed += int(before and not after)
    return dict(revised=revised, fixed=fixed, regressed=regressed)
