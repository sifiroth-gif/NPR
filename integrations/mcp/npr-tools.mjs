// Portable tool handlers for a future authenticated ChatGPT Sites MCP host.
// No SDK, listener, token storage, model calls or live execution on import.
const REPO = "sifiroth-gif/NPR";
const CHAT = "npr/chat";
const STATE = "game-state/shiki";
const NONCE = /^[A-Za-z0-9._-]{8,100}$/;
const OPS = new Set(["play", "prepare", "revise", "finish", "consult", "resume", "discard_draft"]);
const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", {fatal:true});
const isObject = x => x !== null && typeof x === "object" && !Array.isArray(x);
const b64 = s => btoa(Array.from(encoder.encode(s), b => String.fromCharCode(b)).join(""));
const decode = s => JSON.parse(decoder.decode(Uint8Array.from(atob(s.replace(/\s/g, "")), c => c.charCodeAt(0))));
const validNonce = n => typeof n === "string" && NONCE.test(n);
const sleepDefault = ms => new Promise(resolve => setTimeout(resolve, ms));
function same(a,b) {
  if (a === b) return true;
  if (Array.isArray(a) || Array.isArray(b))
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((x,i)=>same(x,b[i]));
  return isObject(a) && isObject(b) && Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every(k => Object.hasOwn(b,k) && same(a[k],b[k]));
}
function validate(request) {
  if (!isObject(request) || Object.keys(request).sort().join(",") !== "nonce,op,payload,schema" ||
      request.schema !== "npr-chat/2" || !OPS.has(request.op) ||
      !validNonce(request.nonce) || !isObject(request.payload)) throw new Error("Invalid NPR request");
}
// Only the authenticated host provides the token, never the model or browser.
// Fetch is injectable so tests need no GitHub account. Do not mount publicly.
export function githubRequest(token, fetchImpl=fetch) {
  if (typeof token !== "string" || !token) throw new Error("Missing host GitHub credential");
  return async (path,{body,etag,timeout=15000}={}) => {
    const headers = {Authorization:"Bearer "+token, Accept:"application/vnd.github+json",
      "X-GitHub-Api-Version":"2022-11-28"};
    if (etag) headers["If-None-Match"]=etag;
    if (body !== undefined) headers["Content-Type"]="application/json";
    const response = await fetchImpl("https://api.github.com/repos/"+REPO+"/"+path,{
      method:body === undefined ? "GET" : "PUT", headers,
      ...(body === undefined ? {} : {body:JSON.stringify(body)}),
      redirect:"error", signal:AbortSignal.timeout(Math.max(1,timeout))
    });
    if (response.status === 304) return {data:null,etag};
    if (!response.ok) {
      const error = new Error("GitHub HTTP "+response.status);
      error.status=response.status; throw error;
    }
    return {data:await response.json(),etag:response.headers.get("etag")};
  };
}

export function createNprTools(request,{now=()=>performance.now(),sleep=sleepDefault,waitMs=120000,pollMs=3000}={}) {
  if (typeof request !== "function" || !Number.isFinite(waitMs) || waitMs<=0 || waitMs>180000 ||
      !Number.isFinite(pollMs) || pollMs<1 || pollMs>30000) throw new Error("Invalid host configuration");
  async function head(branch) {
    return (await request("git/ref/heads/"+branch)).data.object.sha;
  }
  async function file(path,ref,options={}) {
    const r=await request("contents/"+path+"?ref="+encodeURIComponent(ref),options);
    if (r.data===null) return {value:null,etag:r.etag};
    if (r.data.encoding!=="base64" || typeof r.data.sha!=="string") throw new Error("Unexpected GitHub file response");
    return {value:decode(r.data.content),sha:r.data.sha,etag:r.etag};
  }
  function pending(nonce) {return {status:"pending",nonce,rule:"Reconnect using npr_wait with this nonce. Do not submit a new move."};}
  function conflict(nonce,reason) {return {status:"transport_conflict",nonce,reason};}
  function terminal(result,nonce) {
    if (!isObject(result)||result.nonce!==nonce||typeof result.status!=="string") return null;
    if (result.status==="saved") {
      if (typeof result.gm!=="string"||!result.gm||typeof result.id!=="string")
        return conflict(nonce,"Saved result missing required fields; inspect TURN");
      return result; // Exact text, no transformation.
    }
    if (result.status==="draft") {
      const {gm,...metadata}=result;
      return {...metadata,rule:"Uncommitted scene; recover same draft, never generate a replacement or publish as saved."};
    }
    return result;
  }
  async function wait(nonce) {
    if (!validNonce(nonce)) throw new Error("Invalid nonce");
    const deadline=now()+waitMs;
    let etag;
    while (now()<deadline) {
      try {
        const r=await file("NPR_RESULT.json",CHAT,{etag,timeout:Math.max(1,Math.min(15000,deadline-now()))});
        etag=r.etag;
        const result=terminal(r.value,nonce);
        if (result) return result;
      } catch(e) {
        if (e.status && ![408,429,500,502,503,504].includes(e.status))
          return conflict(nonce,"Cannot read result; inspect original nonce, do not replay");
      }
      const remaining=deadline-now();
      if (remaining>0) await sleep(Math.min(pollMs,remaining));
    }
    return pending(nonce);
  }
  async function execute(command) {
    validate(command);
    const nonce=command.nonce;
    let previous,result;
    try {
      const ref=await head(CHAT);
      [previous,result]=await Promise.all([file("NPR_REQUEST.json",ref),file("NPR_RESULT.json",ref)]);
    } catch {return conflict(nonce,"Cannot read coherent request/result; no write attempted");}
    if (previous.value.nonce===nonce) {
      if (!same(previous.value,command)) return conflict(nonce,"Nonce belongs to a different request");
      return terminal(result.value,nonce)||await wait(nonce);
    }
    if (previous.value.nonce!==result.value.nonce) return conflict(nonce,"Another request pending; resolve its nonce first");
    if (result.value.nonce===nonce) return conflict(nonce,"Nonce already completed");
    if (result.value.status==="draft" && result.value.recoverable &&
        (!["resume","discard_draft"].includes(command.op)||!same(command.payload,{reply_to:result.value.nonce})))
      return conflict(nonce,"Recover the existing draft first");
    // CAS uses the SHA from the same immutable tree. No retry of a write.
    try {
      await request("contents/NPR_REQUEST.json",{body:{branch:CHAT,sha:previous.sha,
        message:"NPR command "+nonce,content:b64(JSON.stringify(command)+"\n")}});
    } catch {
      try {
        const observed=await file("NPR_REQUEST.json",CHAT);
        if (!same(observed.value,command)) return conflict(nonce,"Submission not confirmed; inspect request before retry");
      } catch {return pending(nonce);}
    }
    return wait(nonce);
  }
  async function context() {
    // All reads from one immutable commit, do not pretend fold lag is current.
    const ref=await head(STATE);
    const [next,turn]=await Promise.all([file("recovery/NEXT.json",ref),file("recovery/TURN.json",ref)]);
    return {state_commit:ref,basis:turn.sha,fold_lag:next.value.cursor!==turn.value.id,
      next:next.value,turn:turn.value};
  }
  return {npr_context:context,npr_execute:execute,npr_wait:wait};
}
