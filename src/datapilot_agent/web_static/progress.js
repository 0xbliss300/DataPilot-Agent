// 只展示有事件或结果支撑的阶段。一个请求内允许多次查数与核验。
function progress(events=[], data) {
  const box=el(log,'div','','progress');
  const stages=['理解问题','拆解任务','查询','核对','汇总'];
  const seen=new Set();
  for(const e of events) {
    const i = /Planner|Replanning|Executor/.test(e.name)?1:/Verifier/.test(e.name)?3:
      /SQLAction|SQLAnalyst/.test(e.name)?2:/query_sales|compare_months|Clarifier|MainAgent/.test(e.name)?0:-1;
    if(i>=0) seen.add(i);
  }
  const ok=data?.reason==='SUCCESS';
  if(data?.verified || data?.report_id) seen.add(3);
  if(data && (data.report_id || data.main_calls && ok)) seen.add(4);
  if(!seen.size && !data) {el(box,'span','等待处理…');return;}
  const last=[...seen].at(-1);
  stages.forEach((stage,i)=>{
    if(!seen.has(i)) return;
    const pending=!data && last===i;
    const warn=data && !ok && last===i;
    const state=pending?'进行中':warn?'未完成':data&&ok?'已执行':'已触发';
    el(box,'span',(pending?'◌ ':warn?'! ':data&&ok?'✓ ':'· ')+stage,
       pending?'running':warn?'partial':'').title=state;
  });
}

function executionDetails(data) {
  const tools=data.steps || data.tools || [data];
  const attempts=tools.flatMap(t=>t.attempts||[]);
  const retries=tools.reduce((n,t)=>n+Math.max(0,(t.attempts||[]).filter(a=>!a.verification).length-1),0);
  const u=data.usage || {};
  const panel=el(log,'details','','execution');
  const state=data.report_missing?'部分核验':data.verified?'已核验':'未核验';
  el(panel,'summary','执行详情　·　'+state+'　·　'+(data.elapsed??'—')+' 秒');
  const stats=el(panel,'div','','stats');
  for(const [title,n] of [['主模型',data.main_calls],['SQL 模型',data.calls],['查库',data.executions],
      ['命中缓存',tools.reduce((n,t)=>n+(t.cache_hits||0),0)],['SQL 重试',data.archived?data.retries:retries],
      ['输入 Token',u.input_tokens],['输出 Token',u.output_tokens],['总 Token',u.total_tokens]]) {
    const item=el(stats,'div');
    el(item,'small',title);
    el(item,'strong',n??'未提供');
  }
  if(data.archived) el(panel,'span','历史记录仅保留执行摘要，未保存 SQL 和错误原文。');
  else if(attempts.length) el(panel,'span','SQL 明细见对应结果的「查看 SQL」。');
  timeline(data.events||[],panel);
}
