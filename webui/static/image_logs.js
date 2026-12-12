(() => {
  const $ = id => document.getElementById(id);
  const states = {running: '生成中', ready: '已生成', failed: '生成失败', expired: '已过期'};
  const sources = {qq: 'QQ 群聊', web: '主页编辑器'};
  const kinds = {text: '文生图', quote: '引用原图', upload: '用户上传', collection: '收藏立绘', reference: '参考图'};
  const delivery = {sent: '接口已确认发送', failed: '发送失败或被丢弃', uncertain: '送达未确认', not_sent: '暂无发送记录'};
  const time = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', dateStyle:'short', timeStyle:'medium', hour12:false});
  const form = $('log-filters'), group = $('log-group'), grid = $('log-grid'), list = $('log-items');
  const detail = $('log-detail'), message = $('log-message'), box = $('log-lightbox');
  let selected = '', page = 1, generation = 0;
  let gid = new URLSearchParams(location.search).get('group') || '';

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  function frame(job, asset, title, missing) {
    const figure = node('figure');
    figure.append(node('figcaption', title));
    const empty = node('div', job.expired ? '已过期' : missing, 'log-frame');
    if (!job[asset]) {
      figure.append(empty);
      return figure;
    }
    const button = node('button', null, 'log-frame'), img = node('img');
    img.alt = title + '，点击放大';
    img.onerror = () => {
      empty.textContent = '图片已清理或无法读取';
      button.replaceWith(empty);
    };
    img.src = '/api/image-logs/' + encodeURIComponent(job.id) + '/' + asset;
    button.onclick = () => {
      const full = box.querySelector('img');
      full.src = img.src;
      full.alt = title;
      box.showModal();
    };
    button.append(img);
    figure.append(button);
    return figure;
  }

  function prompt(label, text, primary) {
    if (!text) return;
    const block = node(primary ? 'section' : 'details', null, 'log-prompt');
    if (primary) {
      const head = node('div', null, 'log-split'), copy = node('button', '复制提示词', 'btn btn-sm');
      copy.onclick = async () => {
        try { await navigator.clipboard.writeText(text); copy.textContent = '已复制'; }
        catch { copy.textContent = '请手动选择文本复制'; }
      };
      head.append(node('h3', label), copy);
      block.append(head);
    } else block.append(node('summary', label));
    block.append(node('p', text, 'log-text'));
    detail.append(block);
  }

  function show(job) {
    selected = job.id;
    for (const b of list.children) b.setAttribute('aria-pressed', String(b.dataset.id === selected));
    const head = node('div', null, 'log-split');
    head.append(node('h2', job.name || '未记录昵称'), node('span', states[job.state], 'log-' + job.state));
    const meta = [job.group.label, sources[job.channel] || '历史任务', job.model, job.size?.replace('*', ' × ') || '自动尺寸'];
    if (job.updated >= job.created && job.state !== 'running') meta.push((job.updated-job.created).toFixed(1)+' 秒');
    if (job.http_status) meta.push('HTTP ' + job.http_status);
    detail.replaceChildren(head, node('div', meta.filter(Boolean).join(' · '), 'muted'),
      node('div', time.format(job.created * 1000) + '  ·  ' + job.id, 'mono'));
    const statuses = node('div', null, 'log-status');
    for (const [label,key] of [['QQ 图片','image_delivery'],['QQ 文字通知','reply_delivery']]) {
      const code = job[key];
      let value = delivery[code] || '无回执';
      if (job.channel === 'web' && (!code || code === 'not_sent')) value = '网页查看，无需自动发送';
      if (key === 'image_delivery' && job.state === 'failed') value = '未生成图片';
      statuses.append(node('span', label + ' · ' + value, code === 'failed' ? 'log-failed' : ''));
    }
    detail.append(statuses);
    if (job.failure) detail.append(node('p', '失败原因 · ' + job.failure, 'log-failed'));
    const images = node('div', null, 'log-images');
    images.append(frame(job, 'reference', '参考图 · ' + (kinds[job.kind] || '来源未知'),
      job.kind === 'text' ? '未使用参考图' : '未留存参考图'),
      frame(job, 'result', '生成图', job.state === 'failed' ? '未生成' : job.state === 'running' ? '等待生成' : '未留存生成图'));
    detail.append(images);
    if (job.brief) detail.append(node('p', '用户描述 · ' + job.brief, 'log-text'));
    if (job.prompt) prompt('模型请求提示词', job.prompt, true);
    if (job.expanded && job.expanded !== job.prompt) prompt('预览提示词', job.expanded, !job.prompt);
    prompt('负面提示词', job.negative, false);
    if (!job.prompt && !job.expanded) detail.append(node('p', job.expired ? '提示词已过期' : '未留存提示词', 'muted'));
  }

  async function load(target = 1) {
    const ticket = ++generation;
    const query = new URLSearchParams({group:gid, state:$('log-state').value, q:$('log-search').value.trim(), page:target});
    message.textContent = '正在读取生图记录…';
    try {
      const response = await fetch('/api/image-logs?' + query, {cache:'no-store'});
      const data = await response.json();
      if (ticket !== generation) return;
      if (!response.ok) throw Error(response.status === 401 ? '登录已过期，请重新登录。' :
        typeof data.detail === 'string' ? data.detail : '读取失败，请检查筛选条件。');
      group.replaceChildren(new Option('全部群聊',''));
      for (const g of data.groups) group.add(new Option(g.label+' · '+g.platform+' / '+g.bot, g.gid));
      group.value = gid;
      list.replaceChildren();
      page = data.page;
      if (!data.items.length && page > 1) return load(1);
      grid.hidden = !data.items.length;
      message.textContent = grid.hidden ? '没有符合条件的生图任务。' : '';
      for (const job of data.items) {
        const button = node('button'), header = node('div',null,'log-split');
        button.dataset.id = job.id;
        header.append(node('small', time.format(job.created * 1000)), node('span', states[job.state], 'log-'+job.state));
        button.append(header, node('strong', job.name || '未记录昵称'), node('small', job.group.label+' · '+job.id));
        button.onclick = () => show(job);
        list.append(button);
      }
      $('log-page').textContent = '第 ' + page + ' 页';
      $('log-back').disabled = page === 1;
      $('log-next').disabled = !data.more;
      if (!grid.hidden) show(data.items.find(j => j.id === selected) || data.items[0]);
      else detail.replaceChildren();
    } catch (err) {
      if (ticket === generation) { grid.hidden = true; message.textContent = err.message; }
    }
  }
  form.onsubmit = e => { e.preventDefault(); gid = group.value; load(); };
  group.onchange = () => { gid = group.value; load(); };
  $('log-state').onchange = () => load();
  $('log-refresh').onclick = () => load(page);
  $('log-back').onclick = () => load(page - 1);
  $('log-next').onclick = () => load(page + 1);
  load();
})();
