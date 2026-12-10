const status = document.querySelector("#status");
const invite = document.querySelector("#invite");
const instructions = document.querySelector("#instructions");
const verification = document.querySelector("#verification");

async function request(path, data) {
  return fetch(path, data === undefined ? {cache: "no-store"} : {
    method: "POST", cache: "no-store", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(data),
  });
}

async function display(response) {
  const data = await response.json();
  if (!response.ok) {
    status.textContent = data.detail;
    invite.hidden = false;
    instructions.hidden = true;
    verification.hidden = true;
    return;
  }
  invite.hidden = true;
  instructions.hidden = data.state !== "qq";
  verification.hidden = data.state !== "waiting";
  if (data.state === "ready") {
    location.replace("/app/");
  } else if (data.state === "waiting") {
    status.textContent = "等待 QQ 核对。";
    document.querySelector("#pin").textContent = "/璐茜玛 体验确认 " + data.pin;
    setTimeout(refresh, 2200);
  } else {
    status.textContent = "请回 QQ 发起网页体验。";
  }
}

async function refresh() {
  try {
    const ticket = location.hash.slice(1);
    const response = ticket ? await request("/app/auth/claim", {ticket}) : await request("/app/auth/status");
    if (response.ok && ticket) history.replaceState(null, "", "/app/");
    await display(response);
  } catch {
    status.textContent = "连接失败，请刷新页面或从 QQ 重新打开链接。";
  }
}

async function start(key) {
  try {
    const response = await request("/app/auth/start", {key});
    if (response.ok && location.hash) await refresh();
    else await display(response);
  } catch {
    status.textContent = "暂时无法连接体验服务，请重试。";
  }
}

invite.addEventListener("submit", event => {
  event.preventDefault();
  const input = document.querySelector("#key");
  if (input.value.trim()) void start(input.value.trim());
  input.value = "";
});
document.querySelector("#recover").addEventListener("click", () => void start(""));
if (location.hash) void refresh();
