"""根据已核验的业务粒度选择图形。"""


def kind(state, values):
    """仅完整品类净额份额可画环图。截断后的占比仍以全店净额为分母。"""
    if len(values) == 1:
        return "kpi"
    if state.commerce_group == "product":
        return "horizontal"
    if state.commerce_group == "category" and state.metric == "share" and not state.top:
        if any(row[0] is None for row in values):
            return "bar"
        total = sum(row[0] for row in values)
        if total > 0 and all(row[0] >= 0 and row[1] == total for row in values):
            return "donut"
    return "bar"
