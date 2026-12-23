const $ = selector => document.querySelector(selector);
const input = $('textarea'), log = $('#log'), scrollArea = $('#scroll');
const chats = [];
let current, busy = false, mainModel = '';
function mode() {
  const dual = current.dual;
  $('#dual').classList.toggle('selected', dual);
  $('#local').classList.toggle('selected', !dual);
  $('#greet').hidden = !dual;
  $('h1').textContent = dual ? '今天想聊什么？' : '今天想查什么数据？';
  $('#welcome p').textContent = dual ? 'MainAgent 负责对话和分析，查询订单或退款时调用本地 SQL 专家。' :
    '演示库覆盖 2023 年 11 月至 2025 年 4 月的订单和退款。';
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
    mode();
    status.classList.toggle('on', data.online);
    status.textContent = data.model + (data.online ? ' · 本地在线' : ' · 未连接');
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
  $('nav').replaceChildren();
  for (const item of chats) {
    const b = el($('nav'), 'button', item.turns[0]?.q || '新对话', item === current ? 'active' : '');
    b.onclick = () => { if (!busy) show(item); };
  }
  $('#welcome').hidden = !!chat.turns.length;
  log.replaceChildren();
  for (const turn of chat.turns) render(turn);
  scrollArea.scrollTop = scrollArea.scrollHeight;
  input.focus();
}

function fresh(dual = current?.dual || false) {
  if (busy) return;
  if (chats[0]?.turns.length === 0) chats.shift();
  chats.unshift({turns: [], session: '', dual});
  show(chats[0]);
}

function timeline(events) {
  const list = el(log, 'div', '', 'steps');
  for (const step of events) {
    const line = el(list, 'div', '', step.name === 'Replanning' ? 'replan' :
      step.name === 'PlannerAgent' ? 'plan' : '');
    el(line, 'b', step.name);
    el(line, 'span', step.detail);
    el(line, 'small', step.seconds + ' s');
  }
}

function render({q, data, events}) {
  el(log, 'div', q, 'user');
  const bot = el(log, 'div', 'DataPilot', 'bot');
  bot.prepend($('.brand svg').cloneNode(true));
  timeline(data?.events || events);
  if (!data) return el(log, 'p', '处理中…');
  if (data.error) return el(log, 'div', data.error, 'warn');
  if (data.tools) {
    for (const [i, tool] of data.tools.entries()) {
      el(log, 'div', '查询 ' + (i+1) + ' · ' + tool.question, 'toolTitle');
      renderTool(tool);
      if (tool.reply && !data.reply.includes(tool.reply)) el(log, 'div', tool.reply, 'reply');
    }
    if (data.main_calls) el(log, 'strong', data.events.some(e => e.name === 'PlannerAgent') ? '计划执行结果' :
      data.events.some(e => e.name === 'compare_months') ? '月度汇总' : 'MainAgent');
  } else renderTool(data);
  if (data.reply) el(log, 'div', data.reply, 'reply');
  el(log, 'div', '主模型 ' + data.main_calls + ' 次　·　SQL 模型 ' + data.calls + ' 次　·　查库 ' + data.executions + ' 次　·　' + data.elapsed + ' 秒', 'meta');
}

function renderTool(data) {
  for (const [index, attempt] of data.attempts.entries()) {
    const card = el(log, 'div', '', 'sql');
    const label = attempt.verification ? (data.source === 'fallback' ? '验证 SQL · 已兜底' : '验证 SQL') : '模型生成 SQL';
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
    if (attempt.error && attempt.error !== data.reply) el(log, 'div', attempt.error, 'warn');
  }
  if (data.table) {
    const {columns, rows} = data.table;
    el(log, 'strong', '查询结果 · ' + rows.length + ' 行');
    const table = el(el(log, 'div', '', 'grid'), 'table');
    const head = el(el(table, 'thead'), 'tr');
    columns.forEach(name => el(head, 'th', name));
    const body = el(table, 'tbody');
    for (const row of rows) {
      const tr = el(body, 'tr');
      row.forEach(value => el(tr, 'td', value ?? 'NULL'));
    }
    if (!rows.length) el(log, 'div', '没有匹配记录');
  }
}

async function send(q) {
  if (busy || !q.trim()) return;
  if (q.trim() === '/reset') return fresh();
  if (current.dual && !mainModel) {
    await check();
    if (!mainModel || busy) return;
  }
  busy = true;
  const turn = {q: q.trim(), events: []};
  current.turns.push(turn);
  show(current);
  input.disabled = true;
  document.querySelectorAll('#send,#new,#mobile,nav button').forEach(b => b.disabled = true);
  try {
    const res = await fetch('/api/chat', {method:'POST', headers:{'Content-Type':'application/json',Accept:'application/x-ndjson'},
      body:JSON.stringify({question:turn.q, session:current.session, dual:current.dual})});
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
          timeline(turn.events);
          log.append(pending);
          scrollArea.scrollTop = scrollArea.scrollHeight;
        } else turn.data = packet.result;
      }
    }
    if (turn.data.session) current.session = turn.data.session;
  } catch {
    turn.data = {error:'网页服务连接失败，请检查本地服务。'};
  } finally {
    busy = false;
    input.disabled = false;
    document.querySelectorAll('#send,#new,#mobile').forEach(b => b.disabled = false);
    show(current);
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
for (const b of document.querySelectorAll('#samples button')) {
  const q = b.textContent;
  const icon = $('#send svg').cloneNode(true);
  icon.firstElementChild.setAttribute('href', '#arrow');
  b.append(icon);
  b.onclick = () => send(q);
}
$('#new').onclick = $('#mobile').onclick = () => fresh();
$('#dual').onclick = () => { if (!current.dual) fresh(true); check(); };
$('#local').onclick = () => { if (current.dual) fresh(false); };
fresh();
