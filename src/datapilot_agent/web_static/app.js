const $ = selector => document.querySelector(selector);
const input = $('textarea'), log = $('#log'), scrollArea = $('#scroll');
const chats = [];
let offline = false;
let current, busy = false, mainModel = '';
function mode() {
  const dual = current.dual;
  $('#dual').classList.toggle('selected', dual);
  $('#local').classList.toggle('selected', !dual);
  $('h1').textContent = dual ? '想分析哪段经营数据？' : '今天想查什么数据？';
  $('#welcome p').textContent = dual ? '可以对比月份、拆解销售变化，或汇总半年经营情况。' :
    '可查询 2023 年 11 月至 2025 年 4 月的订单和退款。';
  if (offline && !dual) $('#welcome p').textContent = '用 2025 年演示订单查看经营趋势、商品排行和品类占比。';
  $('#notice').hidden = !dual;
  $('#notice').textContent = mainModel ?
    'MainAgent · ' + mainModel + '　问题、近期对话及有限查询结果将发送至配置的 API。' :
    'MainAgent 尚未配置。在 DataPilot-Agent 的 .env 填写 OPENAI_API_KEY、OPENAI_BASE_URL 和 OPENAI_MODEL，保存后重新点击“双模型对话”。';
  input.placeholder = dual ? '和 MainAgent 对话，或请它查询数据…' : '输入数据问题，或继续追问…';
}

function el(parent, tag, text = '', cls = '') {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  parent.append(node);
  return node;
}

async function check() {
  const status = $('#status');
  try {
    const data = await (await fetch('/api/status')).json();
    mainModel = data.main;
    if (data.offline) {
      $('#dual').disabled = true;
      $('#dual').title = '内置分析仅支持本地查询';
      $('.hint').textContent = 'Enter 发送　·　Shift + Enter 换行　·　金额单位见图表';
    }
    if (offline !== !!data.offline) {
      offline = !!data.offline;
      if (!current.turns.length) samples();
      suggestions(current);
    }
    mode();
    status.classList.toggle('on', data.online);
    status.textContent = offline ? '内置分析 · 离线可用' : data.model + (data.online ? ' · 本地在线' : ' · 未连接');
  } catch {
    status.classList.remove('on');
    status.textContent = '网页服务已离线';
  }
}
check();
setInterval(check, 30000);

function show(chat) {
  current = chat;
  mode();
  input.value = '';
  input.disabled = !!chat.stale;
  $('#send').disabled = !!chat.stale;
  historyUI.notice(chat.stale?'数据版本已变化。历史结果仅供查看，请新建对话重新查询。':'');
  if (chat.stale) el($('#history-alert'),'button','新建并重新查询').onclick=()=>{
    const question=chat.turns[0]?.q;
    fresh(chat.dual);
    input.value=question||'';
    input.focus();
  };
  $('nav').replaceChildren();
  if (!historyUI.draw()) for (const item of chats) {
    const b = el($('nav'), 'button', item.turns[0]?.q || '新对话', item === current ? 'active' : '');
    b.onclick = () => { if (!busy) show(item); };
  }
  $('#welcome').hidden = !!chat.turns.length;
  if (!chat.turns.length) samples();
  suggestions(chat);
  window.resultCharts?.clear();
  log.replaceChildren();
  for (const turn of chat.turns) render(turn);
  scrollArea.scrollTop = scrollArea.scrollHeight;
  if(!chat.stale && !chat.turns.length) input.focus();
}

function fresh(dual = current?.dual || false) {
  if (busy) return;
  historyUI.drawer(false);
  if (historyUI.enabled) chats.length = 0;
  if (chats[0]?.turns.length === 0) chats.shift();
  chats.unshift({turns: [], session: '', dual});
  show(chats[0]);
}

function timeline(events, parent=log) {
  const list = el(parent, 'div', '', 'steps');
  for (const step of events) {
    const line = el(list, 'div', '', step.name === 'Replanning' ? 'replan' :
      step.name === 'PlannerAgent' ? 'plan' : '');
    el(line, 'b', step.name);
    el(line, 'span', step.detail);
    el(line, 'small', step.seconds + ' s');
  }
}

