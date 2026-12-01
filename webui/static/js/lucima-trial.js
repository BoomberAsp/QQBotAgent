const endpoint = "/api/lucima-trial/invites";
const feedback = document.querySelector("#trial-feedback");
const key = document.querySelector("#trial-key");
const secret = document.querySelector("#trial-secret");
const list = document.querySelector("#trial-list");

async function call(path, options) {
  const response = await fetch(path, {cache: "no-store", ...options});
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "请求失败");
  return data;
}

function format(value) {
  return value ? new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "short"}).format(value * 1000) : "—";
}

async function refresh() {
  try {
    const {entries} = await call(endpoint);
    list.replaceChildren();
    for (const entry of entries) {
      const row = list.insertRow();
      for (const text of [entry.note || "—", format(entry.created), entry.revoked ? "已撤销" : entry.used ? "已激活" : "未激活", format(entry.used)]) {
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
          key.value = "";
          secret.hidden = true;
          feedback.textContent = "邀请码已删除。";
          await refresh();
        } catch (error) {
          feedback.textContent = error.message;
        }
      });
      actions.append(button);
    }
  } catch (error) {
    feedback.textContent = error.message;
  }
}

document.querySelector("#trial-create").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = event.submitter;
  button.disabled = true;
  secret.hidden = true;
  key.value = "";
  try {
    const data = await call(endpoint, {method: "POST", headers: {"Content-Type": "application/json"},
                                      body: JSON.stringify({note: document.querySelector("#trial-note").value})});
    key.value = data.key;
    secret.hidden = false;
    feedback.textContent = "已生成邀请码。";
    form.reset();
    await refresh();
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    button.disabled = false;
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
void refresh();
