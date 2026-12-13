#!/usr/bin/env python3
"""Deploy robot-gallery to Cloudflare Workers in ONE connector execute call.
Files are fetched from the public GitHub repo inside the execute sandbox,
so no large base64 payloads pass through CLI arguments / approval cards."""
import json, subprocess, sys

FILES = ["index.html", "robo-01.glb", "g1.glb", "robo-01.png", "g1.png"]
BASE = "https://cdn.jsdelivr.net/gh/iamyours/robot-gallery@main/"

code = """
async () => {
  const BASE = %s;
  const FILES = %s;
  const MIME = {html:"text/html", glb:"model/gltf-binary", png:"image/png"};
  const data = {}, manifest = {};
  for (const f of FILES) {
    const r = await fetch(BASE + f);
    if (!r.ok) throw new Error("fetch " + f + " " + r.status);
    const buf = new Uint8Array(await r.arrayBuffer());
    data[f] = buf;
    const digest = await crypto.subtle.digest("SHA-256", buf);
    const hash = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, "0")).join("").slice(0, 32);
    manifest["/" + f] = { hash, size: buf.length };
  }
  const workerText = await (await fetch(BASE + "worker.js")).text();
  const session = (await cloudflare.request({
    method: "POST",
    path: `/accounts/${accountId}/workers/scripts/robot-gallery/assets-upload-session`,
    body: { manifest }
  })).result;
  let completion = session.jwt;
  const byHash = {};
  for (const f of FILES) byHash[manifest["/" + f].hash] = f;
  const b64 = (buf) => { let s = ""; for (let i = 0; i < buf.length; i += 32768) s += String.fromCharCode(...buf.subarray(i, i + 32768)); return btoa(s); };
  for (const bucket of (session.buckets || [])) {
    const form = new FormData();
    for (const h of bucket) {
      const f = byHash[h];
      const ext = f.split(".").pop();
      form.append(h, new Blob([b64(data[f])], { type: MIME[ext] || "application/octet-stream" }), h);
    }
    const up = (await cloudflare.request({
      method: "POST",
      path: `/accounts/${accountId}/workers/assets/upload`,
      query: { base64: "true" },
      body: form,
      headers: { Authorization: "Bearer " + session.jwt }
    })).result;
    if (up && up.jwt) completion = up.jwt;
  }
  const metadata = {
    main_module: "worker.js",
    compatibility_date: "2025-12-01",
    bindings: [{ type: "assets", name: "ASSETS" }],
    assets: { jwt: completion, config: { html_handling: "auto-trailing-slash", not_found_handling: "none", run_worker_first: true } }
  };
  const form = new FormData();
  form.append("metadata", new Blob([JSON.stringify(metadata)], { type: "application/json" }));
  form.append("worker.js", new Blob([workerText], { type: "application/javascript+module" }), "worker.js");
  const put = await cloudflare.request({ method: "PUT", path: `/accounts/${accountId}/workers/scripts/robot-gallery`, body: form });
  const sub = await cloudflare.request({ method: "PUT", path: `/accounts/${accountId}/workers/scripts/robot-gallery/subdomain`, body: { enabled: true } });
  return { stage: "done", script_id: put.result && put.result.id, subdomain: sub.result,
           sizes: Object.fromEntries(FILES.map(f => [f, data[f].length])) };
}
""" % (json.dumps(BASE), json.dumps(FILES))

r = subprocess.run(["/opt/hatch/bin/cloudflare", "execute", "--arguments-json",
                    json.dumps({"code": code})], capture_output=True, text=True, timeout=600)
print(r.stdout[:4000])
print(r.stderr[:1000], file=sys.stderr)