const MD_SENTINELS = ['\u200A', '\u2009', '\u2006', '\u2005', '\u2004'];
const MD_FENCE_RE = /^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:\n {0,3}\1[~`]* *(?=\n|$)|$)/gm;
const MD_INLINE_CODE_RE = /(`+)(?:(?!\1|\n\n)[\s\S])+?\1/g;
const MD_NON_SPACE_PUNCT = /[^\s\p{P}\p{S}]/u;
const MD_PUNCT = /[\p{P}\p{S}]/u;
const MD_CJK = /[\u3000-\u303F\u4E00-\u9FFF\uFF00-\uFFEF]/;
// 匹配同行或同段内成对的 *** / ** / ~~ / *，仅在边界触发 CommonMark 标点界定符限制时补哨兵空白。
const MD_PAIR_RE = /(?<!\\)(\*\*\*|\*\*|~~|\*)(?![\s*])((?:(?!\n\n)[\s\S])+?)(?<![\s\\])\1/g;

// 兼容 CommonMark 对中文标点紧邻 ** / * / ~~ 的界定符限制，不改动代码块与行内代码。
function preprocessMarkdown(text, sentinel) {
  if (!sentinel) return text;
  const fixChunk = chunk => {
    const codes = [];
    // 用带括号的占位符暂代行内代码，既保护代码内容，又保留反引号作为标点的边界属性。
    const masked = chunk.replace(MD_INLINE_CODE_RE, m => `(\uE000${codes.push(m) - 1})`);
    const fixed = masked.replace(MD_PAIR_RE, (match, delim, inner, offset, str) => {
      if (delim === '*' && inner.includes('*')) return match;
      if (delim.startsWith('*') && (str[offset - 1] === '*' || str[offset + match.length] === '*')) return match;
      const prev = str[offset - 1] || '';
      const next = str[offset + match.length] || '';
      const first = inner[0] || '';
      const last = inner[inner.length - 1] || '';
      const isSingleEm = delim === '*';
      const needBefore = prev && MD_NON_SPACE_PUNCT.test(prev) && MD_PUNCT.test(first) &&
        (!isSingleEm || MD_CJK.test(prev) || MD_CJK.test(first));
      const needAfter = next && MD_PUNCT.test(last) && MD_NON_SPACE_PUNCT.test(next) &&
        (!isSingleEm || MD_CJK.test(last) || MD_CJK.test(next));
      return (needBefore ? sentinel : '') + match + (needAfter ? sentinel : '');
    });
    return fixed.replace(/\(\uE000(\d+)\)/g, (_, i) => codes[i]);
  };
  let out = '', last = 0;
  for (const m of text.matchAll(MD_FENCE_RE)) {
    out += fixChunk(text.slice(last, m.index)) + m[0];
    last = m.index + m[0].length;
  }
  return out + fixChunk(text.slice(last));
}

// 只按词法标记创建允许的元素。模型输出的 HTML、图片及链接地址不交给浏览器执行或加载。
function appendMarkdown(parent, tokens, sentinel = '') {
  if (!Array.isArray(tokens)) return;
  const clean = s => (sentinel && typeof s === 'string' ? s.replaceAll(sentinel, '') : (s ?? ''));
  for (const token of tokens) {
    const {type, text, tokens: children} = token;
    switch (type) {
      case 'strong': case 'em': case 'del': case 'blockquote':
        appendMarkdown(el(parent, type), children, sentinel);
        break;
      case 'paragraph': case 'heading':
        appendMarkdown(el(parent, type === 'paragraph' ? 'p' : 'h' + token.depth), children, sentinel);
        break;
      case 'br': case 'hr':
        el(parent, type);
        break;
      case 'code': case 'codespan':
        el(type === 'code' ? el(parent, 'pre') : parent, 'code', text);
        break;
      case 'escape':
        parent.append(clean(text));
        break;
      case 'html':
        if (/^<br\s*\/?>$/i.test(clean(token.raw).trim())) el(parent, 'br');
        else parent.append(clean(token.raw));
        break;
      case 'list': {
        const list = el(parent, token.ordered ? 'ol' : 'ul');
        if (token.ordered && Number.isInteger(token.start)) list.start = token.start;
        for (const item of token.items) appendMarkdown(el(list, 'li'), item.tokens, sentinel);
        break;
      }
      case 'table': {
        const table = el(el(parent, 'div', '', 'grid'), 'table');
        const row = (section, cells, tag) => {
          const tr = el(section, 'tr');
          for (const cell of cells) {
            const td = el(tr, tag, '', cell.align || '');
            appendMarkdown(td, cell.tokens, sentinel);
          }
        };
        row(el(table, 'thead'), token.header, 'th');
        const body = el(table, 'tbody');
        for (const cells of token.rows) row(body, cells, 'td');
        break;
      }
      case 'space': break;
      case 'text':
        if (children) appendMarkdown(parent, children, sentinel);
        else parent.append(clean(text));
        break;
      default:
        parent.append(clean(token.raw));
    }
  }
}

