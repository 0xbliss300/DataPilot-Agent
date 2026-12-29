"""两月经营分析。主模型只确认月份与指标，依赖、实体绑定及金额对账由程序执行。"""
from dataclasses import dataclass, replace
from functools import partial

from .planner import PlannerAgent, complete
from .main_agent import SalesTool
from ..action.commerce_render import _decimal, _rate, comparison
from ..action.render_action import RenderAction
from ..action.payloads import RenderInput
from ..core.errors import ContractViolationError, request_status
from ..core.middleware import TracingMiddleware
from ..core.state import RunState
from ..memory.business_memory import with_ranking
from ..memory.types import BusinessState, DateRange
from ..resource.types import QueryResult
from ..verification.contribution import reconcile, check_details


@dataclass(frozen=True)
class Step:
    """范围携带指标、两期、分组和筛选，依赖仅引用已完成的步骤号。"""
    title: str
    scope: BusinessState
    depends: tuple[int, ...]
    expected: str


def _confirm(main, context, question, target, session, state, clock):
    generation = context.child("main")
    first, last = target.baseline.month, target.target.month
    messages = [dict(role="system",content=(
        f"请调用 plan_monthly 确认本次净额变化分析的月份和指标。基期 {first}，本期 {last}。"
        "必须包含 paid、refunds、net，可附加 orders。品类和商品下钻由程序按实际编号完成。")),
        dict(role="user",content=question)]
    with session.tracer.span(generation.request_id,"main.generate",**generation.trace_fields(),
                             agent="MainAgent", executed=False) as event:
        try:
            _, calls = complete(main,messages,generation,clock,event,tools=True,
                                client_prompt=context.prompt_version)
        finally:
            state.main_calls += int(event["executed"])
    params = calls[0][1] if len(calls)==1 else None
    if (not isinstance(params,dict) or set(params)!={"start","end","steps"}
            or (params["start"],params["end"])!=(first,last)
            or not isinstance(params["steps"],list) or not all(type(s) is str for s in params["steps"])
            or len(set(params["steps"]))!=len(params["steps"])
            or not {"paid","refunds","net"} <= set(params["steps"]) <= {"paid","refunds","net","orders"}):
        raise ContractViolationError("INVALID_PLAN","计划月份或指标不匹配，未执行查询。")


def _group(planner, step):
    """超过单次行数限制时按编号分页。所有页完成前不展示局部排名。"""
    scope = step.scope
    try:
        return planner.commerce_query(scope,step.title)
    except ContractViolationError as exc:
        if exc.code!="QUERY_LIMIT" or planner.replans>=2:
            raise
    planner.replans += 1
    size = planner.context.execution.max_rows
    planner.emit("Replanning",f"{step.title} 超过行数限制，按编号每批 {size} 项")
    rows, pages = [], []
    with planner._span("planner.replan",replan_strategy="split"):
        while True:
            page = replace(scope,batch_size=size,batch_offset=len(rows))
            item = planner.commerce_query(page,f"{step.title} · 第 {len(pages)+1} 批")
            pages.append(item)
            # 子表包含工作用的排序结果，分页阶段不做 Top N 截断。
            points = [(r[0],r[1],*v[:2]) for r,v in zip(item.table.rows,item.display_values)]
            rows.extend(points)
            if len(points)<size:
                break
    if len({r[0] for r in rows})!=len(rows):
        raise ContractViolationError("INVALID_ROWS","批次间实体重复。")
    table,note,raw = comparison(scope, QueryResult((),tuple(rows),0),"分批结果已按编号合并。")
    return replace(pages[0],question=step.title,table=table,display_state=scope,
                   display_values=raw,reply=note,attempts=tuple(a for p in pages for a in p.attempts),
                   calls=sum(p.calls for p in pages), executions=sum(p.executions for p in pages))


def _publish(planner, state, item, scope, step):
    """只发布已核对结果。CLI 和网页共同使用同一份结果表。"""
    scope = with_ranking(scope,item.table)
    title = step.title
    item = replace(item,question=title,display_state=scope,step_id=len(state.steps)+1,
                   depends_on=step.depends,expected_output=step.expected)
    state.steps += (item,)
    planner.emit("VerifierAgent",f"{title} · 已核对 {len(item.table.rows)} 行")
    return scope


