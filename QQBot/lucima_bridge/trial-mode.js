/* Browser adapter for the packaged Lucima UI. */
(() => {
  window.LUCIMA_WEB_TRIAL = true;
  const nativeFetch = window.fetch.bind(window);
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  let taskStatus;
  const showTaskStatus = text => {
    if (taskStatus) taskStatus.textContent = text;
  };
  const json = data => new Response(JSON.stringify(data), {headers: {"Content-Type": "application/json"}});
  function download(name, blob) {
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = name;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return json({ok: true, path: name});
  }

  window.fetch = async (input, options) => {
    if (typeof input !== "string" || !input.startsWith("/api/")) return nativeFetch(input, options);
    const path = input.split("?")[0];
    // A browser with an older frontend still needs a finished updater response.
    if (path === "/api/update/check" || path === "/api/update/status") {
      return json({checked: true, checking: false, available: false, forced: false});
    }
    if (options?.method?.toUpperCase() === "POST") {
      const body = typeof options.body === "string" ? JSON.parse(options.body) : {};
      if (path === "/api/equipment-filter/export") {
        return download("装备筛选方案.json", new Blob([JSON.stringify(body, null, 2)], {type: "application/json"}));
      }
      if (path === "/api/encyclopedia/save-image" && typeof body.pngBase64 === "string") {
        const raw = atob(body.pngBase64.replace(/^data:[^,]+,/, ""));
        return download("图鉴.png", new Blob([Uint8Array.from(raw, char => char.charCodeAt(0))], {type: "image/png"}));
      }
      if (path === "/api/logs/save") {
        const response = await nativeFetch("/app/api/logs");
        if (!response.ok) return response;
        return download("璐茜玛日志.txt", new Blob([await response.text()], {type: "text/plain"}));
      }
      if (path === "/api/resources/check") return json({ok: true, state: "idle"});
    }

    let response = await nativeFetch("/app" + input, options);
    if (response.status === 428) {
      const proposal = await response.json();
      if (!window.confirm(proposal.detail)) {
        return new Response(JSON.stringify({detail: "操作已取消。"}), {status: 409});
      }
      response = await nativeFetch("/app/confirm/" + encodeURIComponent(proposal.confirmation), {
        method: "POST", headers: {"Content-Type": "application/json"}, body: "{}",
      });
    }
    let ran = false;
    while (response.status === 202) {
      const {webJob, state} = await response.json();
      if (!webJob) break;
      ran = true;
      showTaskStatus(state === "running" ? "游戏任务执行中" : "游戏任务排队中");
      await wait(850);
      response = await nativeFetch("/app/jobs/" + encodeURIComponent(webJob), {cache: "no-store"});
    }
    if (ran) showTaskStatus(response.ok ? "最近任务已返回结果" : "最近任务未完成，详情见操作结果");
    if (response.status === 401) location.assign("/app/");
    return response;
  };

  document.addEventListener("DOMContentLoaded", () => {
    const password = document.querySelector("#password");
    if (password) {
      password.hidden = true;
      password.disabled = true;
      password.closest(".field")?.classList.add("hidden");
    }
    const status = document.querySelector("#loginStatus");
    if (status) status.textContent = "请从列表选择已在 QQ 绑定并授权的账号。新账号请先在原 QQ 会话扫码登录。";
    const back = document.createElement("a");
    back.href = "/";
    back.textContent = "扫码登录门户";
    status?.after(back);
    taskStatus = document.createElement("span");
    taskStatus.setAttribute("role", "status");
    const header = document.createElement("aside");
    header.className = "trial-toolbar";
    const exit = document.createElement("button");
    exit.textContent = "退出网页体验";
    exit.type = "button";
    exit.addEventListener("click", async () => {
      await nativeFetch("/app/auth/logout", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
      location.assign("/app/");
    });
    header.append(taskStatus, exit);
    document.body.prepend(header);
    setInterval(async () => {
      try {
        const response = await nativeFetch("/app/auth/status", {cache: "no-store"});
        if (!response.ok || (await response.json()).state !== "ready") location.replace("/app/");
      } catch {
        // A temporary transport failure should not discard the open workspace.
      }
    }, 15000);
  });
})();
