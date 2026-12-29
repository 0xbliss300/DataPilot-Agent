"""本机历史接口。所有变更复用问答锁，避免删除后进行中的请求重新写回。"""
import json
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

from .verification.commerce_spec import CATEGORIES, REGIONS, shift

ROUTE = "/api/conversations"
METRICS = ("净销售额", "实付金额", "退款金额", "销量", "订单数", "购买人数")


def drill_options(result):
    """只为已核对的品类表提供可下钻范围。时间必须能无损表示为已支持的查询。"""
    s = result.display_state
    if not (result.verified and result.table and s and s.commerce_group == "category" and s.target):
        return None
    start, end = s.target.start, s.target.end
    length = (end.year-start.year)*12 + end.month-start.month
    if length == 1:
        period = f"{start.year}年{start.month}月"
    elif length == 12 and start.month == 1:
        period = f"{start.year}年"
    elif length == 6 and start.month in (1, 7):
        period = f"{start.year}年" + ("上半年" if start.month == 1 else "下半年")
    elif length == 3 and start.month in (1, 4, 7, 10):
        period = f"{start.year}年第{(start.month+2)//3}季度"
    else:
        from .resource.commerce import LAST_COMPLETE_MONTH
        if not 1 <= length <= 12 or shift(end,-1).isoformat()[:7] != LAST_COMPLETE_MONTH:
            return None
        period = f"最近{length}个完整月"
    return dict(period=period, region=s.region, metric={"paid":"实付金额","refund":"退款金额",
                "orders":"订单数","buyers":"购买人数"}.get(s.metric,"净销售额"))


def drill_question(fields):
    """按维表编号和白名单重建独立问题，不接收客户端提供的 SQL 或已确认业务状态。"""
    if not isinstance(fields, dict) or fields.keys() != {"category_id","period","region","metric","top"}:
        raise ValueError
    key, period, region, metric, top = (fields[k] for k in ("category_id","period","region","metric","top"))
    if (type(key) is not int or not 1 <= key <= len(CATEGORIES) or metric not in METRICS
            or region not in ("", *REGIONS) or type(top) is not int or not 1 <= top <= 100
            or not re.fullmatch(r"(?:[1-9][0-9]{3}年(?:(?:[1-9]|1[0-2])月|[上下]半年|第[1-4]季度)?|最近(?:[1-9]|1[0-2])个完整月)",period)):
        raise ValueError
    return f"新问题，{period}{region}{CATEGORIES[key-1]}商品{metric}前{top}名"


def history_request(handler, chats):
    """校验路由、参数与方法，返回 JSON，不向浏览器暴露数据库异常。"""
    if not handler.allowed():
        return handler.send({}, 403)
    store = chats.store
    if not store:
        return handler.send({"enabled":False, "items":[]}, 200 if handler.command=="GET" and
                            urlsplit(handler.path).path == ROUTE else 404)
    try:
        url = urlsplit(handler.path)
        match = re.fullmatch(ROUTE+r"(?:/([0-9a-f]{32})(/reset)?)?", url.path)
        if not match:
            raise LookupError
        sid, reset = match.groups()
        method = handler.command
        if method == "GET" and not sid:
            args = parse_qs(url.query, max_num_fields=2)
            if args.keys() - {"q","offset"} or any(len(v)!=1 for v in args.values()):
                raise ValueError
            q = args.get("q",[""])[0]
            offset = int(args.get("offset",[0])[0])
            if len(q)>100 or not 0 <= offset <= 10**8:
                raise ValueError
            listing = store.listing(chats.versions(), q, offset, chats.persistence.history_page_size)
            return handler.send(dict(enabled=True, **listing))
        if url.query or reset and method!="POST":
            raise ValueError
        if method == "GET":
            return handler.send(chats.detail(sid))
        body = {}
        if method in ("POST","PATCH"):
            size = int(handler.headers.get("Content-Length",0))
            if not 0<size<=2048 or handler.headers.get_content_type()!="application/json":
                raise ValueError
            body = json.loads(handler.rfile.read(size))
            if not isinstance(body,dict):
                raise ValueError
        with chats.lock:
            versions = chats.versions()
            if method=="POST" and not sid:
                if body.keys()-{"dual"} or type(body.get("dual",False)) is not bool:
                    raise ValueError
                dual = body.get("dual",False)
                if dual and (chats.client.provider=="templates" or not chats.main_client()):
                    raise ValueError
                sid = store.create(dual,versions)
            else:
                store.info(sid, versions)
                if method=="PATCH" and body.keys()=={"title"} and isinstance(body["title"],str):
                    title = body["title"].strip()
                    if not 1<=len(title)<=80:
                        raise ValueError
                    store.change(sid,"rename",title)
                elif method=="DELETE" or method=="POST" and reset and not body:
                    store.change(sid,"delete" if method=="DELETE" else "reset")
                    chats.evict(sid, reports=method=="DELETE")
                else:
                    raise ValueError
        return handler.send(dict(session=sid))
    except (sqlite3.Error, OSError, RuntimeError):
        return handler.send({"error":"会话存储异常，请检查本地历史文件。"},500)
    except LookupError:
        return handler.send({"error":"会话已删除或不可访问。"},404)
    except (ValueError,TypeError):
        return handler.send({"error":"历史请求参数无效。"},400)
