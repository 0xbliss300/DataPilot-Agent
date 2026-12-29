// 只读当前回复。图形配置完全在本地生成，所有数据库文本交由 Canvas 或文本节点绘制。
window.resultCharts = (() => {
  const palette = ['#087d70', '#e39739', '#466cca', '#9661aa', '#53a9ba', '#c95565'];
  const negative = '#bc4651';
  const saved = new WeakMap(), cleaners = new Set();
  const kinds = {line:'折线图', bar:'柱状图', horizontal:'条形图', donut:'环形图', kpi:'指标'};
  const shorten = (s, n) => [...s].length > n ? [...s].slice(0,n).join('')+'…' : s;
  function number(raw, type) {
    if (raw == null) return null;
    if (Array.isArray(raw)) {
      const [n,d] = raw;
      if (n == null || !d) return null;
      return type === 'percent' ? n/d*100 : n/d/100;
    }
    return type === 'cents' ? raw/100 : raw;
  }

  function display(line, i, unit) {
    const value = line.text[i];
    const raw = line.raw[i];
    const missing = raw == null || Array.isArray(raw) && (raw[0] == null || !raw[1]);
    return missing || unit === '%' ? value : value+' '+unit;
  }

  function option(v, chart, kind, small) {
    const {labels, series, unit, type, title} = chart;
    const ring = kind === 'donut', horizontal = kind === 'horizontal';
    const zoom = !ring && labels.length > (horizontal ? 8 : small ? 5 : 10);
    const axis = {type:'category', data:labels, inverse:horizontal,
      axisTick:{show:false}, axisLine:{lineStyle:{color:'#cddbd8'}},
      axisLabel:{color:'#496361', fontSize:11, hideOverlap:true,
        formatter:name => shorten(name, small ? 7 : 13)}};
    const value = {type:'value', name:unit, nameGap:12, minInterval:type === 'integer' ? 1 : 0,
      axisLabel:{color:'#637977', fontSize:11}, splitLine:{lineStyle:{color:'#e8eeec',type:'dashed'}}};
    const legend = {type:'scroll', top:0, itemWidth:14, itemHeight:9, textStyle:{color:'#365456'},
      selectedMode:!ring, show:ring || series.length > 1};
    const config = {
      animation:false, color:palette, legend, textStyle:{fontFamily:'Microsoft YaHei, sans-serif'},
      tooltip:{trigger:ring ? 'item' : 'axis', renderMode:'richText', confine:true,
        formatter:params => {
          const items = ring ? [params] : params;
          const i = items[0].dataIndex;
          const lines = [labels[i], v.start+' 至 '+v.end+' · '+v.basis, title+'（'+unit+'）'];
          for (const p of items) {
            const line = series[p.seriesIndex];
            lines.push(line.name+'  '+display(line,i,unit));
            if (ring) lines.push('净额  '+(line.raw[i][0]/100).toFixed(2)+' 元');
          }
          lines.push(v.formula);
          // 富文本的格式标记也不接受字段内容。长名称完整换行。
          return lines.flatMap(s => s.replace(/[{}]/g, c => c==='{'?'｛':'｝')
            .match(small ? /.{1,16}/gu : /.{1,30}/gu) || []).join('\n');
        }}
    };
    if (ring) {
      // 扇区使用整数分，百分比使用服务端同表舍入结果。隐藏扇区会改变分母，禁用图例过滤。
      const line = series[0];
      config.title = {text:'整体净额（元）', subtext:(line.raw[0][1]/100).toFixed(2),
        left:'center',top:'47%', textStyle:{fontSize:12,color:'#617977',fontWeight:400},
        subtextStyle:{fontSize:small ? 15 : 19,color:'#173e3a',fontWeight:700}};
      config.series = [{type:'pie',radius:['47%','68%'],center:['50%','55%'],
        itemStyle:{borderColor:'#fff',borderWidth:2}, percentPrecision:2,
        label:{show:!small,formatter:p => p.name+'  '+line.text[p.dataIndex]},
        data:labels.map((name,i) => ({name,value:line.raw[i][0]}))}];
      return config;
    }
    config.grid = {top:49, bottom:zoom && !horizontal ? 57 : 30, left:12,
      right:horizontal ? 65 : 16, containLabel:true};
    config.xAxis = horizontal ? value : axis;
    config.yAxis = horizontal ? axis : value;
    if (zoom) {
      const extent = horizontal ? {yAxisIndex:0,right:2,width:14,endValue:7} :
        {xAxisIndex:0,bottom:4,height:18,endValue:labels.length-1};
      config.dataZoom = [{type:'slider',startValue:0,showDetail:false,...extent},
        {type:'inside', ...extent,zoomOnMouseWheel:'ctrl',moveOnMouseMove:'shift'}];
    }
    config.series = series.map(line => ({
      name:line.name, type:kind === 'line' ? 'line' : 'bar',
      connectNulls:false, symbol:'circle', symbolSize:7, lineStyle:{width:2.5},
      barMaxWidth:28, itemStyle:{borderRadius:kind==='line'?0:4},
      label:{show:horizontal && series.length===1, position:'right', color:'#204846',
        formatter:p => line.text[p.dataIndex]},
      data:line.raw.map(raw => {
        const n = number(raw,type);
        return n < 0 && kind !== 'line' && series.length===1 ?
          {value:n,itemStyle:{color:negative}} : n;
      })
    }));
    return config;
  }

  function mount(grid, v, drill) {
    if (!Array.isArray(v.charts) || !v.charts.length || !window.echarts) return;
    const state = saved.get(v) || {index:0,table:false,styles:{}};
    saved.set(v,state);
    const box = document.createElement('div');
    box.className = 'viz';
    grid.before(box);
    const bar = el(box,'div','','viz-bar');
    const tabs = el(bar,'div','','viz-tabs');
    const graph = el(tabs,'button','图表'), table = el(tabs,'button','表格');
    const expand = el(bar,'button','放大','viz-expand');
    const body = el(box,'div','','viz-body');
    const panel = el(body,'div','','viz-panel');
    const choices = el(panel,'div','','viz-choices');
    const picker = el(panel,'select');
    picker.setAttribute('aria-label','图表类型');
    el(body,'div',v.start ? v.start+' 至 '+v.end+'  ·  按'+v.basis+'统计' : '全部统计期','viz-date');
    const summary = el(body,'div','','viz-summary');
    const plot = el(body,'div','','viz-plot');
    const formula = el(body,'div','','viz-note');
    const dialog = el(box,'dialog','','viz-modal');
    const close = el(dialog,'button','收起','viz-expand');
    let instance, observer;

    function dispose() {
      instance?.dispose();
      instance = null;
    }
    function cleanup() {
      observer?.disconnect();
      dispose();
      if (dialog.open) dialog.close();
      cleaners.delete(cleanup);
    }
    function fallback() {
      cleanup();
      box.remove();
      grid.hidden = false;
    }
    function draw() {
      try {
        dispose();
        plot.replaceChildren();
        grid.hidden = !state.table;
        body.hidden = expand.hidden = state.table;
        graph.setAttribute('aria-pressed',!state.table);
        table.setAttribute('aria-pressed',state.table);
        if (state.table) return;
        const chart = v.charts[state.index];
        const {kind,labels,series,unit,type} = chart;
        [...choices.children].forEach((button,i) => button.setAttribute('aria-pressed',i===state.index));
        const options = {line:['line','bar'],bar:['bar','horizontal'],horizontal:['horizontal','bar'],
          kpi:['kpi'],donut:['donut','bar']}[kind];
        picker.replaceChildren(...options.map(key => new Option(kinds[key],key)));
        picker.hidden = options.length === 1;
        const style = picker.value = state.styles[state.index] || kind;
        formula.textContent = v.formula + (series.some(s => s.raw.some(x => number(x,type)==null)) ?
          ' · 缺失或不可计算的点留空' : '');
        summary.replaceChildren();
        if (v.metric === 'trend' && kind === 'line') {
          const last = labels.length - 1;
          const rates = v.charts.find(c => c.unit === '%');
          for (const line of series) {
            const tile = el(summary,'div');
            el(tile,'span',labels[last]+' · '+line.name);
            el(tile,'b',display(line,last,unit));
            const rate = rates?.series.find(item => item.name===line.name);
            if (rate) el(tile,'span','环比 '+rate.text[last]);
          }
        }
        plot.classList.toggle('viz-kpi',style==='kpi');
        if (style === 'kpi') {
          const line = series[0], raw = line.raw[0];
          el(plot,'span',labels[0]+' · '+line.name);
          el(plot,'strong',display(line,0,unit));
          if (Array.isArray(raw)) el(plot,'span',v.components.map((title,i) => title+' '+raw[i]).join('　/　'));
          return;
        }
        plot.setAttribute('aria-label',chart.title+'，单位'+unit+'，可切换表格查看明细');
        instance = echarts.init(plot);
        instance.setOption(option(v,chart,style,plot.clientWidth<490));
        if (drill) instance.on('click', event => {
          if (event.componentType !== 'series') return;
          const row = series[event.seriesIndex]?.rows[event.dataIndex];
          if (Number.isInteger(row)) drill(row);
        });
      } catch { fallback(); }
    }
    v.charts.forEach((chart,i) => {
      el(choices,'button',chart?.title).onclick = () => { state.index=i; draw(); };
    });
    graph.onclick = () => { state.table=false; draw(); };
    table.onclick = () => { state.table=true; draw(); };
    picker.onchange = () => { state.styles[state.index]=picker.value; draw(); };
    expand.onclick = () => { dialog.append(body); dialog.showModal(); draw(); };
    close.onclick = () => dialog.close();
    dialog.onclose = () => { if (box.isConnected) { box.append(body); draw(); } };
    cleaners.add(cleanup);
    if (window.ResizeObserver) {
      observer = new ResizeObserver(() => {
        if (!instance || !plot.clientWidth) return;
        if ((instance.getWidth()<490) !== (plot.clientWidth<490)) draw();
        else instance.resize();
      });
      observer.observe(plot);
    }
    draw();
  }
  return {mount,clear:() => [...cleaners].forEach(fn => fn())};
})();
