"""独立 Python 逐行判分。只读合成库，不调用线上指标解析、SQL 模板或核验器。"""
from collections import defaultdict, Counter
from contextlib import closing
import sqlite3


def expected_rows(path, turn):
    """按题库标注的范围与输出粒度生成原始行。金额单位为整数分。"""
    kind, metric, start, end = (turn[k] for k in ("group","metric","start","end"))
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        orders = {i:(u,d,p) for i,u,d,p in db.execute("SELECT * FROM orders") if start<=d<end}
        refunds = Counter()
        for _,oid,item,cents,_ in db.execute("SELECT * FROM refunds"):
            refunds[item] += cents
        users = {i:r for i,_,r in db.execute("SELECT * FROM users")}
        products = {i:(cat,name) for i,cat,name in db.execute("SELECT * FROM products")}
        cats = dict(db.execute("SELECT * FROM categories"))
        items = list(db.execute("SELECT * FROM order_items"))
    group = defaultdict(list)
    if kind in ("product","category","category_month"):
        for i,oid,pid,qty,paid in items:
            if oid not in orders:
                continue
            cat,name = products[pid]
            key = (pid,name) if kind=="product" else (cat,cats[cat])
            if kind=="category_month":
                key = (orders[oid][1][:7],*key)
            group[key].append((oid,qty,paid,refunds[i]))
        if metric=="unsold":
            return [[i,n] for i,(_,n) in sorted(products.items()) if (i,n) not in group]
        rows = []
        for key, lines in sorted(group.items()):
            gross = sum(l[2] for l in lines)
            refund = sum(l[3] for l in lines)
            values = dict(quantity=[sum(l[1] for l in lines)], paid=[gross], net=[gross-refund],
                          refund=[refund], share=[gross-refund], amount_rate=[refund,gross],
                          order_rate=[len({l[0] for l in lines if l[3]}),len({l[0] for l in lines})],
                          buyers=[len({orders[l[0]][0] for l in lines})],
                          orders=[len({l[0] for l in lines})])
            rows.append([*key,*values[metric]])
        return rows
    if kind=="trend":
        by_order = Counter()
        for i,oid,*_ in items:
            by_order[oid] += refunds[i]
        for oid,(_,d,paid) in orders.items():
            group[d[:7]].append((paid,by_order[oid]))
        return [[month,sum(x for x,_ in lines),sum(y for _,y in lines),sum(x-y for x,y in lines),len(lines)]
                for month,lines in sorted(group.items())]
    if kind=="user":
        group[()]
    for uid,_,paid in orders.values():
        group[(users[uid],) if kind=="region" else ()].append((uid,paid))
    rows = []
    for key, lines in sorted(group.items()):
        counts = Counter(u for u,_ in lines)
        repeat = sum(n>=2 for n in counts.values())
        paid = sum(p for _,p in lines) if lines else None
        values = dict(buyers=[len(counts)], avg=[paid,len(lines)], repeat=[repeat],
                      repeat_rate=[repeat,len(counts)], combined=[len(counts),paid,len(lines)])
        rows.append([*key,*values[metric]])
    return rows


def displayed_values(turn, rows):
    """原始值须先通过独立判分。用整数除法另算四舍五入、排名、比率及相邻自然月。"""
    from fractions import Fraction
    from datetime import date,timedelta

    def fixed(n,d=100):
        if not d or n is None:
            return "不可计算"
        scaled = (abs(n)*200+d)//(2*d)
        return ("-" if n<0 else "") + f"{scaled//100}.{scaled%100:02d}"

    def percent(n,d):
        return fixed(n*100,d)+"%" if d else "不可计算"

    group,metric = turn["group"],turn["metric"]
    if group=="trend":
        monthly = {r[0]:r[1:] for r in rows}
        before = date.fromisoformat(turn["start"])
        expected = []
        while True:
            current = (before+timedelta(days=32)).replace(day=1)
            if str(current)>=turn["end"]:
                return expected
            line = [str(current)[:7]]
            previous = monthly.get(str(before)[:7])
            values = monthly.get(line[0])
            for i in range(4):
                if not values:
                    line += ["缺数据"]*3
                    continue
                fmt = str if i==3 else fixed
                line.append(fmt(values[i]))
                if previous:
                    delta = values[i]-previous[i]
                    line.extend((fmt(delta),percent(delta,previous[i])))
                else:
                    line.extend(("缺数据","缺数据"))
            expected.append(tuple(line))
            before = current

    def score(r):
        if metric in ("amount_rate","order_rate"):
            return Fraction(r[-2],r[-1]) if r[-1] else -1
        return r[-1]

    ranked = group in ("product","category") and metric!="unsold"
    ordered = sorted(rows,key=lambda r:(-score(r),r[0]))[:turn["top"] or None] if ranked else rows
    total = sum(r[-1] for r in rows) if metric=="share" else None
    expected = []
    for row in ordered:
        line = [fixed(v) if unit=="分" else v for unit,v in zip(turn["units"],row)]
        if metric=="share":
            line.extend([fixed(total),percent(row[-1],total)])
        elif metric in ("amount_rate","order_rate","repeat_rate"):
            line.append(percent(*row[-2:]))
        elif metric in ("combined","avg"):
            line.append(fixed(row[-2],row[-1]*100))
        if ranked:
            line.append(1+sum(score(other)>score(row) for other in rows) if score(row)>=0 else "不可计算")
        expected.append(tuple(line))
    return expected