function renderReply(text) {
  const box = el(log, 'div', '', 'reply');
  const raw = String(text);
  try {
    const sentinel = MD_SENTINELS.find(ch => !raw.includes(ch)) || '';
    const tokens = marked.lexer(preprocessMarkdown(raw, sentinel), {gfm:true, breaks:true});
    appendMarkdown(box, tokens, sentinel);
  } catch {
    // 解析器加载失败或回复嵌套过深时，保留完整原文。
    box.textContent = raw;
    box.classList.add('plain');
  }
}

function render({q, data, events}) {
  el(log, 'div', q, 'user');
  const bot = el(log, 'div', 'DataPilot', 'bot');
  bot.prepend($('.brand svg').cloneNode(true));
  progress(data?.events || events, data);
  if (!data) return el(log, 'p', '处理中…');
  if (data.error) return el(log, 'div', data.error, 'warn');
  if(data.reason==='CLARIFY' || data.reason==='MISSING_TOPIC') el(log,'strong','请补充分析条件','partial');
  else if(data.reason==='TIMEOUT') el(log,'strong','执行超时，请缩小范围后重试。','partial');
  if (data.steps || data.tools) {
    const tools = data.steps || data.tools;
    for (const [i, tool] of tools.entries()) {
      const step = tool.step;
      el(log, 'div', step ? tool.question : '查询 ' + (i+1) + ' · ' + tool.question, 'toolTitle');
      if (step) {
        const source = step.depends_on.length ? '依据步骤 '+step.depends_on.join('、') : '经营总览';
        el(log,'div',source+' · '+step.expected+' · 已核对','step-scope');
      }
      renderTool(tool);
      if (tool.reply && !data.reply?.includes(tool.reply)) renderReply(tool.reply);
    }
    if (data.steps || tools.some(t=>t.step)) {
      el(log, 'strong', data.reason === 'SUCCESS' ? '经营分析结论' : '部分结果 · 计划未完成');
    } else if (data.main_calls) el(log, 'strong', data.events.some(e => e.name === 'PlannerAgent') ? '计划执行结果' :
      data.events.some(e => e.name === 'compare_months') ? '月度汇总' : 'MainAgent');
  } else renderTool(data);
  if (data.reply) renderReply(data.reply);
  if (data.report_id) renderReport(log, data);
  executionDetails(data);
}

