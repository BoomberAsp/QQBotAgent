/* 模型广场 — 百炼 token plan 全模型 playground */
(function () {
  const $ = id => document.getElementById(id);
  const CHAT_CATS = ['text', 'reasoning', 'vision', 'decision'];
  const CAT_LABELS = { all: '全部', text: '文本', reasoning: '推理', vision: '视觉', decision: '决策', image: '图像', video: '视频', asr: '语音识别', tts: '语音合成' };
  const KIND_LABELS = { 'openai-chat': 'OpenAI 对话', 'dashscope-image': 'DashScope 图像(同步)', 'dashscope-video-async': 'DashScope 视频(异步)', 'dashscope-asr': 'DashScope ASR', 'dashscope-tts': 'DashScope TTS' };
  const SOURCE_LABELS = { builtin: '内置', custom: '自定义', edited: '已修改' };

  let models = [];
  let categories = [], kinds = [];
  let chatCat = 'all';
  let history = [];          // [{role, content, reasoning?, meta?}]
  let current = null;        // streaming assistant turn
  let chatUploads = [];      // [{upload_id, name}]
  let chatUploadBatch = null;
  const imgRef = { id: '', pending: null };
  const vidFrame = { id: '', pending: null };
  let editing = null;        // model id | '__new__' | null
  let chatBusy = false;

  function esc(s) {
    const d = document.createElement('div');
    d.textContent = s == null ? '' : String(s);
    return d.innerHTML;
  }

  function findModel(id) { return models.find(m => m.id === id); }

  // ── key ────────────────────────────────────────────────────────
  async function loadKey() {
    try {
      const d = await api('/api/plaza/key/status');
      const el = $('pz-key-status');
      el.textContent = d.set ? `已设置 ${d.masked}（${d.source}）` : '未设置 key';
      el.className = 'pill ' + (d.set ? 'badge-ok' : 'badge-warn');
    } catch (e) { /* 401 已由 api() 跳转 */ }
  }

  async function saveKey() {
    const key = $('pz-key-input').value.trim();
    if (!key) { toast('请输入 API key', 'error'); return; }
    $('pz-key-save').disabled = true;
    try {
      const d = await api('/api/plaza/key', { method: 'POST', body: { api_key: key } });
      $('pz-key-input').value = '';
      $('pz-key-msg').textContent = (d.probe && d.probe.detail) || '';
      $('pz-key-msg').className = d.ok ? 'muted' : 'warn';
      toast(d.ok ? 'key 校验通过' : 'key 校验未通过', d.ok ? 'success' : 'error');
      await loadKey();
    } catch (e) { toast(e.message, 'error'); }
    finally { $('pz-key-save').disabled = false; }
  }

  async function keyFromConfig() {
    try {
      const d = await api('/api/plaza/key/from-config', { method: 'POST' });
      toast(`已从 ${d.source} 读取`, 'success');
      await loadKey();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function clearKey() {
    try { await api('/api/plaza/key', { method: 'DELETE' }); await loadKey(); }
    catch (e) { toast(e.message, 'error'); }
  }

  // ── 目录加载 / 下拉填充 ────────────────────────────────────────
  function fillSelect(sel, list, labelFn) {
    const prev = sel.value;
    sel.innerHTML = list.length
      ? list.map(m => `<option value="${esc(m.id)}">${esc(labelFn(m))}</option>`).join('')
      : '<option value="">（无可用模型，请到模型管理添加）</option>';
    if (list.some(m => m.id === prev)) sel.value = prev;
  }

  const modelLabel = m => `${m.label || m.id} — ${m.id}`;

  function chatModels() {
    return models.filter(m => m.endpoint_kind === 'openai-chat' &&
      CHAT_CATS.includes(m.category) && (chatCat === 'all' || m.category === chatCat));
  }

  function refillSelects() {
    fillSelect($('pz-chat-model'), chatModels(), modelLabel);
    fillSelect($('pz-img-model'), models.filter(m => m.category === 'image'), modelLabel);
    fillSelect($('pz-vid-model'), models.filter(m => m.category === 'video'), modelLabel);
    fillSelect($('pz-asr-model'), models.filter(m => m.category === 'asr'), modelLabel);
    fillSelect($('pz-tts-model'), models.filter(m => m.category === 'tts'), modelLabel);
    applyChatDefaults();
    applyVideoDefaults();
    fillTtsVoices();
  }

  async function loadModels() {
    const d = await api('/api/plaza/models');
    models = d.models || [];
    categories = d.categories || [];
    kinds = d.endpoint_kinds || [];
    refillSelects();
    renderModelsTable();
  }

  function renderCatChips() {
    $('pz-chat-cats').innerHTML = ['all', ...CHAT_CATS].map(c =>
      `<button class="btn btn-sm${c === chatCat ? ' active' : ''}" data-cat="${c}">${CAT_LABELS[c]}</button>`).join('');
  }

  function applyChatDefaults() {
    const m = findModel($('pz-chat-model').value);
    const def = (m && m.defaults) || {};
    $('pz-chat-maxtok').value = def.max_tokens || (m && m.category === 'decision' ? 64 : 2048);
    $('pz-chat-temp').value = def.temperature != null ? def.temperature : 0.7;
    const vision = !!(m && m.capabilities && m.capabilities.vision);
    $('pz-chat-img').disabled = !vision;
    $('pz-chat-img').title = vision ? '' : '当前模型不支持视觉输入';
    if (!vision) {
      chatUploadBatch = null;
      if (chatUploads.length) { chatUploads = []; renderChatUploads(); }
    }
  }

  function videoImageLabel(modelId) {
    return modelId === 'happyhorse-1.1-r2v' ? '参考图' : '首帧图';
  }

  function applyVideoDefaults() {
    const m = findModel($('pz-vid-model').value);
    const caps = (m && m.capabilities) || {};
    const supports = !!caps.i2v;
    const label = videoImageLabel(m && m.id);
    $('pz-vid-frame').disabled = !supports;
    $('pz-vid-frame').title = supports ? '' : '当前模型不支持' + label;
    $('pz-vid-frame-label').textContent = label + (supports
      ? (caps.i2v_required ? '（必需）' : '（可选 · 图生视频）')
      : '（该模型不支持）');
    if (!supports) {
      vidFrame.id = '';
      vidFrame.pending = null;
      $('pz-vid-frame').value = '';
    }
  }

  // ── 对话 ───────────────────────────────────────────────────────
  function bubble(m) {
    const isUser = m.role === 'user';
    let inner = '';
    if (!isUser && m.reasoning) {
      inner += `<details class="pz-reasoning"><summary>思维链</summary><div>${esc(m.reasoning)}</div></details>`;
    }
    inner += `<div class="pg-text">${esc(m.content)}${m.streaming ? ' ▌' : ''}</div>`;
    const meta = m.meta ? ` <span class="muted" style="font-weight:400">${esc(m.meta)}</span>` : '';
    return `<div class="pg-msg ${isUser ? 'pg-user' : 'pg-bot'}">
      <div class="pg-role">${isUser ? '你' : '模型'}${meta}</div>${inner}</div>`;
  }

  function renderChat() {
    const log = $('pz-chat-log');
    const all = current ? [...history, current] : history;
    if (!all.length) {
      log.innerHTML = '<span class="muted">尚无对话 — 选择模型后输入消息开始测试。</span>';
      return;
    }
    log.innerHTML = all.map(bubble).join('');
    log.scrollTop = log.scrollHeight;
  }

  function renderChatUploads() {
    $('pz-chat-imgs').innerHTML = chatUploads.map((u, i) =>
      `<span class="pill">${esc(u.name)} <a href="#" data-rmimg="${i}" style="color:var(--red)">×</a></span>`).join('');
  }

  // 原始 body 上传（resource_routes 同款约定，不依赖 multipart 解析）
  async function uploadFile(file) {
    const resp = await fetch('/api/plaza/upload?filename=' + encodeURIComponent(file.name),
      { method: 'POST', body: file });
    if (resp.status === 401) { window.location.href = '/login'; throw new Error('未登录'); }
    const d = await resp.json().catch(() => null);
    if (!resp.ok) throw new Error((d && d.error) || `上传失败 (HTTP ${resp.status})`);
    return d;
  }

  async function sendChat() {
    if (chatBusy) return;
    if (chatUploadBatch) { toast('请等待图片上传完成', 'error'); return; }
    const input = $('pz-chat-input');
    const msg = input.value.trim();
    const mid = $('pz-chat-model').value;
    if (!msg) return;
    if (!mid) { toast('请先选择模型', 'error'); return; }
    const messages = [];
    const sys = $('pz-chat-system').value.trim();
    if (sys) messages.push({ role: 'system', content: sys });
    history.forEach(m => messages.push({ role: m.role, content: m.content }));
    messages.push({ role: 'user', content: msg });
    const payload = {
      model_id: mid, messages,
      images: chatUploads.map(u => u.upload_id),
      max_tokens: parseInt($('pz-chat-maxtok').value, 10) || null,
      temperature: parseFloat($('pz-chat-temp').value),
    };
    if (isNaN(payload.temperature)) payload.temperature = null;
    history.push({ role: 'user', content: msg, meta: payload.images.length ? `[图 x${payload.images.length}]` : '' });
    input.value = '';
    chatUploads = []; renderChatUploads();
    current = { role: 'assistant', content: '', reasoning: '', meta: '', streaming: true };
    chatBusy = true;
    $('pz-chat-send').disabled = true;
    $('pz-chat-status').textContent = '生成中…';
    $('pz-chat-status').className = 'muted';
    renderChat();
    try {
      const resp = await fetch('/api/plaza/chat', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (resp.status === 401) { window.location.href = '/login'; return; }
      if (!resp.ok) {
        const d = await resp.json().catch(() => null);
        throw new Error((d && d.error) || `HTTP ${resp.status}`);
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const raw = buf.slice(0, idx); buf = buf.slice(idx + 2);
          for (const line of raw.split('\n')) {
            if (!line.startsWith('data:')) continue;
            let ev;
            try { ev = JSON.parse(line.slice(5).trim()); } catch (e) { continue; }
            handleChatEvent(ev, mid);
          }
        }
      }
    } catch (e) {
      current.content += (current.content ? '\n' : '') + '[出错] ' + e.message;
      $('pz-chat-status').textContent = e.message;
      $('pz-chat-status').className = 'warn';
    } finally {
      if (current) {
        current.streaming = false;
        if (current.content || current.reasoning) history.push(current);
        current = null;
      }
      chatBusy = false;
      $('pz-chat-send').disabled = false;
      renderChat();
    }
  }

  function handleChatEvent(ev, mid) {
    if (!current) return;
    if (ev.type === 'reasoning') { current.reasoning += ev.delta || ''; renderChat(); }
    else if (ev.type === 'content') { current.content += ev.delta || ''; renderChat(); }
    else if (ev.type === 'usage') {
      const u = ev.usage || {};
      current.meta = `${mid} · ${ev.elapsed_sec}s · in ${u.input_tokens || 0} / out ${u.output_tokens || 0} tokens`;
      $('pz-chat-status').textContent = `完成 — 用时 ${ev.elapsed_sec}s`;
    } else if (ev.type === 'error') {
      current.content += (current.content ? '\n' : '') + '[出错] ' + ev.message;
      $('pz-chat-status').textContent = ev.message;
      $('pz-chat-status').className = 'warn';
    } else if (ev.type === 'done') {
      if (!current.meta) current.meta = `${mid} · ${ev.elapsed_sec}s`;
      if ($('pz-chat-status').className !== 'warn') $('pz-chat-status').textContent = `完成 — 用时 ${ev.elapsed_sec}s`;
    }
  }

  // ── 图像 ───────────────────────────────────────────────────────
  async function genImage() {
    const mid = $('pz-img-model').value;
    const prompt = $('pz-img-prompt').value.trim();
    if (!mid || !prompt) { toast('请选择模型并填写 prompt', 'error'); return; }
    if (imgRef.pending) { toast('请等待参考图上传完成', 'error'); return; }
    $('pz-img-go').disabled = true;
    $('pz-img-status').textContent = '生成中…（同步端点，通常 10–60s）';
    $('pz-img-result').innerHTML = '';
    try {
      const d = await api('/api/plaza/image', {
        method: 'POST',
        body: { model_id: mid, prompt, negative_prompt: $('pz-img-neg').value.trim(), size: $('pz-img-size').value.trim(), ref_upload_id: imgRef.id },
      });
      $('pz-img-status').textContent = `完成 — ${d.elapsed_sec}s`;
      $('pz-img-result').innerHTML =
        `<img src="${esc(d.file_url)}" style="max-width:100%;border-radius:8px" alt="生成图像">
         <div class="row" style="margin-top:6px"><a class="btn btn-sm" href="${esc(d.file_url)}?download=1" download>下载</a>
         <span class="muted">产物 1 小时后自动清扫</span></div>`;
    } catch (e) {
      $('pz-img-status').textContent = e.message;
      $('pz-img-status').className = 'warn';
      toast(e.message, 'error');
    } finally { $('pz-img-go').disabled = false; }
  }

  // ── 视频 ───────────────────────────────────────────────────────
  async function pollJob(jid, statusEl, imageLabel) {
    while (true) {
      await new Promise(resolve => setTimeout(resolve, 2000));
      const d = await api('/api/plaza/jobs/' + jid);
      const frame = d.frame_kb ? imageLabel + d.frame_kb + 'KB · ' : '';
      statusEl.textContent = frame + d.message + '（' + d.elapsed + 's）';
      if (d.state === 'done') return d;
      if (d.state === 'error') throw new Error(d.message);
    }
  }

  async function genVideo() {
    const mid = $('pz-vid-model').value;
    const prompt = $('pz-vid-prompt').value.trim();
    if (!mid || !prompt) { toast('请选择模型并填写 prompt', 'error'); return; }
    const m = findModel(mid);
    const imageLabel = videoImageLabel(mid);
    if (vidFrame.pending) { toast('请等待' + imageLabel + '上传完成', 'error'); return; }
    if (m && m.capabilities && m.capabilities.i2v_required && !vidFrame.id) {
      toast('该模型需要' + imageLabel, 'error');
      return;
    }
    if (!confirm('视频按秒计费，是广场里最贵的调用（异步任务约数分钟）。确认生成？')) return;
    $('pz-vid-go').disabled = true;
    $('pz-vid-status').textContent = '提交任务…';
    $('pz-vid-status').className = 'muted';
    $('pz-vid-result').innerHTML = '';
    try {
      const d = await api('/api/plaza/video', {
        method: 'POST',
        body: { model_id: mid, prompt, first_frame_upload_id: vidFrame.id, resolution: $('pz-vid-res').value, duration: parseInt($('pz-vid-dur').value, 10) || 0 },
      });
      $('pz-vid-status').textContent = d.frame_kb
        ? imageLabel + '已附带（' + d.frame_kb + 'KB）· 提交任务…'
        : '纯文生视频 · 提交任务…';
      const job = await pollJob(d.job_id, $('pz-vid-status'), imageLabel);
      $('pz-vid-result').innerHTML =
          `<video controls src="${esc(job.file_url)}" style="max-width:100%;border-radius:8px"></video>
           <div class="row" style="margin-top:6px"><a class="btn btn-sm" href="${esc(job.file_url)}?download=1" download>下载</a>
           <span class="muted">产物 1 小时后自动清扫</span></div>`;
    } catch (e) {
      $('pz-vid-status').textContent = e.message;
      $('pz-vid-status').className = 'warn';
      toast(e.message, 'error');
    } finally { $('pz-vid-go').disabled = false; }
  }

  // ── ASR ────────────────────────────────────────────────────────
  async function runAsr() {
    const mid = $('pz-asr-model').value;
    const f = $('pz-asr-file').files[0];
    if (!mid || !f) { toast('请选择模型和音频文件', 'error'); return; }
    $('pz-asr-go').disabled = true;
    $('pz-asr-status').textContent = '转换并识别中…';
    $('pz-asr-out').textContent = '';
    try {
      const qs = new URLSearchParams({
        model_id: mid, filename: f.name, prompt: $('pz-asr-prompt').value.trim(),
      });
      const resp = await fetch('/api/plaza/asr?' + qs, { method: 'POST', body: f });
      if (resp.status === 401) { window.location.href = '/login'; return; }
      const d = await resp.json().catch(() => null);
      if (!resp.ok) throw new Error((d && d.error) || `HTTP ${resp.status}`);
      $('pz-asr-out').textContent = d.transcript;
      $('pz-asr-status').textContent = `完成 — ${d.elapsed_sec}s`;
    } catch (e) {
      $('pz-asr-status').textContent = e.message;
      $('pz-asr-status').className = 'warn';
      toast(e.message, 'error');
    } finally { $('pz-asr-go').disabled = false; }
  }

  // ── TTS ────────────────────────────────────────────────────────
  function fillTtsVoices(extra) {
    const m = findModel($('pz-tts-model').value);
    const voices = (m && m.voices) || [];
    const sel = $('pz-tts-voice');
    const prev = sel.value;
    let opts = voices.map(v => `<option value="${esc(v)}">${esc(v)}</option>`);
    if (extra && extra.length) {
      opts = opts.concat(extra.map(v => `<option value="${esc(v)}">[配置] ${esc(v)}</option>`));
    }
    sel.innerHTML = opts.length ? opts.join('') : '<option value="">（无预置音色，请输入自定义 ID）</option>';
    if ([...sel.options].some(o => o.value === prev)) sel.value = prev;
  }

  async function ttsVoicesFromConfig() {
    try {
      const d = await api('/api/plaza/voices');
      fillTtsVoices(d.pool || []);
      toast(`已读取 ${ (d.pool || []).length } 个配置音色`, 'success');
    } catch (e) { toast(e.message, 'error'); }
  }

  async function genTts() {
    const mid = $('pz-tts-model').value;
    const text = $('pz-tts-text').value.trim();
    if (!mid || !text) { toast('请选择模型并填写文本', 'error'); return; }
    const voice = $('pz-tts-voice-custom').value.trim() || $('pz-tts-voice').value;
    if (!voice) { toast('请选择或输入音色 ID', 'error'); return; }
    $('pz-tts-go').disabled = true;
    $('pz-tts-status').textContent = '合成中…';
    $('pz-tts-result').innerHTML = '';
    try {
      const d = await api('/api/plaza/tts', {
        method: 'POST',
        body: { model_id: mid, text, voice, format: $('pz-tts-fmt').value, sample_rate: parseInt($('pz-tts-rate').value, 10) || 0 },
      });
      $('pz-tts-status').textContent = `完成 — ${d.elapsed_sec}s`;
      $('pz-tts-result').innerHTML =
        `<audio controls src="${esc(d.file_url)}" style="width:100%"></audio>
         <div class="row" style="margin-top:6px"><a class="btn btn-sm" href="${esc(d.file_url)}?download=1" download>下载</a>
         <span class="muted">产物 1 小时后自动清扫</span></div>`;
    } catch (e) {
      $('pz-tts-status').textContent = e.message;
      $('pz-tts-status').className = 'warn';
      toast(e.message, 'error');
    } finally { $('pz-tts-go').disabled = false; }
  }

  // ── 模型管理 ───────────────────────────────────────────────────
  function renderModelsTable() {
    $('pz-models-body').innerHTML = models.map(m => `<tr>
      <td class="mono">${esc(m.id)}</td>
      <td>${esc(CAT_LABELS[m.category] || m.category)}</td>
      <td>${esc(KIND_LABELS[m.endpoint_kind] || m.endpoint_kind)}</td>
      <td><span class="pill${m.source === 'custom' ? ' badge-ok' : m.source === 'edited' ? ' badge-warn' : ''}">${esc(SOURCE_LABELS[m.source] || m.source)}</span></td>
      <td class="muted" style="max-width:260px;overflow:hidden;text-overflow:ellipsis">${esc(m.notes || '')}</td>
      <td style="white-space:nowrap">
        <button class="btn btn-sm" data-probe="${esc(m.id)}">验证</button>
        <button class="btn btn-sm" data-edit="${esc(m.id)}">编辑</button>
        <button class="btn btn-sm btn-danger" data-del="${esc(m.id)}">删除</button>
      </td></tr>`).join('');
  }

  async function probeModel(id) {
    try {
      const d = await api(`/api/plaza/models/${encodeURIComponent(id)}/probe`, { method: 'POST' });
      const p = d.probe || {};
      toast(`${id}: ${p.detail || p.status}`, d.ok ? 'success' : 'error', 7000);
    } catch (e) { toast(e.message, 'error'); }
  }

  function openEditor(id) {
    editing = id;
    const m = id === '__new__' ? null : findModel(id);
    $('pz-model-editor').style.display = '';
    $('pz-m-title').textContent = m ? `编辑 ${m.id}` : '添加模型';
    $('pz-m-id').value = m ? m.id : '';
    $('pz-m-id').disabled = !!m;
    $('pz-m-category').innerHTML = categories.map(c => `<option value="${c}">${CAT_LABELS[c] || c}</option>`).join('');
    $('pz-m-kind').innerHTML = kinds.map(k => `<option value="${k}">${KIND_LABELS[k] || k}</option>`).join('');
    $('pz-m-category').value = m ? m.category : 'text';
    $('pz-m-kind').value = m ? m.endpoint_kind : 'openai-chat';
    $('pz-m-label').value = m ? (m.label || '') : '';
    $('pz-m-base').value = m ? m.api_base : 'https://dashscope.aliyuncs.com/compatible-mode/v1';
    const caps = (m && m.capabilities) || {};
    ['vision', 'streaming', 'reasoning', 'reference_image', 'i2v', 'i2v_required'].forEach(c => {
      $('pz-m-cap-' + c).checked = !!caps[c];
    });
    const def = (m && m.defaults) || {};
    $('pz-m-maxtok').value = def.max_tokens != null ? def.max_tokens : '';
    $('pz-m-temp').value = def.temperature != null ? def.temperature : '';
    $('pz-m-voices').value = ((m && m.voices) || []).join(',');
    $('pz-m-notes').value = m ? (m.notes || '') : '';
  }

  async function saveEditor() {
    const caps = {};
    ['vision', 'streaming', 'reasoning', 'reference_image', 'i2v', 'i2v_required'].forEach(c => {
      caps[c] = $('pz-m-cap-' + c).checked;
    });
    const defaults = {};
    const mt = parseInt($('pz-m-maxtok').value, 10);
    const tp = parseFloat($('pz-m-temp').value);
    if (!isNaN(mt)) defaults.max_tokens = mt;
    if (!isNaN(tp)) defaults.temperature = tp;
    const entry = {
      id: $('pz-m-id').value.trim(),
      category: $('pz-m-category').value,
      endpoint_kind: $('pz-m-kind').value,
      label: $('pz-m-label').value.trim(),
      api_base: $('pz-m-base').value.trim(),
      capabilities: caps, defaults,
      voices: $('pz-m-voices').value.split(',').map(s => s.trim()).filter(Boolean),
      notes: $('pz-m-notes').value.trim(),
    };
    try {
      if (editing === '__new__') {
        await api('/api/plaza/models', { method: 'POST', body: entry });
      } else {
        await api(`/api/plaza/models/${encodeURIComponent(editing)}`, { method: 'PUT', body: entry });
      }
      $('pz-model-editor').style.display = 'none';
      editing = null;
      toast('已保存', 'success');
      await loadModels();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function deleteModel(id) {
    if (!confirm(`删除模型 ${id}？（内置模型将被隐藏，可随时重新添加同 ID 自定义条目覆盖）`)) return;
    try {
      await api(`/api/plaza/models/${encodeURIComponent(id)}`, { method: 'DELETE' });
      toast('已删除', 'success');
      await loadModels();
    } catch (e) { toast(e.message, 'error'); }
  }

  // ── 事件接线 ───────────────────────────────────────────────────
  $('pz-tabs').addEventListener('click', ev => {
    const btn = ev.target.closest('.tab');
    if (!btn) return;
    document.querySelectorAll('#pz-tabs .tab').forEach(t => t.classList.toggle('active', t === btn));
    document.querySelectorAll('.pz-pane').forEach(p => {
      p.style.display = p.id === 'pane-' + btn.dataset.tab ? '' : 'none';
    });
  });

  $('pz-key-save').addEventListener('click', saveKey);
  $('pz-key-config').addEventListener('click', keyFromConfig);
  $('pz-key-clear').addEventListener('click', clearKey);

  $('pz-chat-cats').addEventListener('click', ev => {
    const btn = ev.target.closest('[data-cat]');
    if (!btn) return;
    chatCat = btn.dataset.cat;
    renderCatChips();
    refillSelects();
  });
  $('pz-chat-model').addEventListener('change', applyChatDefaults);
  $('pz-chat-send').addEventListener('click', sendChat);
  $('pz-chat-input').addEventListener('keydown', ev => {
    if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); sendChat(); }
  });
  $('pz-chat-clear').addEventListener('click', () => {
    history = []; current = null; renderChat();
    $('pz-chat-status').textContent = '';
  });
  $('pz-chat-img').addEventListener('change', async ev => {
    const files = Array.from(ev.target.files);
    ev.target.value = '';
    if (!files.length) return;
    if (chatUploadBatch) { toast('请等待图片上传完成', 'error'); return; }
    chatUploadBatch = files;
    try {
      for (const file of files) {
        if (chatUploads.length >= 4) { toast('每轮最多 4 张图片', 'error'); break; }
        try {
          const uploaded = await uploadFile(file);
          if (chatUploadBatch !== files) return;
          chatUploads.push({ upload_id: uploaded.upload_id, name: file.name });
          renderChatUploads();
        } catch (e) {
          if (chatUploadBatch !== files) return;
          toast(e.message, 'error');
        }
      }
    } finally {
      if (chatUploadBatch === files) chatUploadBatch = null;
    }
  });
  $('pz-chat-imgs').addEventListener('click', ev => {
    const a = ev.target.closest('[data-rmimg]');
    if (!a) return;
    ev.preventDefault();
    chatUploads.splice(parseInt(a.dataset.rmimg, 10), 1);
    renderChatUploads();
  });

  $('pz-img-go').addEventListener('click', genImage);
  function bindImageUpload(input, state, getLabel) {
    input.addEventListener('change', async () => {
      const file = input.files[0];
      state.id = '';
      const pending = file ? uploadFile(file) : null;
      state.pending = pending;
      if (!pending) return;
      try {
        const uploaded = await pending;
        if (state.pending !== pending) return;
        state.id = uploaded.upload_id;
        toast(getLabel() + '已上传', 'success');
      } catch (e) {
        if (state.pending !== pending) return;
        toast(e.message, 'error');
        input.value = '';
      } finally {
        if (state.pending === pending) state.pending = null;
      }
    });
  }

  bindImageUpload($('pz-img-ref'), imgRef, () => '参考图');
  $('pz-vid-model').addEventListener('change', applyVideoDefaults);
  $('pz-vid-go').addEventListener('click', genVideo);
  bindImageUpload($('pz-vid-frame'), vidFrame, () => videoImageLabel($('pz-vid-model').value));

  $('pz-asr-go').addEventListener('click', runAsr);

  $('pz-tts-model').addEventListener('change', () => fillTtsVoices());
  $('pz-tts-voices-cfg').addEventListener('click', ttsVoicesFromConfig);
  $('pz-tts-go').addEventListener('click', genTts);
  $('pz-tts-text').addEventListener('input', ev => {
    const n = ev.target.value.length;
    $('pz-tts-count').textContent = `${n} / 600`;
    $('pz-tts-count').className = n > 600 ? 'warn' : 'muted';
  });

  $('pz-model-add').addEventListener('click', () => openEditor('__new__'));
  $('pz-m-save').addEventListener('click', saveEditor);
  $('pz-m-cancel').addEventListener('click', () => {
    $('pz-model-editor').style.display = 'none'; editing = null;
  });
  $('pz-models-body').addEventListener('click', ev => {
    const btn = ev.target.closest('button');
    if (!btn) return;
    if (btn.dataset.probe) probeModel(btn.dataset.probe);
    else if (btn.dataset.edit) openEditor(btn.dataset.edit);
    else if (btn.dataset.del) deleteModel(btn.dataset.del);
  });

  // ── 初始化 ─────────────────────────────────────────────────────
  renderCatChips();
  renderChat();
  loadKey();
  loadModels().catch(e => toast('目录加载失败: ' + e.message, 'error'));
})();
