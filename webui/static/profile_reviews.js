(() => {
  const root = document.getElementById('profile-review');
  const list = document.getElementById('profile-review-list');
  const status = document.getElementById('profile-review-status');
  const states = {pending: '待审核', approved: '已通过', rejected: '已退回', withdrawn: '已撤回', revoked: '已下架'};
  let group, loadNumber = 0;

  async function request(url, body) {
    const response = await fetch(url, body ? {
      method: 'POST', headers: {'X-Admin-Write': '1', 'Content-Type': 'application/json'}, body: JSON.stringify(body),
    } : undefined);
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '操作未完成。');
    return data;
  }

  function action(label, kind, url, gid) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn';
    button.textContent = label;
    button.onclick = async () => {
      if (gid !== group) return;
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
        if (gid === group) await load();
      } catch (error) {
        if (gid === group) status.textContent = error.message;
      } finally { button.disabled = false; }
    };
    return button;
  }

  function render(items, base, gid) {
    list.replaceChildren();
    if (!items.length) list.textContent = '本群暂无立绘上传记录。';
    for (const record of items) {
      const url = `${base}/${encodeURIComponent(record.id)}`;
      const card = document.createElement('article');
      card.className = 'card';
      const title = document.createElement('h4');
      title.textContent = `${record.name} · ${states[record.state] || record.state}`;
      const detail = document.createElement('p');
      detail.className = 'muted';
      detail.textContent = `${record.submitter || '群成员'} · ${new Date(record.created * 1000).toLocaleString()}`;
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
          controls.append(action('通过', 'approve', url, gid), action('退回', 'reject', url, gid));
        } else {
          controls.append(action('下架', 'revoke', url, gid));
        }
        card.append(controls);
      }
      list.append(card);
    }
  }

  async function load() {
    if (!group || !root.open) return;
    const gid = group;
    const currentLoad = ++loadNumber;
    const base = `/api/groups/${encodeURIComponent(gid)}/profile-uploads`;
    status.textContent = '正在加载…';
    try {
      const items = await request(base);
      if (gid !== group || currentLoad !== loadNumber) return;
      render(items, base, gid);
      status.textContent = '';
    } catch (error) {
      if (gid === group && currentLoad === loadNumber) status.textContent = error.message;
    }
  }

  root.addEventListener('toggle', load);
  document.getElementById('profile-review-refresh').onclick = load;
  window.addEventListener('group:selected', event => {
    group = event.detail;
    list.replaceChildren();
    status.textContent = '';
    load();
  });
})();
