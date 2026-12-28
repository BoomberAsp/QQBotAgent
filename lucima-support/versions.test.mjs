import test from "node:test";
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {restore, openCatalog} from "./versions.mjs";

test("direct reverse patch never mutates the base; wrong targets fail closed", () => {
  const hash = x => createHash("sha256").update(JSON.stringify(x)).digest("hex");
  const base = {"lucima/a":["before","x","middle","after"],"lucima/b":["old"]};
  const result = {"lucima/a":["before","new","middle"],"lucima/c":["added"]};
  const entry = {commit:"target",sha256:hash(result)};
  const packet = {base:hash(base),target:"target",sha256:hash(result),changes:{
    "lucima/a":{edit:[[1,2,["new"]],[3,4,[]]]}, "lucima/b":null, "lucima/c":{create:["added"]}
  }};
  assert.deepEqual(restore(base,packet,entry,hash(base)),result);
  assert.equal(hash(base),packet.base);
  for (const patch of [{base:"bad"},{target:"bad"},{sha256:"bad"},{changes:{}},
    {changes:{"../outside":{create:[]}}},{changes:{"lucima/a":{edit:[[3,1,[]]]}}}]) {
    assert.throws(()=>restore(base,{...packet,...patch},entry,hash(base)));
  }
});

test("compiled snapshots separate QQ, official and enhanced", {skip:!process.env.CATALOG_DIR}, () => {
  const {manifest,view,select,ids} = openCatalog(process.env.CATALOG_DIR);
  for (const id of ids) assert.ok(view(id).files["lucima/backend/version.py"]);
  const route = {generation:manifest.generation,primary:"official-1.3.8",compare:"enhanced"};
  const [a,b] = select(route);
  assert.equal(a.entry.gear,false);
  assert.equal(b.entry.gear,true);
  assert.ok(view("official-1.4.0").files["lucima/ios/client/main.m"]);
  assert.ok(view("bot").files["bridge/QQBot/agent/lucima_tools.py"]);
  assert.equal(a.files["bridge/QQBot/agent/lucima_tools.py"],undefined);
  assert.equal(b.files["bridge/QQBot/agent/lucima_tools.py"],undefined);
  assert.throws(()=>select({...route,generation:"old"}));
  assert.throws(()=>select({...route,primary:"bot"}));
  assert.throws(()=>view("../../tmp"));
});
