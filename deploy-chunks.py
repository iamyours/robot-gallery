#!/usr/bin/env python3
"""Chunked deploy of robot-gallery to Cloudflare Workers + KV.
Each connector execute call carries <=~114KB (CLI arg limit ~128KB);
user approved the ~7 approval cards. Resumable via .deploy-state.json."""
import base64, gzip, json, pathlib, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parent
STATE = ROOT / ".deploy-state.json"
FILES = {  # kv key prefix -> local file
    "robo.glb": "robo-01-draco.glb",
    "g1.glb": "g1-draco.glb",
    "robo.jpg": "robo-01.jpg",
    "g1.jpg": "g1.jpg",
}
CHUNK = 84000          # binary bytes per piece -> 112000 base64 chars
B64_BUDGET = 112000    # base64 chars per execute call

def cf(code):
    args = json.dumps({"code": code})
    assert len(args) < 125000, len(args)
    r = subprocess.run(["/opt/hatch/bin/cloudflare", "execute", "--arguments-json", args],
                       capture_output=True, text=True, timeout=300)
    try:
        d = json.loads(r.stdout.strip())
        text = d["content"][0]["text"]
        if d.get("isError"):
            raise RuntimeError(text[:1500])
        return json.loads(text)
    except (KeyError, IndexError, json.JSONDecodeError):
        raise RuntimeError("CF call failed: " + r.stdout[:1500] + r.stderr[:500])

# Build pieces and pack into calls
pieces = []   # (key, bytes)
counts = {}
for key, fname in FILES.items():
    data = (ROOT / fname).read_bytes()
    n = (len(data) + CHUNK - 1) // CHUNK
    counts[key] = n
    for i in range(n):
        pieces.append((f"{key}:{i}", data[i*CHUNK:(i+1)*CHUNK]))
calls, cur, cur_b64 = [], [], 0
for key, data in sorted(pieces, key=lambda p: -len(p[1])):
    b64len = 4 * ((len(data) + 2) // 3)
    if cur and cur_b64 + b64len > B64_BUDGET:
        calls.append(cur); cur, cur_b64 = [], 0
    cur.append((key, data)); cur_b64 += b64len
if cur: calls.append(cur)
print(f"{len(pieces)} pieces in {len(calls)} upload calls + 1 worker deploy call", flush=True)

state = json.loads(STATE.read_text()) if STATE.exists() else {"done_calls": []}
ns_id = state.get("ns_id")

for idx, call in enumerate(calls):
    if idx in state["done_calls"]:
        print(f"call {idx+1}/{len(calls)} already done, skip", flush=True); continue
    puts = []
    for key, data in call:
        b64 = base64.b64encode(data).decode()
        puts.append(
            f"await put({json.dumps(key)}, {json.dumps(b64)});")
    code = f"""
async () => {{
  let nsId = {json.dumps(ns_id)};
  if (!nsId) {{
    const list = (await cloudflare.request({{method:"GET",
      path:`/accounts/${{accountId}}/storage/kv/namespaces`, query:{{per_page:100}}}})).result || [];
    let ns = list.find(n => n.title === "robot-gallery-assets");
    if (!ns) ns = (await cloudflare.request({{method:"POST",
      path:`/accounts/${{accountId}}/storage/kv/namespaces`,
      body:{{title:"robot-gallery-assets"}}}})).result;
    nsId = ns.id;
  }}
  const put = async (key, b64) => {{
    const bin = atob(b64);
    const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
    await cloudflare.request({{method:"PUT",
      path:`/accounts/${{accountId}}/storage/kv/namespaces/${{nsId}}/values/${{encodeURIComponent(key)}}`,
      body: bytes, contentType:"application/octet-stream"}});
  }};
  {chr(10).join(puts)}
  return {{ns_id: nsId, put: {json.dumps([k for k,_ in call])}}};
}}
"""
    res = cf(code)
    ns_id = res["ns_id"]
    state.update(ns_id=ns_id, done_calls=sorted(state["done_calls"] + [idx]))
    STATE.write_text(json.dumps(state))
    print(f"call {idx+1}/{len(calls)} uploaded {res['put']}", flush=True)

# Final: worker with embedded index + KV assembly
index_gz = base64.b64encode(gzip.compress((ROOT / "index.html").read_bytes(), 9)).decode()
worker = f"""
const INDEX_GZ = {json.dumps(index_gz)};
const COUNTS = {json.dumps(counts)};
const TYPES = {{"robo.glb":"model/gltf-binary","g1.glb":"model/gltf-binary",
                "robo.jpg":"image/jpeg","g1.jpg":"image/jpeg"}};
const ROUTES = {{"/robo-01.glb":"robo.glb","/g1.glb":"g1.glb",
                 "/robo-01.jpg":"robo.jpg","/g1.jpg":"g1.jpg"}};
async function indexHtml() {{
  const bin = atob(INDEX_GZ);
  const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return await new Response(stream).text();
}}
export default {{
  async fetch(request, env) {{
    const url = new URL(request.url);
    if (url.pathname === "/" || url.pathname === "/index.html") {{
      return new Response(await indexHtml(), {{headers:{{
        "content-type":"text/html; charset=utf-8",
        "cache-control":"public, max-age=300",
        "x-content-type-options":"nosniff"}}}});
    }}
    const key = ROUTES[url.pathname];
    if (!key) return new Response("not found", {{status:404}});
    const parts = [];
    let total = 0;
    for (let i = 0; i < COUNTS[key]; i++) {{
      const buf = await env.ASSETS_KV.get(key + ":" + i, "arrayBuffer");
      if (!buf) return new Response("missing chunk", {{status:502}});
      parts.push(new Uint8Array(buf)); total += buf.byteLength;
    }}
    const out = new Uint8Array(total);
    let off = 0;
    for (const p of parts) {{ out.set(p, off); off += p.length; }}
    return new Response(out, {{headers:{{
      "content-type": TYPES[key],
      "cache-control":"public, max-age=86400",
      "x-content-type-options":"nosniff"}}}});
  }}
}};
"""
code = f"""
async () => {{
  const metadata = {{main_module:"worker.js", compatibility_date:"2025-12-01",
    bindings:[{{type:"kv_namespace", name:"ASSETS_KV", namespace_id:{json.dumps(ns_id)}}}]}};
  const form = new FormData();
  form.append("metadata", new Blob([JSON.stringify(metadata)], {{type:"application/json"}}));
  form.append("worker.js", new Blob([{json.dumps(worker)}], {{type:"application/javascript+module"}}), "worker.js");
  const put = await cloudflare.request({{method:"PUT",
    path:`/accounts/${{accountId}}/workers/scripts/robot-gallery`, body:form}});
  const sub = await cloudflare.request({{method:"PUT",
    path:`/accounts/${{accountId}}/workers/scripts/robot-gallery/subdomain`,
    body:{{enabled:true, previews_enabled:true}}}});
  return {{stage:"done", script_id: put.result && put.result.id, subdomain: sub.result}};
}}
"""
res = cf(code)
print("worker deployed:", res, flush=True)
print("URL: https://robot-gallery.merry2026.workers.dev", flush=True)
