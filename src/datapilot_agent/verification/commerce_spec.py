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
    if re.search("上个?月", text) and not re.search(r"\d+月",text):
        return DateRange(shift(end,-1),end)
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


def _single(text, payload, version):
    """返回分析状态和缺失口径。非本模块支持的问题回交原解析器。"""
    pending = payload.pending.state if payload.pending else None
    old = pending if pending and pending.commerce_group else payload.confirmed
    if pending and pending.commerce_group and re.fullmatch("销量|实付金额|净销售额|退款金额率|退款订单率|金额|订单", text):
        text = "按"+text
    follow = re.fullmatch(r"(?:那)?(?:\d{4}年)?\d{1,2}月呢?|(?:改成|换成|按).{1,10}",text)
    if not (follow and old and old.commerce_group and old.permission_version==version):
        old = None
    if re.search(r"商品(?!(?i:top))[A-Za-z0-9]|按退款日|退款发生|退款时间|同比|相比|对比|\d+日|\d{4}-|去年|本月|本周|今天", text):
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
    top = re.search(r"(?:前|top)(\d+|[一二三四五六七八九十])(?!个?月)",text,re.I)
    n = _number(top[1]) if top else old.top if old else int(bool(re.search("最高|最好|最大|最多",text)))
    if group not in ("category","product") or metric=="unsold":
        n = 0
    if top and not 1<=n<=100:
        raise ValueError
    return BusinessState(metric=metric,target=_period(text,old),commerce_group=group,top=n,
                         dimensions=(LABELS[group],),permission_version=version,
                         sources=(FieldSource("metric","inherited" if old else "explicit",payload.turn),)),missing


# 与 commerce-v1 维表约定一致。用户输入只能命中固定枚举。
REGIONS = ("华东", "华南", "华北")
CATEGORIES = ("家居", "数码", "运动", "美妆", "食品", "服饰")
COMPARE = ("net", "paid", "refund", "quantity", "orders", "buyers")


