'use strict';

const $ = id => document.getElementById(id);
const requestId = new URLSearchParams(location.search).get('request');
const reviewLabels = {pending: '待审核', approved: '已通过', rejected: '已退回', withdrawn: '已撤回', revoked: '已下架'};
let model, layout, selectedCell = 0, selectedUpload = null;
let dirty = false, conflict = false, timer, saving;
let pairTimer, checkingPair = false;
let uploading = false;
const maxUploadBytes = 10_000_000;

function feedback(text, error = false) {
  $('status').textContent = text;
  $('status').dataset.error = String(error);
}

async function api(path, {method = 'GET', body, raw} = {}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (raw !== undefined) headers['Content-Type'] = 'application/octet-stream';
  const response = await fetch(`/api/${path}`, {
    method, headers, credentials: 'same-origin',
    body: raw ?? (body === undefined ? undefined : JSON.stringify(body)),
  });
  const data = response.headers.get('Content-Type')?.includes('application/json') ? await response.json() : null;
  if (!response.ok || !data) {
    const hints = {401: '编辑授权已过期，请回原群重新打开。', 413: '单张图片不能超过 10 MB。'};
    const error = Error(data?.error || hints[response.status] || '操作未完成，请重试。');
    error.status = response.status;
    throw error;
  }
  return data;
}

function run(action) {
  return async event => {
    event?.preventDefault();
    try { await action(); }
    catch (error) { feedback(error.message, true); }
  };
}

function button(label, click, pressed) {
  const node = document.createElement('button');
  node.type = 'button';
  node.textContent = label;
  if (pressed !== undefined) node.setAttribute('aria-pressed', String(pressed));
  node.onclick = click;
  return node;
}

function placeBadge(key) {
  const from = layout.badges.indexOf(key);
  if (from >= 0) layout.badges[from] = layout.badges[selectedCell];
  layout.badges[selectedCell] = key;
  update();
}

function renderBadges() {
  const board = $('board');
  board.replaceChildren();
  for (const [index, key] of layout.badges.entries()) {
    const badge = model.badges.find(entry => entry.key === key);
    const cell = button('', () => { selectedCell = index; renderBadges(); board.children[index].focus(); }, selectedCell === index);
    cell.className = 'cell';
    cell.setAttribute('aria-label', `第 ${index + 1} 格 · ${badge?.name || '空'}`);
    if (badge) {
      const icon = document.createElement('img');
      icon.src = `/api/badges/${badge.key}`;
      icon.alt = '';
      cell.append(icon);
      cell.draggable = true;
      cell.ondragstart = event => event.dataTransfer.setData('text/plain', String(index));
    } else {
      const pin = document.createElement('span');
      pin.className = 'empty-pin';
      cell.append(pin);
    }
    cell.ondragover = event => event.preventDefault();
    cell.ondrop = event => {
      event.preventDefault();
      const value = event.dataTransfer.getData('text/plain');
      if (!/^[0-8]$/.test(value)) return;
      const from = Number(value);
      if (!layout.badges[from] || from === index) return;
      [layout.badges[index], layout.badges[from]] = [layout.badges[from], layout.badges[index]];
      selectedCell = index;
      update();
    };
    board.append(cell);
  }
  const picker = $('badge-picker');
  picker.replaceChildren();
  for (const badge of model.badges) {
    const choice = button(badge.name, () => placeBadge(badge.key), layout.badges[selectedCell] === badge.key);
    const icon = document.createElement('img');
    icon.src = `/api/badges/${badge.key}`;
    icon.alt = '';
    choice.prepend(icon);
    picker.append(choice);
  }
  if (!model.badges.length) picker.textContent = '暂无已获得的徽章。';
  $('empty-badge').disabled = !layout.badges[selectedCell];
}

function selectedCard() {
  return model.cards.find(card => card.key === $('card-select').value);
}

function renderSlots() {
  const container = $('slots');
  container.replaceChildren();
  const card = selectedCard();
  if (!card) return;
  for (const slot of card.slots) {
    const active = layout.portrait?.key === card.key && layout.portrait.slot === slot.slot && !layout.portrait.upload;
    const choice = button(slot.slot ? `${slot.slot} · ${slot.name}` : '原画', () => {
      layout.portrait = {key: card.key, slot: slot.slot, fit: '完整', focus: [.5, .5]};
      update();
    }, active);
    choice.disabled = !slot.available;
    container.append(choice);
  }
}

