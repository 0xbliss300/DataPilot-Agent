"""只解析明确支持的经营问题。以数据清单为演示时钟，保留闭开日期区间。"""
from datetime import date
import re

from .metrics import COMMERCE_METRICS
from ..resource.commerce import LAST_COMPLETE_MONTH
from ..memory.types import BusinessState, DateRange, FieldSource

LABELS = dict(product="商品",category="品类",category_month="按月品类",user="全店",region="地区",trend="月份")
DIGITS = dict(zip("一二三四五六七八九十",range(1,11)))


def shift(day, offset):
    """以自然月为单位偏移到月初，跨年保留月份。"""
    year, m = divmod(day.year*12+day.month-1+offset,12)
    return date(year,m+1,1)


def _number(text):
    return DIGITS[text] if text in DIGITS else int(text)


def _period(text, old):
    text = text.replace("两个","二个")
    end = shift(date.fromisoformat(LAST_COMPLETE_MONTH+"-01"),1)
    recent = re.search(r"最近(\d+|[一二三四五六七八九十])个?(?:完整)?月",text)
    if recent:
        n = _number(recent[1])
        if not 1<=n<=12:
            raise ValueError
        return DateRange(shift(end,-n),end)
    year = re.search(r"(\d{4})年",text)
    y = int(year[1]) if year else old.target.start.year if old else shift(end,-1).year
    month = re.search(r"(\d+|[一二三四五六七八九十])月",text.replace("十一月","11月").replace("十二月","12月"))
    quarter = re.search(r"第?([1234一二三四])季度",text)
    if month:
        start = date(y,_number(month[1]),1)
        return DateRange(start,shift(start,1))
    if quarter:
        start = date(y,3*_number(quarter[1])-2,1)
        return DateRange(start,shift(start,3))
    if "半年" in text:
        start = date(y,7 if "下半年" in text else 1,1)
        return DateRange(start,shift(start,6))
    if old and not year and "全年" not in text:
        return old.target
    return DateRange(date(y,1,1),date(y+1,1,1))


def resolve(text, payload, version):
    """返回分析状态和缺失口径。非本模块支持的问题回交原解析器。"""
    pending = payload.pending.state if payload.pending else None
    old = pending if pending and pending.commerce_group else payload.confirmed
    if pending and pending.commerce_group and re.fullmatch("销量|实付金额|净销售额|退款金额率|退款订单率|金额|订单", text):
        text = "按"+text
    follow = re.fullmatch(r"(?:那)?(?:\d{4}年)?\d{1,2}月呢?|(?:改成|换成|按).{1,10}",text)
    if not (follow and old and old.commerce_group and old.permission_version==version):
        old = None
    if re.search(r"商品(?!(?i:top))[A-Za-z0-9]|按退款日|退款发生|退款时间|同比|相比|对比|\d+日|\d{4}-|去年|上个月|上月|本月|本周|今天", text):
        return None
    if re.search(r"今年|上季度|最近一年|最近半年|本季度|近[0-9一二两三四五六七八九十]+天|近[0-9]+日|第[5-9]季度",text):
        return None
    if "品类" in text or "分类" in text:
        group = "category_month" if re.search("趋势|走势|各月|每月|按月",text) else "category"
    elif "商品" in text or "产品" in text:
        group = "product"
    elif "地区" in text:
        group = "region"
    elif re.search("购买人数|购买用户|买家数|客单价|复购|下单人数", text) and not old:
        group = "user"
    elif re.search(r"走势|趋势|月度经营分析|各月|每月|按月|环比|最近.{1,5}月", text) and not re.search(r"比上|比去|\d月比",text):
        group = "trend"
    elif old:
        group = old.commerce_group
    else:
        return None
    if re.search(r"家居|数码|运动|美妆|食品|服饰|华东|华北|华南|最低|倒数|最少|按周|按日|\d+月.*\d+月",text):
        return None
    if group in ("user","region","product") and re.search("逐月|分月|各月|每月|按月|趋势|走势|环比", text):
        return None
    metric = max(((len(a),key) for key,s in COMMERCE_METRICS.items() if group in s.groups
                  for a in s.aliases if a in text), default=(0,""))[1]
    if group=="trend":
        metric = "trend"
    if group in ("user","region") and "客单价" in text and re.search("购买人数|购买用户|买家数",text):
        metric = "combined"
    if group=="category_month" and not metric and not re.search("实付|退款|订单|人数|销量",text) and re.search("趋势|走势",text):
        metric = "net"
    if old and pending and group=="category" and not metric and text in ("按金额","按订单"):
        metric = "amount_rate" if text=="按金额" else "order_rate"
    if old and not metric and re.fullmatch(r"那?(\d{4}年)?\d+月呢?", text):
        metric = old.metric
    missing = ""
    if group=="category" and "退款率" in text and metric not in ("amount_rate","order_rate"):
        missing = "请指定退款金额率还是退款订单率。"
    elif group=="product" and not metric and re.search("最好|畅销|排行|排名|前|最高|top",text,re.I):
        missing = "请指定按销量、实付金额还是净销售额排名。"
    elif not metric:
        return None
    top = re.search(r"(?:前|top)(\d+|[一二三四五六七八九十])",text,re.I)
    n = _number(top[1]) if top else old.top if old else int(bool(re.search("最高|最好|最大|最多",text)))
    if group not in ("category","product") or metric=="unsold":
        n = 0
    if top and not 1<=n<=100:
        raise ValueError
    return BusinessState(metric=metric,target=_period(text,old),commerce_group=group,top=n,
                         dimensions=(LABELS[group],),permission_version=version,
                         sources=(FieldSource("metric","inherited" if old else "explicit",payload.turn),)),missing