def resolve(text, payload, version, snapshot=""):
    """先解析仅依赖上一轮的操作，再解析独立经营问题。没有唯一实体时停止查数。"""
    from dataclasses import replace
    from ..memory.resolver import merge_commerce
    old = payload.confirmed
    if re.match(r"^(新问题|换个?话题|另问|重新查询)[，,:：]?", text):
        text = re.sub(r"^(新问题|换个?话题|另问|重新查询)[，,:：]?", "", text)
        payload = replace(payload, confirmed=None, pending=None)
        old = None
    if not old or not old.commerce_group:
        old = None
    pending = payload.pending.state if payload.pending else None
    if pending and pending.commerce_group and (
            pending.permission_version != version or pending.snapshot_id != snapshot):
        payload = replace(payload,pending=None)
        pending = None
    stale = old and (old.permission_version != version or old.snapshot_id != snapshot)
    ordinal = re.search(r"第([一二三四五六七八九十]|\d+)名",text)
    refer = ordinal or re.search("这个品类|该品类|这个商品|它们|这几款|排名第一",text)
    regions = [r for r in REGIONS if r in text]
    categories = [c for c in CATEGORIES if c in text]
    def clarify(message):
        return BusinessState(metric="scope"), message

    if re.search("城市|省份|街道|仓库|门店|渠道|品牌",text) and (regions or categories or old):
        return clarify("当前查询只支持地区、品类和商品筛选，请明确范围。")
    if len(re.findall(r"第(?:[一二三四五六七八九十]|\d+)名",text))>1 or ("降序" in text and "升序" in text):
        return clarify("请明确一个名次及排序方向。")
    if len(regions)>1 or len(categories)>1 or re.search("华中|西北|西南|东北|华西",text):
        return clarify("请指定一个已支持的地区或品类。")
    if re.search("按退款日|退款发生|退款时间|同比|按周|按日|去年|本月|本周|今天",text):
        return None
    month_only = re.fullmatch(r"那?(?:\d{4}年)?\d+月呢?", text)
    follow = bool(refer or month_only or re.match(r"^(?:换成|改成|改为|只看|取消地区限制|不限地区|不限品类|重新看全店|"
                                    r"看前|和前一个月|和上个?月|与上个?月|那上个?月|按商品$|按品类$|取消比较)",text))
    if stale and (follow or re.fullmatch(r"那?\d+月呢?",text)):
        return clarify("数据或授权版本已变化，请重新查询排行和范围。")
    if stale:
        old = None
        payload = replace(payload, confirmed=None)
    if refer and not old:
        return clarify("缺少可引用的排名，请先查询排行。")
    top = re.search(r"(?:前|top)(\d+|[一二三四五六七八九十])(?!个?月)",text,re.I)
    if top and not 1 <= _number(top[1]) <= 100:
        raise ValueError
    if old and follow and not (payload.pending and not refer and text.startswith(("换成","改成"))):
        group, metric = old.commerce_group, old.metric
        changes = {}
        if re.search(r"\d+月|\d{4}年",text):
            if len(re.findall(r"\d+月",text))>1 or re.search(r"\d+日",text):
                return clarify("请指定一个目标月份。")
            changes["target"]=_period(text,old)
        if "升序" in text or "降序" in text:
            changes["ordering"]="asc" if "升序" in text else "desc"
        if "下降最多" in text:
            if old.comparison!="change" or not old.category_id or not old.baseline:
                return clarify("没有可引用的下降品类，请先分析两月变化。")
            amount = re.search(r"([一二三四五六七八九十]|\d+)款",text)
            count = _number(amount[1]) if amount else old.top
            if not 1 <= count <= 100:
                raise ValueError
            changes.update(top=count,product_ids=())
        if refer:
            refs = old.ranking
            if not ordinal and "排名第一" not in text and "品类" in text and old.category_id:
                changes.update(category_id=old.category_id,category_name=old.category_name)
            else:
                index = _number(ordinal[1]) if ordinal else 1
                if (not refs or index<1 or index>len(refs) or
                        (not ordinal and "排名第一" not in text and len(refs)!=1) or
                        ("品类" in text and group != "category") or
                        ("这个商品" in text and group != "product")):
                    return clarify("上轮没有唯一可用的排名，请明确名次或重新查询排行。")
                key, name = refs[index-1]
                if group=="category":
                    changes.update(category_id=key, category_name=name, product_ids=())
                elif group=="product":
                    changes["product_ids"]=(key,)
                else:
                    return clarify("请先查询商品或品类排名。")
        if "不限品类" in text or "重新看全店" in text:
            changes.update(category_id=None, category_name="", product_ids=(), top=0)
            if "全店" in text:
                changes.update(region="")
        elif categories:
            changes.update(category_id=CATEGORIES.index(categories[0])+1,category_name=categories[0],product_ids=())
        if regions:
            changes["region"]=regions[0]
        if "取消地区限制" in text or "不限地区" in text:
            changes["region"]=""
        if "商品" in text and "这个商品" not in text:
            group="product"
        elif "按品类" in text:
            group="category"
            changes["product_ids"]=()
        new_metric = max(((len(a),k) for k,m in COMMERCE_METRICS.items() for a in m.aliases
                          if a in text and group in m.groups and a!="贡献"),default=(0,""))[1]
        if new_metric:
            metric=new_metric
        elif "贡献" in text and group=="product":
            metric="net"
        elif re.match("换成|改成|改为",text) and not re.search("商品|品类|升序|降序",text):
            return clarify("请明确可用的统计指标。")
        if "退款率" in text and not new_metric:
            return clarify("请指定退款金额率还是退款订单率。")
        if top:
            changes["top"]=_number(top[1])
        if changes.get("category_id",old.category_id) and group not in ("category","product","category_month"):
            return clarify("请按商品或品类查询该范围。")
        if "取消比较" in text:
            changes.update(baseline=None,comparison="",product_ids=())
        if re.fullmatch("那上个?月呢?",text):
            changes["target"]=DateRange(shift(old.target.start,-1),old.target.start)
        period = changes.get("target",old.target)
        if "target" in changes and old.baseline and "取消比较" not in text:
            if period.end!=shift(period.start,1):
                return clarify("请指定单个比较月份。")
            changes["baseline"]=DateRange(shift(period.start,-1),period.start)
        if re.search(r"(和|与)(前一个月|上个?月).*比",text):
            if group not in ("category","product") or metric not in COMPARE:
                return clarify("请指定商品或品类的可比较指标。")
            if period.end != shift(period.start,1):
                return clarify("请先指定单个统计月份。")
            changes.update(baseline=DateRange(shift(period.start,-1),period.start),comparison="fixed")
            if group=="product" and not changes.get("product_ids"):
                # 只有同口径的商品排名可直接冻结。跨维度时根据本期商品重选，绝不复用品类编号。
                if (old.commerce_group=="product" and old.metric==metric and period==old.target
                        and not {"category_id","region","top","ordering"}.intersection(changes)):
                    if not old.ranking:
                        return clarify("没有可比较的本期商品，请先查询排行。")
                    changes["product_ids"]=tuple(i for i,_ in old.ranking)
                else:
                    changes["comparison"]="select_current"
                    changes["product_ids"]=()
        if group not in COMMERCE_METRICS[metric].groups or (old.baseline and metric not in COMPARE):
            return clarify("当前维度不支持该指标，请明确分组与口径。")
        if not changes and not new_metric and group==old.commerce_group:
            return clarify("请明确要修改的条件。")
        changes.update(commerce_group=group,dimensions=(LABELS[group],),metric=metric)
        return merge_commerce(old, changes, payload.turn, version), ""

    clean = text
    for name in regions+categories:
        clean = clean.replace(name,"")
    if categories and "商品" not in clean and "品类" not in clean:
        clean += "品类"
    result = _single(clean, payload, version)
    if not result:
        if regions or categories:
            return clarify("请明确地区或品类下的指标及分组。")
        return None
    state, missing = result
    if state.is_followup:
        prior = pending if pending and pending.commerce_group else old
        if prior:
            state=replace(state,category_id=prior.category_id,category_name=prior.category_name,
                          region=prior.region,product_ids=prior.product_ids,ordering=prior.ordering)
    if categories:
        if state.commerce_group not in ("category","product","category_month"):
            return clarify("请按商品或品类查询该范围。")
        state=replace(state,category_id=CATEGORIES.index(categories[0])+1,category_name=categories[0])
    ordering = state.ordering
    if "升序" in text or "降序" in text:
        ordering = "asc" if "升序" in text else "desc"
    return replace(state,ordering=ordering,region=regions[0] if regions else state.region,snapshot_id=snapshot),missing



