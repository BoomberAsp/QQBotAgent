// Journal only fixed vocabulary, internal IDs, locations and counts.
// Search terms, model text and exception messages may contain private input.
import {randomUUID} from "node:crypto";
import {writeSync} from "node:fs";

const keywords = [
  "秘密商店","星源商店","商店","报价","冷却","免费","刷新","托管","购买","货架",
  "装备推荐","装备","推荐","匹配","武器","铠甲","戒指","项链","词条","副属性","防御","攻击",
  "短码","登录","扫码","验证","授权","绑定","过期","账号","连接","网络","异常","报错",
  "超时","失败","闪退","更新","版本","安装","缓存","配置","任务","活动","抽卡","招募","记录",
  "cantreset","secret_shop","shop","gear","login","timeout","error","gacha","session","android","windows",
];
function tags(term) {
  const text = term.toLowerCase();
  return keywords.filter(k => text.includes(k)).slice(0, 5);
}
const validId = id => typeof id === "string" && /^S[0-9]{1,3}$/.test(id);
const revision = value => typeof value === "string" && /^[a-f0-9]{40,64}$/.test(value)
  ? value.slice(0, 10) : "unknown";

export function journal(write = line => writeSync(2, line)) {
  const trace = randomUUID();
  const start = performance.now();
  let searches = 0, contexts = 0, returned = 0, limited = false;
  let reason, refs = {};
  function log(event, fields) {
    const data = {trace, event, elapsed_ms: Math.round(performance.now()-start), ...fields};
    try { write("lucima-support " + JSON.stringify(data) + "\n"); }
    catch { /* Logging failures must not change a diagnostic result. */ }
  }
  return {
    begin(platform, versions, route={}) {
      log("begin", {
        platform: ["qq","windows","android","ios","web"].includes(platform) ? platform : "unknown",
        lucima: revision(versions.lucima), bridge: revision(versions.bridge),
        primary: route.primary, compare: route.compare,
        match: ["deployed","version","build","reference","ambiguous","unspecified"].includes(route.match) ? route.match : "unknown",
        version: /^\d{1,3}(\.\d{1,4}){1,3}$/.test(route.version) ? route.version : "unknown"
      });
    },
    budget() {
      if (!limited) log("budget_exhausted", {calls: searches+contexts});
      limited = true;
    },
    search(term, results, capReached, releases=[]) {
      searches++;
      returned += results.length;
      const terms = tags(term);
      log("search", {
        call: searches+contexts, keywords: terms, hits: results.length, cap_reached: capReached,
        releases, locations: results.map(({id,file,line,release}) => ({id,file,line,release}))
      });
    },
    context(id, result) {
      contexts++;
      log("context", {call: searches+contexts, from: validId(id) ? id : null,
        found: !!result, location: result ? {id:result.id,file:result.file,line:result.line,release:result.release} : null});
    },
    // Preserve the existing four-unique-reference limit and validation behavior.
    check(raw, evidence) {
      const ids = [...new Set(Array.isArray(raw) ? raw : [])].slice(0, 4);
      const accepted = ids.filter(id => evidence.has(id));
      const unknown = ids.filter(id => validId(id) && !evidence.has(id));
      const malformed = ids.filter(id => !validId(id)).length;
      refs = {accepted, unknown, malformed, available: evidence.size};
      reason = raw === undefined ? "refs_missing" : !Array.isArray(raw) ? "refs_not_array" :
        !ids.length ? "refs_empty" : malformed ? "refs_malformed" :
        unknown.length ? "refs_unknown" : "refs_valid";
      return ids.length && ids.length === accepted.length ? ids : null;
    },
    finish(status, stage) {
      log("finish", {status, stage, searches, contexts, returned, limited,
        retrieval: !searches ? "no_search" : !returned ? "no_hits" : "hits",
        validation: reason ?? "not_checked", ...refs});
    }
  };
}
