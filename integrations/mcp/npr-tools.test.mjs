import test from "node:test";
import assert from "node:assert/strict";
import {createNprTools,githubRequest} from "./npr-tools.mjs";
const old={schema:"npr-chat/2",op:"play",nonce:"test-old-01",payload:{}};
const command={schema:"npr-chat/2",op:"play",nonce:"test-new-01",payload:{player:"Я — Шики.",basis:"oldsha"}};
const saved={nonce:command.nonce,status:"saved",id:"s47.text.038",gm:"— Дословно.\n\n*Тишина.*"};
function fixture({prior=old,priorResult={nonce:old.nonce,status:"saved"},results=[saved],lost=false}={}) {
  const calls=[];let current=prior,clock=0;
  const entry=(value,sha="oldsha")=>({data:{encoding:"base64",content:Buffer.from(JSON.stringify(value)).toString("base64"),sha},etag:"tag"});
  const request=async (path,opts={})=>{
    calls.push({path,opts});
    if(path.startsWith("git/ref/heads/")) return {data:{object:{sha:"pinned"}}};
    if(opts.body){
      assert.equal(path,"contents/NPR_REQUEST.json");
      assert.equal(opts.body.sha,"oldsha");assert.equal(opts.body.branch,"npr/chat");
      current=JSON.parse(Buffer.from(opts.body.content,"base64").toString());
      if(lost)throw new Error("lost acknowledgement");
      return {data:{}};
    }
    if(path.includes("NPR_REQUEST"))return entry(current);
    if(path.includes("NPR_RESULT"))return entry(path.endsWith("pinned")?priorResult:results.shift()||priorResult);
    if(path.includes("NEXT.json"))return entry({cursor:"s47.text.036"});
    if(path.includes("TURN.json"))return entry({id:"s47.text.037",gm:"previous"});
    throw new Error("unexpected path "+path);
  };
  return {calls,tools:createNprTools(request,{waitMs:30,pollMs:5,now:()=>clock,sleep:async ms=>{clock+=ms;}})};
}
test("one submit, waits past stale result, preserves exact scene and input",async()=>{
  const {tools,calls}=fixture({results:[{nonce:old.nonce,status:"saved"},saved]});
  assert.deepEqual(await tools.npr_execute(command),saved);
  const writes=calls.filter(c=>c.opts.body);
  assert.equal(writes.length,1);
  assert.deepEqual(JSON.parse(Buffer.from(writes[0].opts.body.content,"base64")),command);
  assert.equal(calls.filter(c=>c.path.includes("?ref=pinned")).length,2);
});
test("lost acknowledgement verifies request and never submits again",async()=>{
  const {tools,calls}=fixture({lost:true});
  assert.deepEqual(await tools.npr_execute(command),saved);
  assert.equal(calls.filter(c=>c.opts.body).length,1);
});
test("timeout and reconnect do not duplicate",async()=>{
  const {tools,calls}=fixture({prior:command,results:[]});
  assert.equal((await tools.npr_execute(command)).status,"pending");
  assert.equal((await tools.npr_wait(command.nonce)).status,"pending");
  assert.equal(calls.filter(c=>c.opts.body).length,0);
});
test("existing nonce with changed payload rejected",async()=>{
  const {tools,calls}=fixture({prior:command});
  assert.equal((await tools.npr_execute({...command,payload:{player:"different"}})).status,"transport_conflict");
  assert.equal(calls.filter(c=>c.opts.body).length,0);
});
test("other pending command and recoverable draft cannot be overwritten",async()=>{
  for(const priorResult of [{nonce:"another-nonce",status:"saved"},{nonce:old.nonce,status:"draft",recoverable:true}]){
    const {tools,calls}=fixture({priorResult});
    assert.equal((await tools.npr_execute(command)).status,"transport_conflict");
    assert.equal(calls.filter(c=>c.opts.body).length,0);
  }
});
test("draft remains unsaved and scene withheld",async()=>{
  const {tools}=fixture({results:[{...saved,status:"draft",recoverable:true}]});
  const result=await tools.npr_execute(command);
  assert.equal(result.status,"draft");assert.equal(result.recoverable,true);assert.equal(result.gm,undefined);
});
test("context reads immutable tree and reports fold lag",async()=>{
  const {tools,calls}=fixture();
  const result=await tools.npr_context();
  assert.equal(result.basis,"oldsha");assert.equal(result.fold_lag,true);
  assert.equal(calls.filter(c=>c.path.endsWith("?ref=pinned")).length,2);
  assert.equal(calls.filter(c=>c.opts.body).length,0);
});
test("credentials only on fixed GitHub origin, redirects disabled",async()=>{
  const req=githubRequest("test-only",async(url,opts)=>{
    assert.equal(url,"https://api.github.com/repos/sifiroth-gif/NPR/git/ref/heads/npr/chat");
    assert.equal(opts.headers.Authorization,"Bearer test-only");assert.equal(opts.redirect,"error");
    return new Response(JSON.stringify({object:{sha:"x"}}),{status:200});
  });
  assert.equal((await req("git/ref/heads/npr/chat")).data.object.sha,"x");
});
