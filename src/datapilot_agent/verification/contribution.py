"""经营变化只使用已核验整数分，禁止用显示文本或模型给出的总计对账。"""
from ..core.errors import ContractViolationError


def reconcile(base, current, changes=None):
    """输入两期的实付、退款、净额及可选分组变化，返回三项贡献分。不平衡时拒绝汇总。"""
    for paid, refund, net in (base, current):
        if not all(type(v) is int for v in (paid,refund,net)) or paid-refund != net:
            raise ContractViolationError("METRIC_MISMATCH","实付减退款与净额不一致。")
    paid, refunds, net = current[0]-base[0], base[1]-current[1], current[2]-base[2]
    if changes is not None and sum(changes) != net:
        raise ContractViolationError("METRIC_MISMATCH","品类变化合计与全店净额变化不一致。")
    return paid, refunds, net


def check_details(rows, expected):
    """两期分别核对明细合计，避免两期错额相互抵消。"""
    if not rows or any(type(v) is not int for row in rows for v in row[:3]):
        raise ContractViolationError("INVALID_ROWS","缺少可核对的分组金额。")
    if tuple(sum(row[i] for row in rows) for i in range(3)) != tuple(expected):
        raise ContractViolationError("METRIC_MISMATCH","明细合计与上级两期金额或变化不一致。")
