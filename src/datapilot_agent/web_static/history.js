// 页面只缓存历史索引。选择历史后向服务端读取对应轮次，过期结果不用于继续分析。
const historyUI = (() => {
  let enabled = false, items = [], more = false, sequence = 0, timer;
  const base = '/api/conversations';
  function notice(text) {
    const box = $('#history-alert');
    box.hidden = !text;
    box.textContent = text;
  }
  function drawer(open) {
    $('aside').classList.toggle('opened', open);
    $('#shade').hidden = !open;
    $('#mobile').setAttribute('aria-expanded', String(open));
  }
  async function request(path, method='GET', body) {
    const res = await fetch(base + path, {method, headers: {'Content-Type':'application/json'},
      body:body === undefined ? undefined : JSON.stringify(body)});
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || '历史暂时无法读取');
    return data;
  }
  function draw() {
    if (!enabled) return false;
    const nav = $('nav');
    nav.replaceChildren();
    const today = new Date(), yesterday = new Date();
    yesterday.setDate(today.getDate()-1);
    let group;
    for (const item of items) {
      const day = new Date(item.updated).toDateString();
      const tag = day === today.toDateString() ? '今天' : day === yesterday.toDateString() ? '昨天' : '更早';
      if (tag !== group) el(nav,'small',group=tag);
      const row = el(nav,'div','', 'history-row' + (current.session===item.session?' active':''));
      const title = el(row,'button',item.title,'history-title');
      title.title = item.title + (item.dual?' · 双模型':' · 本地查询');
      title.disabled = busy;
      title.onclick = () => open(item);
      if (item.stale) el(row,'small','只读');
      const menu = el(row,'button','···','history-menu');
      menu.setAttribute('aria-label','管理 '+item.title);
      menu.disabled = busy;
      menu.onclick = () => manage(item);
    }
    if (!items.length) el(nav,'small',$('#history-search').value?'没有匹配的对话':'开始分析后会自动保存');
    if (more) el(nav,'button','加载更多','load-more').onclick = () => refresh(true);
    return true;
  }
  async function refresh(append=false) {
    const id = ++sequence;
    const search = $('#history-search');
    try {
      if (!enabled) $('#history-caption').textContent='正在读取历史…';
      const data = await request('?' + new URLSearchParams({q:search.value,offset:append?items.length:0}));
      if (id!==sequence) return;
      if (!data.enabled) {
        $('#history-caption').textContent='本页对话记录';
        return;
      }
      enabled = true;
      search.hidden = false;
      $('#history-caption').textContent = '本机历史';
      items = append ? items.concat(data.items) : data.items;
      more = data.more;
      draw();
    } catch { if (id===sequence) notice('历史列表加载失败，请检查本地服务后点击状态重试。'); }
  }
  async function open(item) {
    if (busy) return;
    busy = true;
    notice('正在加载对话…');
    drawer(false);
    try {
      const chat = await request('/'+item.session);
      busy = false;
      notice('');
      show(chat);
      if (chat.reset) notice('分析条件已清空，可以开始新的问题。');
    } catch (err) {
      notice(err.message);
      await refresh();
    } finally {busy=false;draw();}
  }
  function manage(item) {
    const dialog = $('#history-dialog');
    const active = item.session===current.session;
    const view = name => {
      for (const key of ['actions','edit','delete']) $('#history-'+key).hidden = key!==name;
    };
    async function change(action) {
      if (busy) return;
      const title = $('#title-input').value.trim();
      if (action==='rename' && !title) return $('#title-input').focus();
      dialog.close();
      drawer(false);
      busy = true;
      try {
        const path = '/'+item.session;
        if (action==='rename') {
          await request(path,'PATCH',{title});
          $('#history-search').value='';
        } else if (action==='reset') {
          await request(path+'/reset','POST',{});
          if (active) {
            current.reset_after = current.turns.length;
            current.reset = true;
            input.value = '';
            $('#follow').hidden=true;
            notice('分析条件已清空，历史消息和报告已保留。');
          }
        } else {
          await request(path,'DELETE');
          if (active) { busy=false; fresh(); }
          notice('对话和关联报告已删除。');
        }
      } catch (err) {notice(err.message);}
      finally {busy=false;await refresh();}
    }
    view('actions');
    $('#history-label').textContent=item.title;
    $('#title-input').value=item.title;
    $('#rename').onclick=()=>{view('edit');$('#title-input').select();};
    $('#save-title').onclick=()=>change('rename');
    $('#reset-topic').hidden=item.stale;
    $('#reset-topic').onclick=()=>change('reset');
    $('#remove-history').onclick=()=>view('delete');
    $('#confirm-delete').onclick=()=>change('delete');
    $('#history-cancel').onclick=()=>dialog.close();
    dialog.showModal();
  }
  function init() {
    $('#history-search').oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>refresh(),180);};
    $('#mobile').onclick=()=>drawer(true);
    $('#shade').onclick=()=>drawer(false);
    $('#status').onclick=()=>{notice('');check();refresh();};
    document.addEventListener('keydown',e=>{if(e.key==='Escape') drawer(false);});
    refresh();
  }
  return {init,draw,refresh,notice,drawer,get enabled(){return enabled;}};
})();