function renderTool(data) {
  const sqlHost = data.attempts.length ? el(log,'details','','step-sql') : log;
  if (sqlHost !== log) el(sqlHost,'summary','查看 SQL · '+data.attempts.length+' 条');
  for (const [index, attempt] of data.attempts.entries()) {
    const card = el(sqlHost, 'div', '', 'sql');
    const label = offline && data.visualization ? '内置分析 SQL' : attempt.verification ? (data.source === 'fallback' ? '验证 SQL · 已兜底' : '验证 SQL') : '模型生成 SQL';
    const bar = el(card, 'div', label + (index && !attempt.verification ? ' · 重试 ' + index : '') + (attempt.cached ? ' · 缓存' : ''), 'bar');
    const copy = el(bar, 'button', '复制 SQL');
    copy.onclick = async () => {
      try { await navigator.clipboard.writeText(attempt.sql); copy.textContent = '已复制'; }
      catch { copy.textContent = '请手动复制'; }
      setTimeout(() => copy.textContent = '复制 SQL', 1600);
    };
    const pre = el(card, 'pre');
    // 仅用文本节点展示模型内容和数据库字段。
    attempt.sql.split(/\b(SELECT|FROM|WHERE|WITH|AS|AND|OR|LEFT|JOIN|ON|GROUP BY|ORDER BY|LIMIT|SUM|COUNT|COALESCE|BETWEEN|IN|DISTINCT)\b/gi)
      .forEach((part, i) => el(pre, 'span', part, i % 2 ? 'kw' : ''));
    if (attempt.error && attempt.error !== data.reply) el(sqlHost, 'div', attempt.error, 'warn');
  }
  if (data.table) {
    const {columns, rows} = data.table;
    const drill = data.drill && !current.stale ? index => drilldown(data,index) : null;
    if (drill && rows.length) el(log,'div','点击图表或表格中的品类，查看商品排行。','drill-hint');
    el(log, 'strong', '查询结果 · ' + rows.length + ' 行');
    const table = el(el(log, 'div', '', 'grid'), 'table');
    const head = el(el(table, 'thead'), 'tr');
    columns.forEach(name => el(head, 'th', name));
    const body = el(table, 'tbody');
    for (const [index,row] of rows.entries()) {
      const tr = el(body, 'tr');
      row.forEach((value,col) => {
        if (drill && col===1 && row[0]) el(el(tr,'td'),'button',value,'drill-link').onclick=()=>drill(index);
        else el(tr, 'td', value ?? 'NULL');
      });
    }
    if (!rows.length) el(log, 'div', '没有匹配记录，请尝试扩大时间或地区范围。');
    else if (data.visualization) window.resultCharts?.mount(table.parentElement, data.visualization, drill);
  }
}

async function send(q, drill) {
  if (busy || current.stale || !q.trim()) return;
  if (q.trim() === '/reset') {
    if (!current.session || !historyUI.enabled) return fresh();
    busy=true;
    try {
      const res=await fetch('/api/conversations/'+current.session+'/reset',{method:'POST',
        headers:{'Content-Type':'application/json'},body:'{}'});
      if (!res.ok) throw new Error();
      input.value='';
      current.reset=true;
      $('#follow').hidden=true;
      historyUI.notice('已重置条件，保留历史记录。');
    } catch { historyUI.notice('未能重置条件，请检查本地服务。'); }
    finally { busy=false; }
    return;
  }
  if (current.dual && !mainModel) {
    await check();
    if (!mainModel || busy) return;
  }
  busy = true;
  const turn = {q: q.trim(), events: []};
  current.reset = false;
  current.turns.push(turn);
  show(current);
  input.disabled = true;
  document.querySelectorAll('#send,#new,#mobile,nav button').forEach(b => b.disabled = true);
  try {
    const res = await fetch('/api/chat', {method:'POST', headers:{'Content-Type':'application/json',Accept:'application/x-ndjson'},
      body:JSON.stringify({question:turn.q, session:current.session, dual:current.dual, drill})});
    if (!res.ok) { turn.data = await res.json(); return; }
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let tail = '';
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      const lines = (tail + value).split('\n');
      tail = lines.pop();
      for (const line of lines) {
        const packet = JSON.parse(line);
        if (packet.event) {
          turn.events.push(packet.event);
          const pending = log.lastElementChild;
          pending.previousElementSibling.remove();
          progress(turn.events);
          log.append(pending);
          scrollArea.scrollTop = scrollArea.scrollHeight;
        } else turn.data = packet.result;
      }
    }
    if (turn.data.session) current.session = turn.data.session;
    if (turn.data.stale) current.stale=true;
  } catch {
    turn.data = {error:'网页服务连接失败，请检查本地服务。'};
  } finally {
    busy = false;
    input.disabled = false;
    document.querySelectorAll('#send,#new,#mobile').forEach(b => b.disabled = false);
    show(current);
    if(historyUI.enabled) await historyUI.refresh();
    check();
  }
}