def goal(text, context):
    """识别两个月净额变化分析。缺少明确月份时仅接受最近两个完整月的明确表达。"""
    if not (re.search("贡献|拆解|归因|影响最大|为什么|下降最多|经营变化|原因|分析.*变化",text)
            and re.search("净额|净销售额|经营|品类",text)):
        return None
    if not re.search(r"对比|变化|相比|环比|下降|最近[两二2]|月比",text):
        return None
    if re.search("同比|退款日|去年|本月|季度|半年|按日|按周|上周|华中|东北|西北|西南",text):
        raise ValueError
    regions = [r for r in REGIONS if r in text]
    if len(regions)>1 or any(c in text for c in CATEGORIES) or re.search("城市|省份|门店|渠道|品牌",text):
        raise ValueError
    matches = list(re.finditer(r"(?:(\d{4})年)?(\d{1,2})月",text))
    if len(matches)==2:
        year = next((int(m[1]) for m in matches if m[1]),int(LAST_COMPLETE_MONTH[:4]))
        dates = [date(int(m[1] or year),int(m[2]),1) for m in matches]
        if not matches[1][1] and dates[0].month==12 and dates[1].month==1:
            dates[1]=date(year+1,1,1)
        base, target = sorted(dates)
        if shift(base,1)!=target:
            raise ValueError
    elif not matches and re.search("最近[两二2]个?(?:完整)?月|上个?月|近两月",text):
        target=date.fromisoformat(LAST_COMPLETE_MONTH+"-01")
        base=shift(target,-1)
    elif len(matches)==1 and re.search("环比|上个?月|前一个月",text):
        target=_period(text,None).start
        base=shift(target,-1)
    else:
        return None
    top = re.search(r"前([一二三四五六七八九十]|\d+)(?!个?月)",text)
    count = _number(top[1]) if top else 3
    if not 1 <= count <= 100:
        raise ValueError
    return BusinessState(metric="net",commerce_group="category",dimensions=("品类",),
                         baseline=DateRange(base,target),target=DateRange(target,shift(target,1)),
                         comparison="change",ordering="asc",top=count,region=regions[0] if regions else "",
                         snapshot_id=context.snapshot_id,permission_version=context.permission_version)
