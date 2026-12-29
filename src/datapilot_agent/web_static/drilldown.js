// 使用已核对行的真实编号。弹窗只编辑条件，点击确认后才发出新请求。
function drilldown(data, index) {
  if (busy || current.stale) return;
  const [id,name] = data.table.rows[index];
  if (!id) return;
  const dialog = $('#drill-dialog'), top = $('#drill-top');
  const {period,region,metric}=data.drill;
  $('#drill-title').textContent = name + ' · 商品排行';
  $('#drill-period').textContent = period+'　按下单日统计 · 品类编号 '+id;
  $('#drill-metric').value = metric;
  $('#drill-region').value = region;
  top.value=5;
  $('#drill-cancel').onclick=()=>dialog.close();
  $('#drill-submit').onclick=()=>{
    if (!top.reportValidity()) return;
    const fields={category_id:Number(id),period,region:$('#drill-region').value,
      metric:$('#drill-metric').value,top:top.valueAsNumber};
    dialog.close();
    send('新问题，'+period+fields.region+name+'商品'+fields.metric+'前'+fields.top+'名',fields);
  };
  dialog.showModal();
}
