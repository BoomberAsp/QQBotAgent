(() => {
  'use strict';
  const byId = id => document.getElementById('jm-' + id);
  const group = byId('group'), period = byId('period'), status = byId('status');
  const triggers = {timer: '定时', segments: '段数', length: '文本长度'};
  const number = n => n == null ? '—' : n.toLocaleString('zh-CN');
  const percent = (n, total) => total ? (100 * n / total).toFixed(2) + '%' : '—';
  const duration = ms => ms == null ? '—' : ms < 1000 ? ms + ' ms' : (ms / 1000).toFixed(2) + ' s';
  const fmt = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
  });
  const stamp = ts => fmt.format(new Date(ts * 1000));
  const url = new URL(location.href);
  if (Array.from(period.options).some(o => o.value === url.searchParams.get('period'))) {
    period.value = url.searchParams.get('period');
  }

  function element(tag, text, cls) {
    const e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }

  function cards(id, items) {
    byId(id).replaceChildren(...items.map(([title, value, hint, tone]) => {
      const card = element('div', null, 'card stat-card');
      card.append(element('div', title, 'stat-label'), element('div', value, 'stat-value ' + (tone || '')),
                  element('div', hint, 'stat-sub'));
      return card;
    }));
  }

  function table(id, rows) {
    byId(id).replaceChildren(...rows.map(values => {
      const row = element('tr');
      if (id === 'recent' && (values[5] || values[9] !== '完成')) row.className = 'jm-warn';
      row.append(...values.map(value => element('td', value)));
      return row;
    }));
  }

  function pairs(id, items) {
    byId(id).replaceChildren(...items.flatMap(([name, value]) => [element('dt', name), element('dd', value)]));
  }

  function histogram(s) {
    const labels = ['0 分', '(0, 20)', '[20, 40)', '[40, 60)', '[60, 80)', '[80, 100]'];
    const positive = byId('positive').checked;
    const total = positive ? s.positive : s.people;
    byId('base').textContent = '共 ' + number(total) + ' 人';
    byId('bins').replaceChildren(...s.bins.flatMap((n, i) => {
      if (positive && !i) return [];
      const line = element('div', null, 'jm-bin');
      const track = element('div', null, 'jm-track');
      const fill = element('i');
      if (!i) fill.style.background = 'var(--text-dim)';
      fill.style.width = (total ? 100 * n / total : 0) + '%';
      if (n) fill.style.minWidth = '2px';
      track.append(fill);
      line.append(element('span', labels[i]), track, element('span', number(n) + ' · ' + percent(n, total)));
      return [line];
    }));
  }

  function scores(data) {
    const s = data.scores;
    byId('range').textContent = data.start + ' 至 ' + data.end + ' · 包含已退出成员的匿名统计';
    cards('scores', [
      ['已评发言', number(s.samples), number(s.people) + ' 人有评判记录'],
      ['命中率', percent(s.hits, s.samples), number(s.hits) + ' 段命中'],
      ['有分人数', number(s.positive), number(s.people - s.positive) + ' 人零分'],
      ['公开上榜', number(s.listed), number(s.qualified) + ' 人达标 · ' + (s.qualified - s.listed) + ' 人已退出']
    ]);
    byId('positive').onchange = () => histogram(s);
    histogram(s);
    table('summary', [['有分 · 原始', s.positive_raw], ['有分 · 显示', s.positive_display],
                      ['上榜 · 显示', s.listed_display]].map(([name, values]) =>
      [name, ...['min', 'median', 'max'].map(k => number(values?.[k]))]));
    table('days', data.days.map(d => [d.day.slice(5), number(d.people), number(d.samples), number(d.hits),
                                     percent(d.hits, d.samples)]));
    byId('gate').textContent = data.days.length ?
      number(s.people) + ' 人有记录，' + number(s.enough_samples) + ' 人已评满 ' + data.min_samples +
      ' 段，其中 ' + number(s.qualified) + ' 人命中至少 ' + data.min_hits + ' 段。退出成员不公开排名。' :
      '所选周期暂无成绩。';
  }

  function operations(o) {
    byId('empty').hidden = !!o.batches;
    byId('ops').hidden = !o.batches;
    byId('window').textContent = o.batches ? '已记录 ' + stamp(o.first) + ' 至 ' + stamp(o.last) : '暂无批次';
    if (!o.batches) return;
    cards('requests', [
      ['处理批次', number(o.batches), number(o.failed_batches) + ' 批有跳过的发言'],
      ['模型请求', number(o.calls), '含 ' + number(o.retries) + ' 次重试'],
      ['失败请求', number(o.failed_calls), '最终跳过 ' + number(o.skipped) + ' 段',
       o.failed_calls || o.skipped ? 'jm-warn' : 'jm-good'],
      ['请求耗时中位数', duration(o.median_ms), 'P95  ' + duration(o.p95_ms)]
    ]);
    pairs('flow', [
      ['连续发言合并', number(o.merged) + ' 条'], ['重复过滤', number(o.duplicates) + ' 条'],
      ['队列已满丢弃', number(o.dropped) + ' 条'], ['进入批次', number(o.segments) + ' 段'],
      ['初筛成功', number(o.screened) + ' 段'], ['进入复判', number(o.reviews) + ' 段 · ' + percent(o.reviews, o.screened)],
      ['最终计分', number(o.completed) + ' 段'], ['其中命中', number(o.hits) + ' 段']
    ]);
    byId('triggers').textContent = '触发条件  ' + Object.entries(triggers).map(([key, name]) =>
      name + ' ' + number(o.triggers[key] || 0) + ' 批').join(' · ');
    table('usage', [['输入', o.usage.incoming], ['输出', o.usage.outgoing], ['合计', o.usage.total]]
      .map(([label, u]) => [label, number(u.tokens), number(u.reported) + ' / ' + number(o.calls)]));
    pairs('issues', o.issues.length ? o.issues : [['未记录异常', '']]);
    table('recent', o.recent.map(r => [stamp(r.finished), triggers[r.trigger], r.segments, r.reviews,
      r.hits, r.skipped, r.calls, duration(r.wait_ms), duration(r.elapsed_ms),
      r.issues.join('、') || (r.skipped ? '部分未计分' : '完成')]));
  }

  async function get(path) {
    const res = await fetch('/api/groups/' + path, {cache: 'no-store'});
    if (res.status === 401 || res.redirected) throw Error('请重新登录管理面板。');
    if (!res.ok) throw Error(res.status === 404 ? '找不到此群，请重新选择。' : '读取失败，请刷新重试。');
    return res.json();
  }

  let seq = 0;
  async function refresh(reloadGroups = false) {
    const current = ++seq;
    byId('report').hidden = true;
    status.className = 'muted';
    status.textContent = '正在读取…';
    try {
      if (reloadGroups || !group.options.length) {
        const groups = await get('judge-options');
        if (seq !== current) return;
        const selected = group.value || url.searchParams.get('group');
        group.replaceChildren(...groups.map(g => new Option(g.label + (g.enabled ? '' : '（未开启）'), g.gid)));
        group.disabled = !groups.length;
        if (!groups.length) {
          status.textContent = '暂无群聊。';
          return;
        }
        if (selected) group.value = selected;
      }
      if (!group.value) throw Error('原群聊已不可用，请选择要查看的群。');
      url.searchParams.set('group', group.value);
      url.searchParams.set('period', period.value);
      history.replaceState(null, '', url);
      const data = await get(encodeURIComponent(group.value) + '/judge?period=' + encodeURIComponent(period.value));
      if (seq !== current) return;
      scores(data);
      operations(data.operations);
      status.className = data.enabled ? 'jm-good' : 'jm-warn';
      status.textContent = (data.enabled ? '判官已开启' : '判官未运行，仅展示历史') + ' · 更新于 ' + stamp(data.now);
      byId('report').hidden = false;
    } catch (error) {
      if (seq !== current) return;
      status.className = 'jm-warn';
      status.textContent = error.message;
    }
  }

  group.onchange = period.onchange = () => refresh();
  byId('refresh').onclick = () => refresh(true);
  refresh(true);
})();