def _execute(planner, target, state, lines):
    base, current = target.baseline, target.target
    overview = replace(target,metric="trend",commerce_group="trend",dimensions=("月份",),
                       target=DateRange(base.start,current.end),comparison="overview",top=0)
    steps = [Step("步骤1 · 两月经营总览",overview,(),"实付、退款、净额、订单数"),
             Step("步骤2 · 品类贡献",replace(target,top=0),(1,),"品类编号、名称、基期、本期")]
    expected = None
    # 商品步骤的范围依赖品类实际结果，通过对账后才追加到队列。
    for index, step in enumerate(steps,1):
        if any(i>len(state.steps) for i in step.depends):
            raise ContractViolationError("INVALID_PLAN","前置步骤未完成。")
        planner.emit("Executor",step.title+" · "+step.expected)
        with planner._span("planner.query",step=index):
            item = planner.commerce_query(step.scope,step.title) if index==1 else _group(planner,step)
        with planner._span("planner.check",step=index) as check:
            if index==1:
                absent = [r[0] for r,v in zip(item.table.rows,item.display_values) if v[0] is None]
                if absent or len(item.display_values)!=2:
                    raise ContractViolationError("INVALID_ROWS","缺少月份数据 "+"、".join(absent))
                before, after = (r[0:9:3] for r in item.display_values)
                paid, refunds, delta = reconcile(before,after)
                expected = (before[2],after[2],delta)
                _publish(planner,state,item,step.scope,step)
                rate = _rate(delta,before[2]) if before[2]>0 else "不可计算"
                lines.append(f"净额从 {_decimal(before[2])} 元变为 {_decimal(after[2])} 元，"
                             f"变化 {_decimal(delta)} 元，变化率 {rate}。实付变化贡献 {_decimal(paid)} 元，"
                             f"退款变化贡献 {_decimal(refunds)} 元。[步骤1 第1至2行]")
            else:
                raw = item.display_values
                check_details(raw,expected)
                if index==2:
                    reconcile(before,after,[r[2] for r in raw])
                scope = step.scope
                # 商品层先用全部商品对账，再截取并按可加总口径补足其余项。
                if index==3:
                    scope = replace(scope,top=target.top)
                    source = tuple((row[0],row[1],*v[:2]) for row,v in zip(item.table.rows,raw))
                    table,note,raw = comparison(scope,QueryResult((),source,0),
                        f"品类 {scope.category_name}（编号 {scope.category_id}），按下单日。")
                    check_details(raw,expected)
                    item = replace(item,table=table,display_values=raw,reply=note)
                state.business_state = _publish(planner,state,item,scope,step)
                table = item.table
                if index==2:
                    if raw[0][2]>=0:
                        lines.append("各品类均未下降，停止下钻。[步骤2 全表]")
                        break
                    key,name = table.rows[0][:2]
                    expected = raw[0][:3]
                    lines.append(f"{name}下降最多，贡献 {_decimal(expected[2])} 元。[步骤2 第1行]")
                    products = replace(target,commerce_group="product",dimensions=("商品",),top=0,
                                       category_id=key,category_name=name)
                    steps.append(Step("步骤3 · 商品贡献",products,(2,),"商品编号、名称、基期、本期"))
                else:
                    for pos,(row,vals) in enumerate(zip(table.rows,raw),1):
                        lines.append(f"{row[1]} 变化 {_decimal(vals[2])} 元。[步骤3 第{pos}行]")
            check["approved"]=True
    lines.append("以上为金额贡献，无法据此确认价格、促销或库存等原因。")


def run_business(session, context, question, target, emit, clock, main=None):
    """同一根预算下运行已授权计划。失败保留已核对表格，不覆盖上次成功快照。"""
    emit = emit or (lambda *_: None)
    memory = session.memory
    state = RunState(stage="PLAN")
    lines = [f"按下单日比较 {target.baseline.month} 与 {target.target.month}，范围 {target.region or '全店'}。"]
    trace = TracingMiddleware(session.tracer)
    plan_context = context.child("planner")
    results = []
    tool = SalesTool(session,emit,parent=plan_context,clock=clock)
    planner = PlannerAgent(main,tool,emit,results,context=plan_context,clock=clock)
    release = partial(trace.around,context,"memory.release")
    with trace.around(context,"request",agent="MainAgent" if main else "AgentTeam") as root, \
            memory.execution_scope(context,release_span=release):
        try:
            context.budget.check(clock())
            if main:
                emit("MainAgent","确认比较月份和经营指标")
                _confirm(main,context,question,target,session,state,clock)
            emit("PlannerAgent","经营总览 → 品类变化 → 下降最多品类的商品")
            with planner._span("planner.run"):
                _execute(planner,target,state,lines)
            context.budget.check(clock())
            memory.confirm_result(context,state.business_state,status="SUCCESS",verified=True,
                                  check_budget=lambda:context.budget.check(clock()),
                                  span=partial(trace.around,context,"memory.commit"))
            state.stop_reason, state.stage, state.evidence_verified = "SUCCESS","DONE",True
        except (ValueError, RuntimeError, TimeoutError) as exc:
            state.stop_reason = planner.pipeline.classify_error(context,"planner.run",exc).code
            state.stage = "FAILED"
            missing = "、".join(("经营总览","品类贡献","商品下钻")[len(state.steps):])
            lines.append(f"未完成 {missing or '最终核对'}。{state.stop_reason} · {exc}")
            root.update(status=request_status(state.stop_reason),error_code=state.stop_reason)
            emit("PlannerAgent",lines[-1])
        state.plan_summary = "\n\n".join(lines)
        state.llm_calls = sum(r.calls for r in results)
        state.sql_executions = sum(r.executions for r in results)
        state.cache_hits = sum(r.cache_hits for r in results)
        root.update(main_calls=state.main_calls, llm_calls=state.llm_calls,sql_calls=state.sql_executions,
                    tool_calls=len(results),replans=planner.replans,stop_reason=state.stop_reason)
        memory.conversation.append(context.conv_id,question,state.plan_summary,state.stop_reason,
                                   local=not main,request_id=context.request_id)
    session.last_state = state
    return state


def render_steps(state):
    """命令行追加逐步原表，方便按摘要的行号复核。"""
    action = RenderAction()
    return "\n\n".join([state.plan_summary, *(s.question+"\n"+action.run(
        None,RenderInput(s.table)).data.content for s in state.steps)])