function renderPortrait() {
  const portrait = layout.portrait;
  const image = $('frame-image');
  image.hidden = !portrait;
  $('framing').hidden = !portrait;
  $('empty-portrait').disabled = !portrait;
  if (!portrait) { image.removeAttribute('src'); return; }
  const src = portrait.upload ? `/api/uploads/${portrait.upload}/image`
    : `/api/items/${portrait.key}/image/${portrait.slot}`;
  if (image.getAttribute('src') !== src) image.src = src;
  image.style.objectFit = portrait.fit === '裁切' ? 'cover' : 'contain';
  image.style.objectPosition = portrait.focus.map(value => `${value * 100}%`).join(' ');
  $('fit').value = portrait.fit;
  $('focus').hidden = portrait.fit !== '裁切';
  $('focus-x').value = portrait.focus[0] * 100;
  $('focus-y').value = portrait.focus[1] * 100;
}

function chooseUpload(record) {
  if (!record.item) {
    selectedUpload = null;
    $('use-upload-panel').hidden = true;
    layout.portrait = {upload: record.id, fit: '完整', focus: [.5, .5]};
    update();
    return;
  }
  selectedUpload = record;
  $('card-select').value = record.item;
  renderSlots();
  const slots = selectedCard().slots.filter(slot => slot.slot > 0);
  const select = $('upload-slot');
  select.replaceChildren();
  for (const slot of slots) {
    const option = new Option(`${slot.slot} 号槽 · ${slot.name}`, slot.slot);
    select.append(option);
  }
  select.value = slots.find(slot => !slot.revision)?.slot || slots[0].slot;
  $('use-upload-panel').hidden = false;
  select.focus();
}

function renderUploads() {
  const list = $('upload-list');
  list.replaceChildren();
  if (!model.uploads.length) list.textContent = '暂无上传记录。';
  for (const record of model.uploads) {
    const row = document.createElement('article');
    row.className = 'upload-card';
    if (['pending', 'approved'].includes(record.state)) {
      const image = document.createElement('img');
      image.src = `/api/uploads/${record.id}/image`;
      image.alt = `${record.name} 送审图`;
      image.loading = 'lazy';
      row.append(image);
    }
    const body = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = `${record.name} · ${reviewLabels[record.state] || record.state}`;
    body.append(title);
    if (record.reason) {
      const reason = document.createElement('p');
      reason.className = 'hint';
      reason.textContent = record.reason;
      body.append(reason);
    }
    row.append(body);
    if (record.state === 'pending') row.append(button('撤回', run(async () => {
      await api(`uploads/${record.id}`, {method: 'DELETE'});
      await refreshUploads();
      feedback('已撤回。');
    })));
    if (record.state === 'approved' && (!record.item || model.cards.some(card => card.key === record.item))) {
      row.append(button(record.item ? '选用' : '应用到画框', () => chooseUpload(record)));
    }
    list.append(row);
  }
}

async function refreshUploads() {
  const fresh = await api('editor');
  model.uploads = fresh.uploads;
  model.cards = fresh.cards;
  renderUploadTargets();
  renderSlots();
  renderUploads();
}

function update(renderAll = true) {
  dirty = true;
  if (renderAll) { renderBadges(); renderSlots(); renderPortrait(); }
  if (!conflict) feedback('正在准备保存草稿…');
  clearTimeout(timer);
  timer = setTimeout(run(flush), 600);
}

function flush() {
  clearTimeout(timer);
  if (!saving) saving = (async () => {
    while (dirty) {
      if (conflict) throw Error('布局已变化，可恢复已发布布局后继续编辑。');
      dirty = false;
      try {
        model.draft = await api('draft', {method: 'PUT', body: {
          layout_version: model.layout_version, prior: model.draft?.token || null, layout: structuredClone(layout),
        }});
        feedback('草稿已保存。');
      } catch (error) {
        dirty = true;
        if (error.status === 409) conflict = true;
        throw error;
      }
    }
  })().finally(() => { saving = null; });
  return saving;
}

