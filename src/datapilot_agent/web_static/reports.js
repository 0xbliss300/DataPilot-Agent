// 闭包绑定本轮的两个标识，切换会话后不能借用当前会话下载旧数据。
function renderReport(parent, data) {
  const box = el(parent, 'section', '', 'report');
  const bar = el(box, 'div', '', 'report-bar');
  const label = el(bar, 'div', '', 'report-heading');
  el(label, 'strong', data.report_title);
  el(label, 'span', data.report_missing || data.report_tables + ' 张表 · 已核验', data.report_missing ? 'partial' : '');
  const toggle = el(bar, 'button', '预览报告');
  toggle.setAttribute('aria-expanded', 'false');
  const format = el(bar, 'select');
  format.setAttribute('aria-label', '导出格式');
  for (const [key, title] of [['xlsx','Excel'], ['markdown','Markdown'], ['csv',data.report_tables > 1 ? 'CSV (ZIP)' : 'CSV']]) {
    el(format, 'option', title).value = key;
  }
  const download = el(bar, 'button', '下载', 'report-save');
  const status = el(box, 'div', '', 'report-status');
  status.setAttribute('role', 'status');
  const preview = el(box, 'article', '', 'report-preview');
  preview.hidden = true;

  async function request(show) {
    const body = {session:data.session, report_id:data.report_id};
    if (!show) body.format = format.value;
    toggle.disabled = download.disabled = format.disabled = true;
    status.textContent = show ? '正在加载报告…' : '正在生成文件…';
    try {
      const res = await fetch('/api/reports/' + (show ? 'preview' : 'export'), {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
      });
      if (!res.ok) throw new Error((await res.json()).error || '操作失败，请重试。');
      if (show) {
        const {markdown} = await res.json();
        preview.replaceChildren();
        appendMarkdown(preview, marked.lexer(markdown, {gfm:true}));
        preview.hidden = false;
        requestAnimationFrame(() => preview.scrollIntoView({block:'nearest'}));
        toggle.textContent = '收起报告';
        toggle.setAttribute('aria-expanded', 'true');
        status.textContent = '';
      } else {
        const name = res.headers.get('Content-Disposition').split("UTF-8''")[1];
        const a = document.createElement('a');
        a.download = decodeURIComponent(name);
        a.href = URL.createObjectURL(await res.blob());
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 30000);
        status.textContent = '已发起下载 · ' + a.download;
      }
    } catch (error) {
      status.textContent = error.message || '操作失败，请重试。';
    } finally {
      toggle.disabled = download.disabled = format.disabled = false;
    }
  }

  toggle.onclick = () => {
    if (preview.hidden) return request(true);
    preview.hidden = true;
    toggle.textContent = '预览报告';
    toggle.setAttribute('aria-expanded', 'false');
  };
  download.onclick = () => request(false);
}
