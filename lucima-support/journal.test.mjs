import test from "node:test";
import assert from "node:assert/strict";
import {journal} from "./journal.mjs";

function capture() {
  const events = [];
  const audit = journal(line => events.push(JSON.parse(line.slice("lucima-support ".length))));
  return {audit, events};
}
const hit = {id:"S1",file:"lucima/backend/tasks.py",line:42,text:"private-source"};
const evidence = new Map([[hit.id, hit]]);

test("only controlled tags and locations cross into the journal", () => {
  const {audit, events} = capture();
  audit.begin("qq", {lucima:"a".repeat(40),bridge:"b".repeat(40)});
  audit.search("秘密商店 sk-sensitive 123456789\nprivate-message", [hit], true);
  audit.context("S1", {...hit,id:"S2"});
  audit.context("S99", null);
  assert.deepEqual(audit.check(["S1","S1"],evidence),["S1"]);
  audit.finish("ok","complete");
  assert.equal(new Set(events.map(e=>e.trace)).size,1);
  assert.equal(events[0].lucima,"aaaaaaaaaa");
  assert.ok(events[1].keywords.includes("秘密商店"));
  assert.equal(events[1].cap_reached,true);
  assert.equal(events[1].locations[0].file,hit.file);
  assert.equal(events[2].location.id,"S2");
  assert.equal(events[3].found,false);
  assert.equal(events[4].contexts,2);
  assert.equal(events[4].validation,"refs_valid");
  assert.doesNotMatch(JSON.stringify(events),/private|123456789|sensitive/);
});

test("no search, empty search and unreferenced results are distinct", () => {
  for (const mode of ["no_search","no_hits","hits"]) {
    const {audit,events} = capture();
    if (mode !== "no_search") audit.search("opaque",mode === "hits" ? [hit] : [],false);
    assert.equal(audit.check([],mode==="hits" ? evidence : new Map()),null);
    audit.finish("no_evidence","evidence");
    assert.equal(events.at(-1).retrieval,mode);
    assert.equal(events.at(-1).validation,"refs_empty");
    assert.doesNotMatch(JSON.stringify(events), /opaque/);
  }
});

test("identify invalid references without logging arbitrary model text", () => {
  for (const [raw,why] of [[undefined,"refs_missing"], ["private","refs_not_array"],
        [["S1","private"],"refs_malformed"], [["S1","S10"],"refs_unknown"]]) {
    const {audit,events} = capture();
    assert.equal(audit.check(raw,evidence),null);
    audit.finish("no_evidence","evidence");
    assert.equal(events[0].validation,why);
    assert.doesNotMatch(JSON.stringify(events),/private/);
  }
});

test("bounded diagnostics also work on early exit", () => {
  const {audit,events} = capture();
  audit.budget();
  audit.budget();
  audit.finish("timeout","sdk");
  assert.equal(events.length,2);
  assert.equal(events[1].limited,true);
  assert.equal(events[1].validation,"not_checked");
  const broken = journal(()=>{throw new Error("unavailable")});
  assert.deepEqual(broken.check(["S1"],evidence),["S1"]);
  broken.finish("ok","complete");
});
