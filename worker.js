export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const res = await env.ASSETS.fetch(request);
    const headers = new Headers(res.headers);
    headers.set("x-content-type-options", "nosniff");
    headers.set("referrer-policy", "strict-origin-when-cross-origin");
    if (url.pathname.endsWith(".glb")) {
      headers.set("content-type", "model/gltf-binary");
      headers.set("cache-control", "public, max-age=86400");
    } else if (url.pathname === "/" || url.pathname.endsWith(".html")) {
      headers.set("cache-control", "public, max-age=300");
    }
    return new Response(res.body, { status: res.status, headers });
  }
};