let generation, genOffer, genQuote, genJob, genTimer, genBusy = false, genLoading;
const reviewedJobs = new Set();
const jobLabels = {running: '生成中', ready: '已完成', failed: '生成失败，配额已返还', expired: '预览已过期'};
const jobTime = new Intl.DateTimeFormat('zh-CN', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'});

function generationFeedback(message, error = false) {
  $('gen-feedback').textContent = message;
  $('gen-feedback').dataset.error = String(error);
}

function renderGeneration() {
  if (!generation) return;
  const {unavailable, coins, price, quota, remaining, jobs} = generation;
  $('gen-balance').textContent = `${coins === null ? '本群群币未开启' : `群币 ${coins}`} · 可用配额 ${quota} 次 · 今日限额剩余 ${remaining} 次`;
  $('gen-input').hidden = Boolean(unavailable);
  $('gen-disabled').hidden = !unavailable;
  $('gen-disabled').textContent = unavailable;
  $('gen-description').disabled = $('gen-reference').disabled = genBusy || Boolean(genOffer);
  $('gen-preview').disabled = genBusy || Boolean(genOffer) || !$('gen-description').value.trim();
  $('gen-quote').hidden = price === null;
  $('gen-quote').disabled = genBusy || Boolean(genQuote);
  $('gen-quote-panel').hidden = !genQuote || price === null;
  $('gen-price').textContent = genQuote ? `花费 ${genQuote.price} 群币兑换 1 次生图配额。` : '';
  $('gen-purchase').disabled = genBusy || Boolean(genQuote && coins < genQuote.price);
  $('gen-close-quote').disabled = genBusy;
  $('gen-offer').hidden = !genOffer;
  $('gen-prompt').textContent = genOffer?.prompt || '';
  $('gen-confirm').disabled = genBusy || !quota || !remaining;
  $('gen-cancel').disabled = genBusy;

  const selected = jobs.find(job => job.id === genJob) || jobs[0];
  genJob = selected?.id;
  $('gen-results').hidden = !selected;
  const select = $('gen-jobs');
  const version = jobs.map(job => `${job.id}.${job.state}`).join(',');
  if (select.dataset.version !== version) {
    select.replaceChildren(...jobs.map(job =>
      new Option(`${jobTime.format(job.created * 1000)} · ${jobLabels[job.state]}`, job.id)));
    select.dataset.version = version;
  }
  select.value = genJob || '';
  const image = $('gen-image');
  const imageUrl = selected?.image ? `/api/generation/jobs/${genJob}/image` : '';
  image.hidden = $('gen-review').hidden = !imageUrl;
  if (imageUrl && image.getAttribute('src') !== imageUrl) image.src = imageUrl;
  if (!imageUrl) image.removeAttribute('src');
  const reviewed = reviewedJobs.has(genJob);
  $('gen-review').disabled = genBusy || reviewed;
  $('gen-review').textContent = reviewed ? '已提交审核' : '提交立绘审核';
}

function refreshGeneration({fresh = false} = {}) {
  if (genLoading) return fresh ? genLoading.catch(() => {}).then(() => refreshGeneration()) : genLoading;
  clearTimeout(genTimer);
  genLoading = (async () => {
    generation = await api('generation');
    renderGeneration();
    if (generation.jobs.some(job => job.state === 'running')) {
      genTimer = setTimeout(() => refreshGeneration().catch(error => generationFeedback(error.message, true)), 2000);
    }
  })().finally(() => { genLoading = null; });
  return genLoading;
}

function generationAction(action) {
  return async () => {
    if (genBusy) return;
    genBusy = true;
    generationFeedback('');
    renderGeneration();
    try { await action(); }
    catch (error) { generationFeedback(error.message, true); }
    finally { genBusy = false; renderGeneration(); }
  };
}

$('gen-description').oninput = renderGeneration;
$('gen-refresh').onclick = generationAction(refreshGeneration);
$('gen-jobs').onchange = event => { genJob = event.target.value; renderGeneration(); };
$('gen-preview').onclick = generationAction(async () => {
  const description = $('gen-description').value.trim();
  const file = $('gen-reference').files[0];
  if (file?.size > maxUploadBytes) throw Error('参考图不能超过 10 MB。');
  generationFeedback('正在扩写提示词…');
  const uploaded = file ? await api('generation/references', {method: 'POST', raw: file}) : null;
  genOffer = await api('generation/preview', {method: 'POST', body: {description, reference: uploaded?.reference}});
  generationFeedback(generation.quota ? '预览已就绪，确认后使用配额。' : '预览已就绪，请先兑换配额。');
});
$('gen-cancel').onclick = generationAction(async () => {
  const {id} = genOffer;
  try {
    await api('generation/preview', {method: 'DELETE', body: {id}});
  } finally {
    genOffer = null;
  }
});
$('gen-confirm').onclick = generationAction(async () => {
  const submitted = await api('generation/jobs', {method: 'POST', body: {id: genOffer.id}});
  genJob = submitted.id;
  genOffer = null;
  $('gen-reference').value = '';
  generationFeedback('已提交生图。可继续编辑主页。');
  await refreshGeneration({fresh: true});
});
$('gen-quote').onclick = generationAction(async () => {
  genQuote = await api('generation/quotes', {method: 'POST'});
  generation.coins = genQuote.coins;
});
$('gen-close-quote').onclick = () => { genQuote = null; renderGeneration(); };
$('gen-purchase').onclick = generationAction(async () => {
  const purchased = await api('generation/purchase', {method: 'POST', body: {id: genQuote.id}});
  genQuote = purchased.quote;
  if (genQuote) {
    generation.coins = genQuote.coins;
    generationFeedback('兑换价格已变更，请确认新报价。');
  } else {
    generation.quota = purchased.quota;
    generationFeedback('已兑换 1 次生图配额。');
  }
  await refreshGeneration({fresh: true});
});
$('gen-review').onclick = generationAction(async () => {
  const selected = genJob;
  await api(`generation/jobs/${selected}/review`, {method: 'POST'});
  reviewedJobs.add(selected);
  generationFeedback('已提交审核。通过后可在「上传审核」应用到画框。');
  await refreshUploads();
});

const statKeys = ['judge', 'exp', 'level', 'wallet', 'draws'];

function showVisibility() {
  for (const key of statKeys) $('show-' + key).checked = model.visibility[key];
}

$('save-visibility').onclick = run(async () => {
  const changes = {};
  for (const key of statKeys) {
    const value = $('show-' + key).checked;
    if (value !== model.visibility[key]) changes[key] = value;
  }
  if (!Object.keys(changes).length) {
    $('visibility-status').textContent = '显示设置没有变化。';
    return;
  }
  const controls = [$('save-visibility'), ...statKeys.map(key => $('show-' + key))];
  controls.forEach(node => { node.disabled = true; });
  $('visibility-status').textContent = '正在保存…';
  try {
    model.visibility = await api('visibility', {method: 'PUT', body: changes});
    showVisibility();
    $('visibility-status').textContent = '显示设置已生效。';
  } catch (error) {
    $('visibility-status').textContent = error.message;
  } finally {
    controls.forEach(node => { node.disabled = false; });
  }
});

async function loadEditor() {
  model = await api('editor');
  showVisibility();
  $('visibility-status').textContent = '';
  dirty = false;
  conflict = !!model.draft && model.draft.layout_version !== model.layout_version;
  layout = structuredClone(model.draft?.layout || model.published);
  selectedUpload = null;
  $('use-upload-panel').hidden = true;
  $('member-name').textContent = model.name || '我的主页';
  $('group-name').textContent = `当前群 · ${model.group}`;
  const select = $('card-select');
  select.replaceChildren(new Option('选择藏品', ''));
  for (const card of model.cards) select.append(new Option(card.name, card.key));
  select.value = layout.portrait?.key || '';
  renderUploadTargets();
  renderBadges(); renderSlots(); renderPortrait(); renderUploads();
  $('workspace').hidden = $('logout').hidden = false;
  $('pairing').hidden = true;
  refreshGeneration().catch(error => generationFeedback(error.message, true));
  feedback(conflict ? '已发布布局发生变更。可恢复已发布布局后继续编辑。' : '', conflict);
}

async function poll() {
  if (checkingPair) return;
  checkingPair = true;
  try {
    const data = await api('session');
    if (data.state === 'ready') {
      clearInterval(pairTimer);
      sessionStorage.removeItem('profile-pair-command');
      await loadEditor();
    } else if (data.state === 'new') {
      clearInterval(pairTimer);
      sessionStorage.removeItem('profile-pair-command');
      feedback('授权码已过期，请从 QQ 群重新打开链接。', true);
    }
  } finally { checkingPair = false; }
}

function showCode(command) {
  $('pair-command').value = command;
  $('pair-code').hidden = false;
  $('begin-pair').hidden = true;
  feedback('等待在原群确认授权。');
  clearInterval(pairTimer);
  pairTimer = setInterval(run(poll), 1800);
}

$('begin-pair').onclick = run(async () => {
  const data = await api('pair', {method: 'POST', body: {request: requestId}});
  const command = `/主页授权 ${data.code}`;
  sessionStorage.setItem('profile-pair-command', command);
  history.replaceState(null, '', '/');
  showCode(command);
});
$('copy-code').onclick = run(async () => {
  const field = $('pair-command');
  field.select();
  try { await navigator.clipboard.writeText(field.value); feedback('已复制。回到原群 @ 机器人后粘贴发送。'); }
  catch { feedback('已选中命令，可手动复制后在原群发送。'); }
});
$('logout').onclick = run(async () => {
  clearTimeout(timer);
  await api('logout', {method: 'POST'});
  location.replace('/');
});
$('empty-badge').onclick = () => { layout.badges[selectedCell] = null; update(); };
$('empty-portrait').onclick = () => { layout.portrait = null; update(); };
$('card-select').onchange = () => { selectedUpload = null; $('use-upload-panel').hidden = true; renderSlots(); };
$('fit').onchange = () => { layout.portrait.fit = $('fit').value; update(); };
for (const [index, id] of ['focus-x', 'focus-y'].entries()) {
  $(id).oninput = () => { layout.portrait.focus[index] = Number($(id).value) / 100; renderPortrait(); update(false); };
}
function renderUploadTargets() {
  const select = $('upload-target');
  const previous = select.value;
  const roles = model.cards.filter(card => card.kind === 'character');
  select.replaceChildren(new Option('主页自定义立绘', 'profile'),
    ...roles.map(card => new Option(`角色仓库 · ${card.name}`, card.key)));
  select.value = roles.some(card => card.key === previous) ? previous : 'profile';
}

function updateUploadButton() {
  const file = $('upload-file').files[0];
  $('submit-upload').disabled = uploading || !file || file.size > maxUploadBytes;
  return file;
}

$('upload-file').onchange = () => {
  const file = updateUploadButton();
  $('upload-result').textContent = file?.size > maxUploadBytes
    ? '这张图片超过 10 MB，请选择较小的图片。'
    : (file ? '已选中图片，可以提交审核。' : '选择图片后即可提交。');
};
$('submit-upload').onclick = run(async () => {
  const file = updateUploadButton();
  if (!file || file.size > maxUploadBytes) return;
  uploading = true;
  updateUploadButton();
  $('upload-result').textContent = '正在提交图片…';
  try {
    await api(`uploads/${$('upload-target').value}`, {method: 'POST', raw: file});
    $('upload-file').value = '';
    $('upload-result').textContent = '已提交，等待管理员审核。';
    try {
      await refreshUploads();
    } catch {
      $('upload-result').textContent = '已提交。可点「刷新状态」查看记录。';
    }
    feedback('已提交。可以继续编辑徽章和现有立绘。');
  } catch (error) {
    const message = error.status ? error.message : '上传连接中断，请重新选择图片后再试。';
    $('upload-result').textContent = message;
    throw Error(message);
  } finally {
    uploading = false;
    updateUploadButton();
  }
});
$('refresh-uploads').onclick = run(refreshUploads);
$('use-upload').onclick = run(async () => {
  const card = selectedCard();
  const slot = card?.slots.find(entry => entry.slot === Number($('upload-slot').value));
  if (!slot || !selectedUpload) return;
  if (slot.revision && !confirm(`发布时会替换 ${slot.slot} 号槽的「${slot.name}」。继续吗？`)) return;
  layout.portrait = {key: card.key, slot: slot.slot, upload: selectedUpload.id,
                     replace: slot.revision, fit: '完整', focus: [.5, .5]};
  $('use-upload-panel').hidden = true;
  update();
});
$('discard').onclick = run(async () => {
  if (!confirm('放弃草稿，恢复当前群已发布的主页？')) return;
  clearTimeout(timer);
  if (saving) await saving.catch(() => {});
  const current = await api('editor');
  if (current.draft) await api('draft', {method: 'DELETE', body: {token: current.draft.token}});
  await loadEditor();
  feedback('已载入当前发布的布局。');
});
$('preview').onclick = run(async () => {
  await flush();
  const response = await fetch('/api/preview', {credentials: 'same-origin'});
  if (!response.ok) throw Error((await response.json()).error || '预览暂不可用。');
  const url = URL.createObjectURL(await response.blob());
  const image = $('preview-image');
  if (image.src.startsWith('blob:')) URL.revokeObjectURL(image.src);
  image.src = url;
  $('preview-dialog').showModal();
});
$('publish').onclick = run(async () => {
  $('workspace').inert = true;
  try {
    await flush();
    if (!model.draft) { feedback('当前布局已经发布。'); return; }
    await api('publish', {method: 'POST', body: {token: model.draft.token}});
    $('frame-image').removeAttribute('src');
    await loadEditor();
    feedback('主页已发布。回到群里发送 /主页 即可查看。');
  } finally { $('workspace').inert = false; }
});

run(async () => {
  if (requestId) { $('pairing').hidden = false; return; }
  const data = await api('session');
  if (data.state === 'ready') { await loadEditor(); return; }
  $('pairing').hidden = false;
  const command = sessionStorage.getItem('profile-pair-command');
  if (data.state === 'pending' && command) { showCode(command); return; }
  $('begin-pair').hidden = true;
  feedback('请在 QQ 群里打开自己的主页，点击编辑主页。');
})();