$('form').onsubmit = e => { e.preventDefault(); send(input.value); };
input.onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    send(input.value);
  }
};
// 所有示例都通过正常问答入口执行，不预填答案。
const questions = [
  [['销售概览','2025年3月净销售额是多少，单位分？'],
   ['订单统计','2024年上半年一共有多少笔订单？'],
   ['月度对比','2025年4月比3月净销售额变化了多少？']],
  [['退款汇总','2025年3月的退款金额是多少，单位分？'],
   ['实付金额','2024年1月的实付金额是多少，单位分？'],
   ['订单趋势','按月统计2024年上半年的订单数。']],
  [['经营分析','分析2024年上半年经营情况，找出净销售额最高和最低的月份。'],
   ['能力介绍','你好，你能帮我分析哪些数据？'],
   ['变化分析','2025年4月比3月净销售额为什么下降？结合订单数和退款分析。']],
  [['季度汇总','按月汇总2024年第一季度的实付、退款和净销售额。'],
   ['订单分析','统计2024年上半年每月订单数，哪个月订单最多？'],
   ['月份对比','对比2024年1月和6月的订单数、实付、退款和净销售额。']]
];
const analysisExamples = [
  [['月度趋势','最近三个完整月走势如何'], ['连续下钻','上月各品类净销售额排行'], ['变化拆解','对比最近两个完整月，净销售额为什么下降？哪些品类影响最大？']],
  [['用户复购','2025年期间复购率'], ['地区分析','各地区购买人数和客单价'], ['退款分析','哪个品类退款金额率最高']],
  [['商品排行','2025年商品销量前5名'], ['品类占比','全年各品类净额占比'], ['区域排行','上月华东品类净销售额排行']]
];
let page = 0;
function samples() {
  const list = $('#samples');
  list.replaceChildren();
  const examples = offline && !current.dual ? analysisExamples[page] : questions[Number(current.dual)*2 + page];
  examples.forEach(([label,q],i) => {
    const b = el(list,'button');
    for (const name of [['sales','order','trend'][i],'arrow']) {
      const icon = $('#send svg').cloneNode(true);
      icon.firstElementChild.setAttribute('href','#'+name);
      b.append(icon);
    }
    el(b,'strong',label);
    el(b,'span',q);
    b.onclick = () => send(q);
  });
}
function suggestions(chat) {
  const box = $('#follow'), last = chat.turns.at(-1);
  box.replaceChildren();
  box.hidden = !last || busy || !!chat.stale || !!chat.reset;
  if (box.hidden) return;
  const analysis = last.data?.steps || last.data?.tools?.some(t=>t.step);
  const prompts = last.data?.error ? [last.q] :
    analysis && last.data.reason==='SUCCESS' ? ['只看下降最多的品类，列出影响最大的三款商品','换成实付金额'] :
    offline && last.data?.visualization?.dimension==='品类' ? ['第一名里面哪些商品贡献最大，列前三','只看华东'] :
    offline && last.data?.visualization?.dimension==='商品' ? ['换成实付金额','和前一个月比呢',
      /华东|华南|华北/.test(last.data.reply) ? '取消地区限制' : '只看华东'] :
    offline ? analysisExamples[0].map(item => item[1]) :
    /2025年3月净销售额/.test(last.q) ? ['那4月呢？','改成退款金额','2025年4月比3月净销售额下降了百分之多少？'] :
    ['2025年3月净销售额是多少，单位分？','按月统计2024年上半年的订单数。'];
  for (const q of prompts.filter(q => q !== last.q || last.data?.error)) {
    const b = el(box,'button',last.data?.error ? '重试上一题' : q);
    b.onclick = () => send(q);
  }
}
$('#more').onclick = () => { page = (page+1) % (offline ? analysisExamples.length : 2); samples(); };
$('#new').onclick = () => fresh();
$('#dual').onclick = () => { if (!current.dual) fresh(true); check(); };
$('#local').onclick = () => { if (current.dual) fresh(false); };
fresh();
historyUI.init();
