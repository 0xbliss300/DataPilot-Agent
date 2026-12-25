"""单题按阈值，批次按冻结首轮的共同题集分配。"""
from random import Random


from ..core.config import VerificationConfig


class Policy:
    def __init__(self, strategy=None, *, threshold=None, seed=None, ratio=None, config=None):
        """冻结复查参数，仅抽样器、题集和已用资格归本实例持有。"""
        if config is None:
            config = VerificationConfig(
                "F" if strategy is None else strategy, .5 if threshold is None else threshold,
                .3 if ratio is None else ratio, seed,
            )
        elif not isinstance(config, VerificationConfig) or any(
            x is not None for x in (strategy, threshold, seed, ratio)
        ):
            raise ValueError("复查配置无效或重复")
        self._config = config
        self.random = Random(config.seed)
        self.selected = None
        self.used = set()

    config = property(lambda self: self._config)
    strategy = property(lambda self: self.config.strategy)
    threshold = property(lambda self: self.config.risk_threshold)
    ratio = property(lambda self: self.config.probe_budget_ratio)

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
        return self.decide(item_id, risk)[0]

    def decide(self, item_id, risk):
        """一次性返回是否触发与原因。随机抽样和批次扣款均只发生一次。"""
        if self.strategy == "F":
            return False, "DISABLED"
        if self.selected is not None:
            if item_id not in self.selected:
                return False, "NOT_SELECTED"
            if item_id in self.used:
                return False, "QUOTA_USED"
            self.used.add(item_id)
            return True, "SELECTED"
        if self.strategy == "H":
            return (True, "SAMPLED") if self.random.random() < self.ratio else (False, "NOT_SAMPLED")
        return (True, "THRESHOLD_MET") if risk >= self.threshold else (False, "BELOW_THRESHOLD")


def revision_stats(outcomes):
    """仅供离线评测，输入已修订题的首轮与最终判分布尔对。"""
    revised = fixed = regressed = 0
    for before, after in outcomes:
        revised += 1
        fixed += int(not before and after)
        regressed += int(before and not after)
    return dict(revised=revised, fixed=fixed, regressed=regressed)
