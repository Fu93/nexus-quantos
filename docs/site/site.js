/* Scanner and ticket from scripts/export_demo_case.py. The EMA study has its own report. */
(() => {
  'use strict';
  const { curve, decision, paper, bars, run } = window.QUANTOS_CASE;
  const el = id => document.getElementById(id);
  const all = selector => [...document.querySelectorAll(selector)];
  const num = (x, decimals = 2) => x.toLocaleString('en-US', {
    minimumFractionDigits: decimals, maximumFractionDigits: decimals,
  });
  const signed = x => (x > 0 ? '+' : '') + num(x);
  const pct = x => signed(x) + '%';
  const cash = x => 'NT$ ' + num(x);
  const embedded = window.QUANTOS_CASE_FILES;
  const asset = name => embedded?.[name] || name;
  const params = new URLSearchParams(location.search);
  let zh = (params.get('lang') || navigator.language).toLowerCase().startsWith('zh');
  const t = (en, tw) => zh ? tw : en;
  let windowSize = 120;
  let future = false;
  const terminalView = () => matchMedia('(max-width: 555px)').matches ? 'phone' : 'terminal';
  const galleryButtons = all('#views button, #variants button');
  const initialView = params.get('view');
  let view = galleryButtons.some(b => b.dataset.src === initialView) ? initialView : terminalView();

  // Keep shared links in sync without reloading or navigating an offline copy.
  function updateLink(key, value, section) {
    if (embedded || !['http:', 'https:'].includes(location.protocol)) return;
    const url = new URL(location.href);
    url.searchParams.set(key, value);
    if (section) url.hash = section;
    history.replaceState(null, '', url);
  }
  let limit = paper.close;
  let lots = 1;
  let phase = 'ready';
  let selectedDay = null;
  let position = null;
  let visible = [];
  const graph = el('graph');
  const svg = graph.querySelector('svg');

  function text(id, value) { el(id).textContent = value; }
  function pressed(group, value, attr) {
    for (const b of all(`#${group} button`)) b.setAttribute('aria-pressed', b.dataset[attr] === String(value));
  }
  function list(node, data) {
    node.replaceChildren();
    for (const [key, value] of data) {
      const cell = document.createElement('div');
      const k = document.createElement('dt');
      const v = document.createElement('dd');
      k.textContent = key;
      v.textContent = value;
      cell.append(k,v);
      node.append(cell);
    }
  }
  function svgAdd(parent, tag, attrs, label) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (label != null) node.textContent = label;
    parent.append(node);
    return node;
  }
  function line(parent, x1, y1, x2, y2, stroke, width = 1) {
    return svgAdd(parent, 'line', {x1, x2, y1, y2, stroke, 'stroke-width': width});
  }
  function label(parent, x, y, str, align = 'start') {
    svgAdd(parent, 'text', {x, y, 'text-anchor': align}, str);
  }
  function canvas(node) {
    node.replaceChildren();
    const {width, height} = node.getBoundingClientRect();
    node.setAttribute('viewBox', `0 0 ${width} ${height}`);
    return {w:width, h:height};
  }

  function inspect(i, show = true) {
    selectedDay = Math.max(0, Math.min(visible.length - 1, i));
    const {date, equity, strategy, benchmark, holdings, market} = visible[selectedDay];
    const {x, y, bottom, w} = position;
    const px = x(selectedDay);
    const summary = [date, `${t('Strategy','策略')}  ${pct(strategy)}`, `TAIEX  ${pct(benchmark)}`,
      `NAV  ${cash(equity)}`, `${t('Positions','收盤持倉')}  ${holdings} · ${num(100*market/equity)}%`].join('\n');
    graph.setAttribute('aria-valuenow', selectedDay + 1);
    graph.setAttribute('aria-valuetext', summary.replaceAll('\n', ', '));
    const cursor = el('cursor');
    cursor.replaceChildren();
    el('tooltip').hidden = !show;
    if (show) {
      line(cursor, px, 8, px, bottom, '#9caeb5').setAttribute('stroke-dasharray', '3 3');
      text('tooltip', summary);
      const width = el('tooltip').offsetWidth;
      el('tooltip').style.left = Math.min(w-width, Math.max(0, px > w/2 ? px-width-10 : px+10)) + 'px';
    }
    for (const [value, fill] of [[benchmark,'#85cced'], [strategy,'#ffbd54']]) {
      svgAdd(cursor, 'circle', {cx:px, cy:y(value), r:4.2, fill, stroke:'#142127','stroke-width':1.5});
    }
  }

  function plot() {
    const rows = curve.slice(-windowSize);
    let peak = rows[0][1];
    let worst = 0;
    visible = rows.map(([date, equity, index, holdings, balance, market]) => {
      peak = Math.max(peak,equity);
      worst = Math.min(worst, (equity/peak-1)*100);
      return {date, equity, index, holdings, balance, market,
        strategy:(equity/rows[0][1]-1)*100, benchmark:(index/rows[0][2]-1)*100};
    });
    let wealth = 1;
    visible.forEach((row, i) => {
      if (i) {
        const prev = visible[i-1];
        wealth *= 1 + prev.market / prev.equity * (row.index / prev.index - 1);
      }
      row.matched = (wealth - 1) * 100;
    });
    const last = visible.at(-1);
    text('matched', pct(last.matched));
    text('gap', signed(last.strategy - last.matched) + t(' pp', ' 百分點'));
    const n = visible.length;
    const {w,h} = canvas(svg);
    const left = 39, right = w-8, bottom = h-23, top = 13;
    const values = visible.flatMap(d => [d.strategy,d.benchmark]);
    const min = Math.min(...values), max = Math.max(...values);
    const interval = [0.25,.5,1,2,2.5,5,10,20,50,100].find(i => (max-min)/i <= 6.5) || 200;
    const low = Math.floor(min/interval)*interval;
    const high = Math.max(low+interval, Math.ceil(max/interval)*interval);
    const x = i => left + i/(n-1)*(right-left);
    const y = val => top + (high-val)/(high-low)*(bottom-top);
    position = {x,y,bottom,w};
    const flatStart = visible.findLastIndex(d => d.holdings > 0) + 1;
    if (flatStart < n - 1) {
      svgAdd(svg,'rect',{x:x(flatStart),y:top,width:right-x(flatStart),height:bottom-top,fill:'#ffbd54',opacity:.07});
    }
    for (let v=low;v<=high;v+=interval) {
      line(svg,left,y(v),right,y(v),v === 0 ? '#637176' : '#314147');
      label(svg,left-7,y(v)+4,v+'%','end');
    }
    for (const k of w < 420 ? [0,.5,1] : [0,.25,.5,.75,1]) {
      const i = Math.round((n-1)*k);
      label(svg, x(i), h-3, visible[i].date.slice(5), k === 1 ? 'end' : k === 0 ? 'start' : 'middle');
    }
    for (const [key, color] of [['benchmark','#85cced'],['strategy','#ffbd54']]) {
      svgAdd(svg,'polyline',{
        points:visible.map((d,i) => `${x(i)},${y(d[key])}`).join(' '),
        fill:'none',stroke:color,'stroke-width':key === 'strategy'?2.6:1.8,
        'stroke-linejoin':'round','stroke-linecap':'round',
        'stroke-dasharray':key === 'benchmark' ? '6 4' : 'none',
      });
    }
    svgAdd(svg,'g',{id:'cursor'});
    graph.setAttribute('aria-valuemax', n);
    inspect(n-1,false);
    text('ret',pct(last.strategy));
    text('bm',pct(last.benchmark));
    text('dd',pct(worst));
    text('plot-range',`${visible[0].date} — ${last.date}`);
    const flat = flatStart < n-1 ? visible[flatStart].date : null;
    const date = flat?.slice(5);
    const empty = visible.filter(d => d.holdings === 0).length;
    const avg = num(100 * visible.reduce((sum,d) => sum + d.market / d.equity, 0) / n);
    const weights = t(
      `All cash on ${empty} of ${n} closes. Average invested weight was ${avg}%.`,
      `${n} 個共同收盤日中有 ${empty} 天空倉，平均持股比重為 ${avg}%。`);
    const shade = flat ? t(` Shading shows the cash-only stretch from ${date}.`, `陰影為 ${date} 起的連續空倉期。`) : '';
    text('plot-note', weights + shade + t(' Both returns start at the first shared close.', '兩條報酬率以首日收盤為起點。'));
    pressed('window',windowSize,'n');
  }
  for (const b of all('#window button')) b.onclick = () => { windowSize = Number(b.dataset.n); plot(); };
  graph.onpointermove = graph.onpointerdown = e => {
    const offset = e.clientX - graph.getBoundingClientRect().left;
    inspect(Math.round((offset-position.x(0))/(position.x(1)-position.x(0))));
  };
  graph.onpointerleave = graph.onblur = () => inspect(visible.length-1, false);
  graph.onkeydown = e => {
    const indices = {ArrowRight:selectedDay+1, ArrowLeft:selectedDay-1, ArrowUp:selectedDay+1,
      ArrowDown:selectedDay-1,Home:0,End:visible.length-1};
    if (Object.hasOwn(indices,e.key)) { e.preventDefault(); inspect(indices[e.key]); }
    if (e.key === 'Escape') inspect(visible.length-1,false);
  };
  el('download').onclick = () => {
    const csv = ['date,total_equity_twd,cash_twd,market_value_twd,open_positions,taiex_close,strategy_pct,taiex_pct,matched_taiex_pct',
      ...visible.map(d => [d.date,d.equity,d.balance,d.market,d.holdings,d.index,
        d.strategy.toFixed(8),d.benchmark.toFixed(8),d.matched.toFixed(8)].join(',')),
    ].join('\r\n')+'\r\n';
    const url = URL.createObjectURL(new Blob([csv], {type:'text/csv;charset=utf-8'}));
    const a = document.createElement('a');
    a.href = url;
    a.download = `quantos-${visible.length}-closes.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url),1000);
  };

  function candles() {
    const rows = bars.filter(b => future || b[0] <= decision.signal_date);
    const last = rows.at(-1);
    const chart = el('bars');
    const {w,h} = canvas(chart);
    const left = 33, right = w - 4, top = 14, bottom = .7*h;
    const min = Math.floor(Math.min(...rows.map(b => b[3]))/5)*5;
    const max = Math.ceil(Math.max(...rows.map(b => b[2]))/5)*5;
    const vmax = Math.max(...rows.map(b => b[5]));
    const space = (right-left)/rows.length;
    const x = i => left + (i+.5)*space;
    const y = value => top+(max-value)/(max-min)*(bottom-top);
    const step = Math.max(5,Math.ceil((max-min)/25)*5);
    for (let p=min;p<=max;p+=step) {
      label(chart,left-7,y(p)+4,p,'end');
      line(chart,left,y(p),right,y(p),'#e3e6e2');
    }
    const cap = rows.findIndex(b => b[0] === decision.signal_date);
    svgAdd(chart,'rect',{x:x(cap)-space/2, y:top, width:space,height:h-top-23,fill:'#ffe6ad'});
    rows.forEach(([date,open,hi,lo,close,vol],i) => {
      const color = close>open?'#bb4d37':close<open?'#177866':'#646e75';
      const g = svgAdd(chart,'g',{});
      svgAdd(g,'title',{},`${date}  O ${open}  H ${hi}  L ${lo}  C ${close}  Vol ${vol}`);
      line(g,x(i),y(hi),x(i),y(lo),color,1.25);
      line(g,x(i),y(open),x(i),y(close)+(open===close?1.7:0),color,space*.62);
      line(g,x(i),h-23-vol/vmax*h*.16,x(i),h-23,color,space*.62).setAttribute('opacity',.5);
    });
    label(chart,left,h-4,rows[0][0].slice(5));
    label(chart,right,h-4,last[0].slice(5),'end');
    text('last-price',cash(last[4]));
    text('last-date',last[0]);
    const n = bars.length - 1 - cap;
    text('quote-note',future
      ? t(`${n} sessions later, the close was ${pct((last[4]/decision.close-1)*100)} from the signal. The strategy held no position.`,
          `${n} 個交易日後，收盤價相對訊號日變動 ${pct((last[4]/decision.close-1)*100)}。策略沒有持有這筆部位。`)
      : t(`Amber marks the signal day. Later sessions are hidden. Red candles close higher than they open, green lower.`,
          '金色底標出訊號日，後續行情暫時隱藏。收盤高於開盤為紅 K，低於開盤為綠 K。'));
    pressed('period',+future,'future');
    el('chart-link').href = asset(zh ? '2603.zh.html' : '2603.en.html');
  }
  for (const b of all('#period button')) b.onclick = () => { future = b.dataset.future === '1'; candles(); };

  function orderPanel() {
    const row = paper.orders.find(o => o.lots === lots && o.limit === limit);
    const receipt = el('receipt');
    const submit = el('submit');
    receipt.dataset.state = phase;
    pressed('limits',limit,'value');
    pressed('lots',lots,'value');
    const bought = phase === 'bought';
    for (const b of all('.options button')) b.disabled = bought;
    submit.textContent = bought
      ? t(`Replay sale at ${paper.close}`,`以 ${paper.close} 元模擬賣出`)
      : phase === 'sold' ? t('Try another order','再試一筆') : t('Replay limit buy','模擬限價買進');
    const title = document.createElement('strong');
    const sub = document.createElement('p');
    const summary = document.createElement('dl');
    let fields = [];
    if (phase === 'ready') {
      title.textContent = t(`Buy ${num(lots*1000,0)} shares at up to ${cash(limit)}`,`限價 ${cash(limit)} 買進 ${num(lots*1000,0)} 股`);
      sub.textContent = t(`Starting cash  ${cash(paper.cash)}`,`期初現金　${cash(paper.cash)}`);
    } else if (phase === 'rejected') {
      const outside = row.reason === 'PRICE_BAND';
      title.textContent = outside ? t('Rejected · Outside daily band','拒單 · 超出當日價格範圍') : t('Unfilled · Below the close','未成交 · 限價低於收盤');
      sub.textContent = outside
        ? t(`The permitted range is ${paper.low}–${paper.high}. Cash is unchanged.`,`限價須在 ${paper.low} 至 ${paper.high} 元內。現金未變動。`)
        : t(`A buyer capped at ${limit} cannot match a ${paper.close} close. No pending orders are carried forward.`,`買進上限為 ${limit} 元，無法以 ${paper.close} 元撮合。此示範不保留掛單。`);
      fields = [[t('Cash','現金'), cash(paper.cash)]];
    } else if (bought) {
      title.textContent = t(`Filled · ${num(row.shares,0)} shares at ${cash(row.price)}`,`成交 · ${num(row.shares,0)} 股，成交價 ${cash(row.price)}`);
      fields = [[t('Commission','手續費'),cash(row.buy_fee)],[t('Cash remaining','剩餘現金'),cash(row.cash_after_buy)]];
    } else {
      title.textContent = t(`Closed · Round trip cost ${cash(paper.cash-row.cash_after_sale)}`,`已平倉 · 來回成本 ${cash(paper.cash-row.cash_after_sale)}`);
      fields = [[t('Buy + sell commissions','雙邊手續費'),cash(row.buy_fee+row.sell_fee)],
        [t('Sell tax','賣出證交稅'),cash(row.tax)],[t('Closing cash','期末現金'),cash(row.cash_after_sale)]];
    }
    list(summary,fields);
    receipt.replaceChildren(title,sub,summary);
  }
  for (const group of ['lots','limits']) {
    const key = group === 'lots' ? 'lots' : 'limit';
    for (const value of new Set(paper.orders.map(r=>r[key]))) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = value;
      button.dataset.value = value;
      button.onclick = () => {
        if (group === 'lots') lots=value;
        else limit=value;
        phase='ready';
        orderPanel();
      };
      el(group).append(button);
    }
  }
  el('submit').onclick = () => {
    if (phase === 'bought') phase='sold';
    else if (phase === 'sold') phase='ready';
    else phase = paper.orders.find(o=>o.lots===lots && o.limit===limit).status === 'FILLED' ? 'bought':'rejected';
    orderPanel();
  };
  el('clear').onclick = () => { phase='ready'; lots=1; limit=paper.close; orderPanel(); };

  function gallery() {
    const captions = {
      terminal:t('Enter 2330 FA to see TSMC’s chart, market flows, financials and portfolio weights. Switch from Soft to Classic for the colors shown here.', '輸入 2330 FA，並排查看台積電走勢、籌碼、財報與投資組合權重。右上角切換到「經典」即可使用圖中配色。'),
      soft:t('Soft keeps the same four panels and reduces color intensity.', '柔和模式保留相同的四個面板，降低圖表配色的飽和度。'),
      market:t('Browse turnover, sector moves and daily prices across the Taiwan market.', '從全台股成交額排名與產業漲跌，切換到個股日線。'),
      phone:t('The mobile terminal shows TSMC’s daily candles and volume.', '手機終端顯示台積電日 K 線與成交量。'),
      center:t('Compare strategy and TAIEX returns alongside daily invested weights, then check exposure limits and recent trades.', '控制中心按日對照策略報酬、大盤與持股比重，並列出曝險上限及近期交易。'),
      studio:t('Both workspaces use the same chart engine. Enter 2603 2K in the terminal or open 2K Chart Studio in Command Center.',
        '在終端輸入 2603 2K，或從控制中心開啟「2K 圖表」。兩個入口共用同一套繪圖引擎。'),
      research:t('Strategy Health tracks rolling win rate, trade Sharpe and daily equity. The 11-period EMA study is a separate experiment.',
        '策略健康度追蹤滾動勝率、交易夏普值及每日淨值。選「查看跨年均線研究」可檢視另一項涵蓋 11 期的研究。'),
      data:t('The December 24 market snapshot separates indexed sessions, broker branch coverage and issuer filings. Check the date and denominator for each market.',
        '12 月 24 日的全市場快照分列日線索引、分點涵蓋率與申報家數。各市場依交易日期與統計母數分開核對。'),
      overview:t('Compare the same closing dates and export the underlying account values.', '用相同的收盤日比較績效，再匯出逐日淨值。'),
      decisions:t('Filter every candidate by its actual outcome and read the risk checks.', '依實際結果篩選每一筆候選，查看當時的風控依據。'),
      ticket:t('The local paper ticket shows fills, rejections, cash and holdings.', '本機模擬委託可查看成交、拒單、現金與持倉。'),
    };
    const localDocs = location.pathname.includes('/docs/site/') || location.pathname.startsWith('/site/');
    const lang = zh ? 'zh' : 'en';
    const workspace = {terminal:'terminal', soft:'terminal-soft', market:'market', center:'command',
      phone:'phone', studio:'studio', research:'research', data:'data'}[view];
    const name = workspace ? `${workspace}-${lang}.png` : `replay_${view}_${lang}.png`;
    const folder = workspace ? 'showcase' : 'assets';
    const screen = el('screen');
    screen.width = view === 'phone' ? 390 : view === 'market' ? 1350 : 1440;
    screen.height = view === 'phone' ? 844 : view === 'market' ? 1030 : view === 'research' ? 1170 : 960;
    screen.src = embedded?.[name] || `${localDocs ? '../' : ''}${folder}/${name}`;
    el('screen').alt = captions[view];
    text('screen-text',captions[view]);
    const variants = all('#variants button');
    const group = variants.find(b => b.dataset.src === view)?.dataset.group || view;
    for (const b of variants) b.hidden = b.dataset.group !== group;
    el('variants').hidden = !variants.some(b => !b.hidden);
    pressed('views',group,'src');
    pressed('variants',view,'src');
    const links = {
      terminal: ['#paper', t('Try a paper order ↑','模擬下單 ↑')],
      center: ['#benchmarks', t('Compare returns ↑','比較報酬 ↑')],
      studio: ['#charts', t('Inspect 2603 in 2K ↓','放大長榮 2K 原圖 ↓')],
      research: ['#study', t('Explore the EMA study ↑','查看跨年均線研究 ↑')],
      data: ['https://github.com/Fu93/nexus-quantos/blob/main/docs/MARKET_WORKSPACE' +
        (zh ? '.zh-TW' : '') + '.md', t('Market data guide ↗','行情工作區指南 ↗')],
    };
    const [href, title] = links[group];
    el('workspace-next').href = href;
    text('workspace-next', title);
  }
  function selectView(next) {
    view = next;
    gallery();
    updateLink('view', view, 'surfaces');
  }
  for (const b of galleryButtons) b.onclick = () => selectView(b.dataset.src);
  el('terminal-link').onclick = () => selectView(terminalView());
  let chartCode = params.get('symbol') === '2603' ? '2603' : '2330';
  function chartStudio() {
    const locale = zh ? 'zh' : 'en';
    const file = chartCode + '.' + locale + '.png';
    const stock = chartCode === '2330' ? t('2330 TSMC', '2330 台積電') : t('2603 Evergreen', '2603 長榮');
    const print = el('chart-print');
    const interactive = zh ? '2330_interactive.html' : '2330.en.html';
    el('tsmc-chart').href = asset(interactive);
    el('chart-open').href = chartCode === '2330' ? asset(interactive) : el('chart-link').href;
    el('chart-save').href = asset(file);
    el('chart-save').download = file;
    text('chart-guide', chartCode === '2603'
      ? t('The Butterfly pattern ends on October 16. The pivot is confirmed five trading days later, on October 27. Open Details in the interactive chart to check the date.',
          '蝴蝶形態的最後一個轉折點在 10 月 16 日，再過五個交易日才於 10 月 27 日確認。打開互動圖的「明細」可核對確認日。')
      : t('Compare the three moving averages. In the interactive chart, select a new AVWAP anchor or switch from daily to weekly candles.',
          '先比較 20、60 與 120 日均線，再開啟互動圖，重設 AVWAP 起算日或切換週線。'));
    text('chart-stock', stock + ' · ' + run.end);
    text('chart-specs', '');
    print.alt = stock + t(' price, volume profile, moving averages and MACD',
      ' 股價、成交量分布、移動平均線及 MACD');
    print.onload = () => {
      print.width = print.naturalWidth;
      print.height = print.naturalHeight;
      text('chart-specs', t('120 daily bars', '120 根日 K') + ' · ' + print.naturalWidth + ' × ' + print.naturalHeight);
    };
    print.src = asset(file);
    pressed('chart-symbols', chartCode, 'code');
  }
  function selectChart(code) {
    chartCode = code;
    chartStudio();
    updateLink('symbol', code, 'charts');
  }
  for (const button of all('#chart-symbols button')) button.onclick = () => selectChart(button.dataset.code);
  el('workspace-next').onclick = () => {
    if (view === 'studio') selectChart('2603');
  };
  const dialog = el('full');
  function enlarge(screen, caption) {
    const image = dialog.querySelector('img');
    image.src = screen.src;
    image.alt = screen.alt;
    dialog.style.width = (screen.naturalWidth || screen.width) + 'px';
    text('full-caption', caption);
    dialog.showModal();
    dialog.querySelector('section').scrollTo(0, 0);
  }
  el('screen-link').onclick = el('zoom').onclick = () =>
    enlarge(el('screen'), all('#views [aria-pressed=true], #variants [aria-pressed=true]')
      .map(button => button.textContent).join(' · '));
  el('chart-size').onclick = el('chart-zoom').onclick = () =>
    enlarge(el('chart-print'), el('chart-symbols').querySelector('[aria-pressed=true]').textContent);
  dialog.querySelector('button').onclick = () => dialog.close();

  function showOmission() {
    const pick = el('omit').selectedOptions[0];
    const { fixed, net, changes, entries, added, removed } = pick.dataset;
    list(el('omit-results'), [
      [t('Subtract only · NT$','只扣該檔損益 · 元'), signed(Number(fixed))],
      [t('Rescan 11 symbols · NT$','其餘 11 檔重跑 · 元'), signed(Number(net))],
    ]);
    text('omit-note',t(
      `Without ${pick.value}, the scanner added ${added} candidates and dropped ${removed} among the other names. It changed the decision reason for ${changes} shared candidates. The rerun opened ${entries} positions.`,
      `排除 ${pick.value} 後，其他標的新增 ${added} 筆、減少 ${removed} 筆候選。共同候選中有 ${changes} 筆的處理理由改變。重跑共開倉 ${entries} 次。`));
  }
  el('omit').onchange = showOmission;
  el('omit-link').onclick = () => {
    el('omit').value = '2330';
    el('universe-audit').open = true;
    showOmission();
  };
  if (location.hash === '#universe-audit') el('universe-audit').open = true;

  // Opt-in, in-memory task timing. Never store answers or send results.
  const tasks = [
    { id: 'gate', target: el('decision'),
      question: ['What was the win-rate threshold for new longs (%)?', '做多的勝率門檻是多少（%）？'],
      correct: answer => answer === 35 },
    { id: 'ticket', target: el('paper'),
      question: ['Buy one lot at a limit of 270, then sell. What was the round trip cost (NT$)?',
        '選限價 270 元買進一張，再賣出。來回成本是多少元？'],
      correct: answer => phase === 'sold' && lots === 1 && limit === 270 &&
        answer === Number((paper.cash - paper.orders.find(o => o.limit === limit && o.lots === lots).cash_after_sale).toFixed(2)) },
    { id: 'exposure', target: el('benchmarks').closest('.hero'),
      question: ['Select 60D. What was the exposure-matched TAIEX return (%)?', '切換到 60D。同曝險加權指數報酬是多少（%）？'],
      correct: answer => windowSize === 60 && answer === Number(visible.at(-1).matched.toFixed(2)) },
  ];
  const form = el('task');
  let trial = null;
  let started;
  function refreshTrial() {
    if (!trial) return;
    const i = trial.results.length;
    if (i < tasks.length) {
      text('question', (i+1) + ' / ' + tasks.length + ' · ' + t(...tasks[i].question));
    } else {
      const count = trial.results.filter(r => r.outcome === 'correct').length;
      text('score', t(count + ' of 3 correct', '答對 ' + count + ' / 3 題'));
    }
  }
  function nextTask() {
    const task = tasks[trial.results.length];
    refreshTrial();
    form.hidden = !task;
    el('finish').hidden = !!task;
    el('start').hidden = !!task;
    if (task) {
      task.target.before(form);
      el('answer').value = '';
      el('question').focus({preventScroll:true});
      form.scrollIntoView({behavior:'instant'});
      started = performance.now();
    } else {
      el('score').focus();
    }
  }
  el('start').onclick = () => {
    trial = {version: 1, run: Array.from(crypto.getRandomValues(new Uint8Array(12)),
      byte => byte.toString(16).padStart(2,'0')).join(''), results: []};
    el('clear').click();
    windowSize = 120;
    plot();
    nextTask();
  };
  function record(skip) {
    const task = tasks[trial.results.length];
    const value = el('answer').value.trim().replaceAll('−','-').replaceAll('，',',');
    if (!skip && !/^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?%?$/.test(value)) {
      el('answer').setCustomValidity(t('Enter a number.', '請填寫數字。'));
      el('answer').reportValidity();
      return;
    }
    const answer = Number(value.replace(/[,%]/g,''));
    const outcome = skip ? 'skipped' : task.correct(answer) ? 'correct' : 'incorrect';
    trial.results.push({id: task.id, outcome, seconds: Math.round((performance.now()-started)/100)/10});
    el('answer').setCustomValidity('');
    nextTask();
  }
  el('answer').oninput = () => el('answer').setCustomValidity('');
  form.onsubmit = event => { event.preventDefault(); record(false); };
  el('skip-task').onclick = () => record(true);
  el('end-task').onclick = () => {
    trial = null;
    form.reset();
    el('answer').setCustomValidity('');
    form.hidden = true;
    el('start').hidden = false;
    el('start').focus();
  };
  el('save-trial').onclick = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(trial)], {type:'application/json'}));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'quantos-trial-' + trial.run + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url),1000);
  };

  function render() {
    refreshTrial();
    document.documentElement.lang = zh ? 'zh-Hant' : 'en';
    document.title = t('Nexus QuantOS · Taiwan equity research and paper trading','Nexus QuantOS · 台股研究與模擬交易');
    for (const node of all('[data-zh]')) {
      node.dataset.en ??= node.textContent;
      node.textContent = t(node.dataset.en,node.dataset.zh);
    }
    for (const node of all('[data-label]')) {
      node.dataset.original ??= node.getAttribute('aria-label');
      node.setAttribute('aria-label',t(node.dataset.original,node.dataset.label));
    }
    text('lang',zh?'EN':'繁中');
    el('lang').lang = zh?'en':'zh-Hant';
    el('portfolio').href = asset('portfolio.html') + (embedded ? '#lang=' : '?lang=') + (zh?'zh':'en');
    el('readme').href = 'https://github.com/Fu93/nexus-quantos/' + (zh?'blob/main/README.zh-TW.md':'#quick-start');
    showOmission();
    text('run-range', `${run.start} — ${run.end}`);
    list(el('counts'),[
      [t('Candidates','候選訊號'),run.candidates],[t('Entries','實際開倉'),run.entries],
      [t('Exit fills','分批平倉'),run.exits],[t('Net P&L · TWD','淨損益 · 新台幣'),signed(run.net)],
    ]);
    const rate = num(decision.win_rate * 100, 0);
    text('replay-lead', t(
      `On ${decision.signal_date}, Evergreen Marine (2603) triggered a buy signal. The last ${decision.sample_size} exits had a ${rate}% win rate. See why the strategy stayed paused.`,
      `${decision.signal_date}，長榮（2603）出現買訊。中期策略前 ${decision.sample_size} 筆平倉的勝率為 ${rate}%。查看策略暫停的原因。`));
    text('signal-text',t(
      `On ${decision.signal_date}, Evergreen (2603) closed at ${cash(decision.close)} and generated a medium-term long signal.`,
      `${decision.signal_date}，長榮（2603）收在 ${cash(decision.close)}，出現中期做多訊號。`));
    text('gate-text',t(
      `The last ${decision.sample_size} medium-term exits had a ${num(decision.win_rate*100,0)}% win rate and a trade Sharpe of ${num(decision.trade_sharpe)}. Win rate met the 35% threshold. Negative Sharpe kept longs paused. First observed pause ${decision.paused_since}. Last exit ${decision.sample_end}. Both tests must pass after new exits. Without new exits, a separate review is required.`,
      `中期策略最近 ${decision.sample_size} 筆出場（含分批出場）的勝率為 ${num(decision.win_rate*100,0)}%，交易夏普值為 ${num(decision.trade_sharpe)}。勝率達到 35% 門檻，交易夏普值仍低於零。本輪暫停始於 ${decision.paused_since}，最後出場日 ${decision.sample_end}。新增出場後兩項都達標才恢復，沒有新樣本時須另行複核。`));
    text('quote-description',t(
      `On ${run.end}, the previous close was ${cash(paper.reference)}. Evergreen closed at ${cash(paper.close)}. The ordinary-stock price band was ${paper.low}–${paper.high}.`,
      `${run.end} 長榮收在 ${cash(paper.close)}。以前收 ${cash(paper.reference)} 計算，一般股票當日價格範圍為 ${paper.low} 至 ${paper.high} 元。`));
    text('dates-note',t(
      `Prices cover ${run.eligible} of ${run.universe} symbols on ${run.end}. The chart compares ${curve.length} shared closes from ${curve[0][0]} to ${curve.at(-1)[0]}. Snapshot dated ${run.as_of}.`,
      `${run.end} 收盤行情涵蓋 ${run.eligible} / ${run.universe} 檔。圖表以 ${curve[0][0]} 至 ${curve.at(-1)[0]} 共 ${curve.length} 個共同收盤日比較策略與加權指數。快照日期為 ${run.as_of}。`));
    text('run-note',t(
      `The full run started with ${cash(run.initial)}. Of ${run.candidates} candidates across ${run.scans} scans, risk checks blocked ${run.risk}, ${run.duplicates} already had positions and ${run.borrow_blocked} short signals lacked dated borrow quantities. The remaining ${run.entries} entries produced ${run.exits} exit fills because positions can close in parts.`,
      `全期本金 ${cash(run.initial)}。${run.scans} 次掃描共產生 ${run.candidates} 筆候選，其中 ${run.risk} 筆受風控限制，${run.duplicates} 筆已持有，另有 ${run.borrow_blocked} 筆缺少當日可借券股數。實際開倉 ${run.entries} 筆，因分批出場而有 ${run.exits} 筆平倉。`));
    const ex = run.execution;
    text('cost-note',t(
      `At fixed sizes, reference P&L was ${cash(ex.reference_gross_twd)}. Capping favorable gaps at the target reduced this by ${cash(ex.foregone_gap_twd)}. Price impact and tick rounding took ${cash(ex.entry_drag_twd + ex.exit_drag_twd)}. Charges of ${cash(run.charges)} left ${cash(run.net)}.`,
      `按原股數計算，參考損益為 ${cash(ex.reference_gross_twd)}。有利跳空只計至停利點，少了 ${cash(ex.foregone_gap_twd)}。進出場的價格衝擊與檔位取整再扣 ${cash(ex.entry_drag_twd + ex.exit_drag_twd)}，扣除費用 ${cash(run.charges)} 後剩下 ${cash(run.net)}。`));
    text('range-note',t(
      `By cost type, the same deductions include ${cash(ex.fixed_slippage_twd)} in base slippage, ${cash(ex.impact_ticks_twd)} in impact and rounding, ${cash(ex.commission_twd)} in fees and ${cash(ex.tax_twd)} in tax. In the CSV, entry_fill and exit_fill are simulated prices within the daily range. Cost adjustments put ${ex.outside_entries} entry and ${ex.outside_exits} exit valuations outside it.`,
      `上述扣款按類別拆分為固定滑價 ${cash(ex.fixed_slippage_twd)}、衝擊與檔位取整 ${cash(ex.impact_ticks_twd)}、手續費 ${cash(ex.commission_twd)}、交易稅 ${cash(ex.tax_twd)}。CSV 的 entry_fill 與 exit_fill 是日內區間內的模擬成交價。計入成本後，${ex.outside_entries} 筆進場、${ex.outside_exits} 筆出場的折算價超出高低價。`));
    plot(); candles(); orderPanel(); gallery(); chartStudio();
    if (window.showResearch) window.showResearch(zh);
    else text('study-summary',t('Study unavailable. See the linked study notes.','驗證資料未載入，請參閱方法與結論。'));
  }
  el('lang').onclick = () => {
    zh = !zh;
    render();
    updateLink('lang',zh?'zh':'en');
  };
  el('copy').onclick = async () => {
    try {
      await navigator.clipboard.writeText(el('commands').textContent);
      text('copy',t('Copied','已複製'));
    } catch {
      const range = document.createRange();
      range.selectNodeContents(el('commands'));
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      text('copy',t('Select Copy','請手動複製'));
    }
    setTimeout(() => text('copy',t('Copy commands','複製命令')),2200);
  };
  render();
  const resize = new ResizeObserver(() => { plot(); candles(); });
  resize.observe(graph);
  resize.observe(el('bars'));
})();
