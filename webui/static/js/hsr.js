(function () {
  const byId = id => document.getElementById(id);
  const settingsPath = '/api/hsr/settings';
  const labels = {herta: '大黑塔', nousson: '博识尊'};
  const connectionStates = {
    connected: '已连接', disconnected: '已断开', starting: '连接中', stale: '心跳滞后',
  };
  const headers = {'X-Admin-Write': '1'};
  const permissionInputs = {QQ_OFFICIAL_SUPERUSERS: 'hsr-admins', QQ_OFFICIAL_VIP_USERS: 'hsr-vips'};
  let settings;
  let activeGroup;

  function setPersonas(select, value) {
    select.replaceChildren(...settings.personas.map(persona => new Option(labels[persona] || persona, persona)));
    select.value = value;
  }

  function renderSettings() {
    setPersonas(byId('hsr-persona'), settings.default_persona);
    for (const [key, id] of Object.entries(permissionInputs)) {
      byId(id).value = settings.permissions[key];
    }
    for (const id of ['hsr-persona-form', 'hsr-permission-form']) {
      byId(id).querySelector('button').disabled = false;
    }
  }

  async function refreshStatus() {
    try {
      const status = await api('/api/official/status/hsr');
      byId('hsr-state').textContent = connectionStates[status.state] || (status.appid_env ? '未连接' : '未配置');
      byId('hsr-appid').textContent = status.appid_env || status.appid || '—';
      byId('hsr-messages').textContent = status.messages_total;
    } catch (error) {
      byId('hsr-state').textContent = error.message;
    }
  }

  function attachSave(id, save) {
    const form = byId(id);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = form.querySelector('button:not([type="button"])');
      button.disabled = true;
      try {
        await save();
        toast('已保存星穹铁道 Bot 配置', 'success');
      } catch (error) {
        toast(error.message, 'error');
      } finally {
        button.disabled = false;
      }
    });
  }

  function renderGroup(group) {
    activeGroup = group;
    groupNotices.load(group);
    byId('hsr-memo').value = group.config.memo || '';
    byId('hsr-quiet').value = group.config.quiet || '';
    const persona = settings.personas.includes(group.config.persona) ? group.config.persona : settings.default_persona;
    setPersonas(byId('hsr-group-persona'), persona);
  }

  async function refreshGroups() {
    const groups = await api('/api/hsr/groups');
    const select = byId('hsr-group');
    select.replaceChildren(...groups.map(group => new Option(group.group_id, group.gid)));
    byId('hsr-group-form').hidden = groups.length === 0;
    byId('hsr-groups-state').textContent = groups.length ? '' : '暂无已登记的群';
    if (groups.length) renderGroup(groups[0]);
    select.addEventListener('change', async () => {
      const selected = select.value;
      try {
        const group = await api('/api/hsr/groups/' + encodeURIComponent(selected));
        if (select.value === selected) renderGroup(group);
      } catch (error) {
        toast(error.message, 'error');
      }
    });
  }

  async function refreshSessions() {
    const sessions = await api('/api/hsr/sessions');
    const table = byId('hsr-sessions');
    table.hidden = sessions.length === 0;
    byId('hsr-sessions-state').textContent = sessions.length ? '' : '暂无临时会话';
    for (const session of sessions) {
      const row = table.tBodies[0].insertRow();
      row.insertCell().textContent = session.user_id;
      row.insertCell().textContent = session.messages;
    }
  }

  attachSave('hsr-persona-form', async () => {
    settings = await api(settingsPath, {method: 'PUT', headers: {...headers},
      body: {default_persona: byId('hsr-persona').value}});
  });
  attachSave('hsr-permission-form', async () => {
    const body = Object.fromEntries(Object.entries(permissionInputs).map(([key, id]) => [key, byId(id).value]));
    settings = await api(settingsPath, {method: 'PUT', headers: {...headers}, body});
  });
  attachSave('hsr-group-form', async () => {
    if (!activeGroup || activeGroup.gid !== byId('hsr-group').value) throw new Error('请等待所选群加载');
    const group = activeGroup;
    const body = {memo: byId('hsr-memo').value, quiet: byId('hsr-quiet').value,
                  ...groupNotices.changes(group.config)};
    const persona = byId('hsr-group-persona').value;
    if (persona !== (settings.personas.includes(group.config.persona) ? group.config.persona : settings.default_persona)) {
      Object.assign(body, {persona, history: 'keep'});
    }
    const saved = await api('/api/hsr/groups/' + encodeURIComponent(group.gid), {
      method: 'PUT', headers: {...headers, 'If-Match': String(group.config_revision)}, body,
    });
    if (byId('hsr-group').value === group.gid) renderGroup(saved);
  });

  refreshStatus();
  setInterval(refreshStatus, 5000);
  api(settingsPath).then(data => {
    settings = data;
    renderSettings();
    return refreshGroups();
  }).catch(error => { byId('hsr-groups-state').textContent = error.message; });
  refreshSessions().catch(error => { byId('hsr-sessions-state').textContent = error.message; });
})();
