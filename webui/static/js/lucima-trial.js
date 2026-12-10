(() => {
  const endpoint = "/api/lucima-trial/invites";
  const feedback = document.querySelector("#trial-feedback");
  const key = document.querySelector("#trial-key");
  const secret = document.querySelector("#trial-secret");
  const list = document.querySelector("#trial-list");
  const form = document.querySelector("#trial-create");
  const generate = form.querySelector('button[type="submit"]');
  let displayed = "";

  async function call(path, options) {
    let response;
    try {
      response = await fetch(path, {cache: "no-store", ...options});
    } catch {
      throw new Error("无法连接管理面板。若列表已出现新的邀请，可删除后重新生成。");
    }
    if (response.status === 401 || response.redirected) {
      throw new Error("管理面板登录已过期，请重新登录后再试。");
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      throw new Error(data?.detail || data?.error || `管理请求未返回有效结果（HTTP ${response.status}）。`);
    }
    return data;
  }

  function format(value) {
    return value ? new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "short"}).format(value * 1000) : "—";
  }

  async function refresh() {
    const {entries} = await call(endpoint);
    if (!Array.isArray(entries)) throw new Error("邀请码列表返回格式无效。");
    list.replaceChildren();
    for (const entry of entries) {
      const row = list.insertRow();
      const status = entry.revoked ? "已撤销" : entry.used ? "已激活" : "未激活";
      for (const text of [entry.note || "—", format(entry.created), status, format(entry.used)]) {
        row.insertCell().textContent = text;
      }
      const actions = row.insertCell();
      if (entry.revoked) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm";
      button.textContent = "删除";
      button.addEventListener("click", async () => {
        if (!window.confirm("删除后会撤销此邀请激活的网页访问。继续删除？")) return;
        try {
          await call(endpoint + "/" + encodeURIComponent(entry.id), {method: "DELETE"});
          if (displayed === entry.id) {
            displayed = "";
            key.value = "";
            secret.hidden = true;
          }
          feedback.textContent = "邀请码已删除。";
          await refresh();
        } catch (error) {
          feedback.textContent = error.message;
        }
      });
      actions.append(button);
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (generate.disabled) return;
    generate.disabled = true;
    try {
      const data = await call(endpoint, {method: "POST", headers: {"Content-Type": "application/json"},
                                        body: JSON.stringify({note: document.querySelector("#trial-note").value})});
      if (!/^[A-Za-z0-9_-]{16}$/.test(data.id || "") || !/^[A-Za-z0-9_-]{32}$/.test(data.key || "")) {
        throw new Error("未收到邀请码明文。若列表已出现新的邀请，可删除后重新生成。");
      }
      displayed = data.id;
      key.value = data.key;
      secret.hidden = false;
      feedback.textContent = "邀请码已生成，请复制保存。";
      form.reset();
      try {
        await refresh();
      } catch {
        feedback.textContent = "邀请码已生成，列表暂未刷新。请先复制上方的邀请码。";
      }
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      generate.disabled = false;
    }
  });

  document.querySelector("#trial-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(key.value);
      feedback.textContent = "邀请码已复制。";
    } catch {
      key.select();
      feedback.textContent = "请复制已选中的邀请码。";
    }
  });
  void refresh().catch(error => {
    feedback.textContent = error.message;
  });
})();
