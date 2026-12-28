import {createHash} from "node:crypto";
import {readFileSync} from "node:fs";
import {gunzipSync} from "node:zlib";
import {join} from "node:path";
import {fileURLToPath} from "node:url";

function digest(files) {
  const sorted = Object.fromEntries(Object.keys(files).sort().map(k => [k, files[k]]));
  return createHash("sha256").update(JSON.stringify(sorted)).digest("hex");
}

function requireValid(ok) {
  if (!ok) throw new Error("catalog_error");
}

export function restore(base, packet, entry, baseHash) {
  requireValid(packet.base === baseHash && packet.target === entry.commit && packet.sha256 === entry.sha256);
  const files = {...base};
  for (const [name, operation] of Object.entries(packet.changes)) {
    requireValid(name.startsWith("lucima/") && !name.includes(".."));
    if (operation === null) {
      requireValid(Object.hasOwn(files, name));
      delete files[name];
    } else if (Array.isArray(operation.create)) {
      requireValid(!Object.hasOwn(files, name));
      files[name] = operation.create;
    } else {
      const previous = files[name], updated = [];
      let offset = 0;
      for (const [i,j,replacement] of operation.edit) {
        requireValid(Number.isInteger(i) && Number.isInteger(j) && offset <= i &&
          i <= j && j <= previous.length && Array.isArray(replacement));
        for (let n = offset; n < i; n++) updated.push(previous[n]);
        for (const line of replacement) updated.push(line);
        offset = j;
      }
      files[name] = updated.concat(previous.slice(offset));
    }
  }
  requireValid(digest(files) === entry.sha256);
  return files;
}

export function openCatalog(root = fileURLToPath(new URL("./", import.meta.url))) {
  const manifest = JSON.parse(readFileSync(join(root, "manifest.json")));
  const snapshot = JSON.parse(readFileSync(join(root, "snapshot.json")));
  const {generation, ...payload} = manifest;
  // The publisher serializes nested objects with keys sorted recursively.
  requireValid(payload.schema === 1 && digest(payload) === generation &&
    snapshot.versions.lucima === manifest.base.commit && snapshot.versions.bridge === manifest.bridge);
  const base = Object.fromEntries(Object.entries(snapshot.files).filter(([k]) => k.startsWith("lucima/")));
  requireValid(digest(base) === manifest.base.sha256);
  const entries = new Map([["enhanced",manifest.base],["bot",{...manifest.base,edition:"bot"}]]);
  for (const [v,entry] of Object.entries(manifest.official)) {
    requireValid(/^\d+\.\d+\.\d+$/.test(v) && v === entry.version);
    entries.set("official-"+v,entry);
  }
  function view(id) {
    const entry = entries.get(id);
    requireValid(entry);
    let files = id === "bot" ? snapshot.files : base;
    if (id.startsWith("official-")) {
      const raw = readFileSync(join(root, id+".json.gz"));
      const packet = JSON.parse(gunzipSync(raw,{maxOutputLength: 16*1024*1024}));
      files = restore(base,packet,entry,manifest.base.sha256);
    }
    return {id,files,entry,versions:{lucima:entry.commit,...(id === "bot" ? {bridge:manifest.bridge} : {})}};
  }
  function select(route) {
    requireValid(route?.generation === generation);
    const ids = [route.primary,route.compare].filter(Boolean);
    requireValid(ids.length && (!ids.includes("bot") || ids.length === 1));
    return ids.map(view);
  }
  return {manifest,view,select,ids:[...entries.keys()]};
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const catalog = openCatalog(process.argv[2]);
  for (const id of catalog.ids) {
    const v = catalog.view(id);
    console.log(id, v.entry.commit.slice(0,10), Object.keys(v.files).length, "verified");
  }
}
