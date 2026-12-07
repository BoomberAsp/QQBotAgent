(() => {
  'use strict';

  const group = document.getElementById('profile-review-group');
  const state = document.getElementById('profile-review-state');
  const list = document.getElementById('profile-review-list');
  const status = document.getElementById('profile-review-status');
  const states = {pending: '待审核', approved: '已通过', rejected: '已退回', withdrawn: '已撤回', revoked: '已下架'};
  const requested = new URLSearchParams(location.search).get('group') || '';
  let loadNumber = 0;

  async function request(url, body) {
    const response = await fetch(url, body ? {
      method: 'POST', headers: {'X-Admin-Write': '1', 'Content-Type': 'application/json'}, body: JSON.stringify(body),
    } : undefined);
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '操作未完成。');
    return data;
  }

  function action(label, kind, url) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn';
    button.textContent = label;
    button.onclick = async () => {
      let reason = '';
      if (kind === 'approve') {
        if (!confirm('确认通过这张图的立绘审核？')) return;
      } else {
        const value = prompt(`填写${label}理由（提交者可见）`);
        if (value === null) return;
        reason = value.trim();
        if (!reason || reason.length > 240) { status.textContent = '请输入 1 至 240 字的理由。'; return; }
      }
      button.disabled = true;
      try {
        await request(`${url}/review`, {action: kind, reason});
        await load(`已${label}。`);
      } catch (error) {
        status.textContent = error.message;
      } finally { button.disabled = false; }
    };
    return button;
  }

  function render(items) {
    list.replaceChildren();
    for (const record of items) {
      const gid = encodeURIComponent(record.group.gid);
      const url = `/api/groups/${gid}/profile-uploads/${encodeURIComponent(record.id)}`;
      const card = document.createElement('article');
      card.className = 'card';
      const title = document.createElement('h3');
      title.textContent = `${record.name} · ${states[record.state] || record.state}`;
      const detail = document.createElement('p');
      detail.className = 'muted';
      detail.textContent = `${record.group.label} · ${record.submitter || '群成员'} · ${new Date(record.created * 1000).toLocaleString()}`;
      card.append(title, detail);
      if (record.reason) {
        const reason = document.createElement('p');
        reason.textContent = record.reason;
        card.append(reason);
      }
      if (record.state === 'pending' || record.state === 'approved') {
        const image = document.createElement('img');
        image.src = `${url}/preview`;
        image.alt = `${record.name} 送审立绘`;
        image.width = 192;
        image.loading = 'lazy';
        const preview = document.createElement('a');
        preview.href = image.src;
        preview.target = '_blank';
        preview.rel = 'noopener';
        preview.append(image);
        card.append(preview);
        const controls = document.createElement('p');
        if (record.state === 'pending') {
          controls.append(action('通过', 'approve', url), action('退回', 'reject', url));
        } else {
          controls.append(action('下架', 'revoke', url));
        }
        card.append(controls);
      }
      list.append(card);
    }
  }

  async function load(prefix = '', initialGroup = group.value) {
    const counter = ++loadNumber;
    status.textContent = '正在加载…';
    list.replaceChildren();
    try {
      const params = new URLSearchParams({gid: initialGroup, status: state.value});
      const data = await request(`/api/groups/profile-uploads?${params}`);
      if (counter !== loadNumber) return;
      group.replaceChildren(new Option('全部群', ''), ...data.groups.map(item => new Option(item.label, item.gid)));
      group.value = initialGroup;
      render(data.items);
      status.textContent = prefix + (data.items.length ? `显示 ${data.items.length} 条记录。`
        : (state.value === 'pending' ? '当前没有待审核的立绘。' : '当前没有立绘审核记录。'));
    } catch (error) {
      if (counter === loadNumber) status.textContent = error.message;
    }
  }

  group.onchange = state.onchange = document.getElementById('profile-review-refresh').onclick = () => load();
  load('', requested);
})();
