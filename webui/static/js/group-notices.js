// Both group forms send only changes against the selected group's revision.
const groupNotices = (() => {
  const byId = id => document.getElementById(id);
  const template = byId('welcome_template');
  const reset = byId('welcome-reset');
  const welcome = byId('welcome_enabled');
  const announcements = byId('announcements_enabled');

  function preview() {
    const text = template.value;
    const count = Array.from(text).length;
    let error = '';
    if (count > 200) error = '欢迎语最多 200 字。';
    else if (text && !text.trim()) error = '请填写欢迎语或清空内容以使用默认文案。';
    else if (/[\x00-\x1f<>]|\[CQ:|[{}]/i.test(text.replaceAll('{人数}', ''))) {
      error = '仅支持单行纯文本和 {人数}，请移除其他占位符或消息标签。';
    }
    template.setCustomValidity(error);
    byId('welcome-count').textContent = count + ' / 200';
    byId('welcome-error').textContent = error;
    byId('welcome-error').hidden = !error;
    byId('welcome-preview').textContent = (text || template.placeholder).replaceAll('{人数}', '2');
    reset.disabled = !text;
  }

  template.addEventListener('input', preview);
  reset.addEventListener('click', () => {
    template.value = '';
    preview();
    template.focus();
  });

  function load(group) {
    announcements.checked = group.config.announcements_enabled ?? true;
    welcome.checked = group.config.welcome_enabled ?? false;
    template.value = group.config.welcome_template ?? '';
    byId('welcome-official').hidden = group.platform !== 'qq_official';
    preview();
  }

  function changes(config) {
    const patch = {};
    if (announcements.checked !== (config.announcements_enabled ?? true)) patch.announcements_enabled = announcements.checked;
    if (welcome.checked !== (config.welcome_enabled ?? false)) patch.welcome_enabled = welcome.checked;
    if (template.value !== (config.welcome_template ?? '')) patch.welcome_template = template.value;
    return patch;
  }

  return {load, changes};
})();
