// The address that everyone visits. Pages and files that are the same for all come from Cloudflare (python -m app.build_site),
// everything else from the API. Settings: API, and the secret PROXY_SECRET. More: ops/README.md.
const CHOICE = ["election", "office", "level"]; // with these in the address the server writes another menu or preview
const DOWN = new Set([502, 504]); // what a host says for an API that does not answer. Cloudflare says 520 and up

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const asks = request.method === "GET" || request.method === "HEAD";
    const fixed = asks && /^\/[a-z]+$/.test(url.pathname) ? () => env.ASSETS.fetch(new Request(url, request)) : null;
    if (fixed && !CHOICE.some((name) => url.searchParams.has(name))) {
      const page = await fixed();
      if (page.status !== 404) return page;
    }
    const reply = await fromApi(request, url, env, ctx).catch(() => null);
    if (reply && !DOWN.has(reply.status) && reply.status < 520) return reply;
    if (fixed) {
      const page = await fixed();
      if (page.status !== 404) return page; // its menu forgets the choice, but it opens
    }
    return sorry(request, url, env);
  },
};

async function fromApi(request, url, env, ctx) {
  const may = request.method === "GET" && !request.headers.has("Authorization") && !request.headers.has("Range");
  const key = new Request(url); // only the address: nothing of the person who asks
  const kept = may && await caches.default.match(key);
  if (kept) return unchanged(request, kept);

  const to = new URL(url); // never new URL(path, API): "//elsewhere" would be another host, and get our secret
  const api = new URL(env.API);
  [to.protocol, to.hostname, to.port] = [api.protocol, api.hostname, api.port]; // `host` alone would keep our own port
  const headers = new Headers(request.headers);
  // The API believes the address only with the secret beside it. What a visitor writes there is always replaced.
  headers.set("OurTally-Visitor", request.headers.get("CF-Connecting-IP") ?? "");
  headers.set("OurTally-Proxy", env.PROXY_SECRET ?? "");
  if (may) headers.delete("If-None-Match"); // a 304 cannot be kept for others, so we compare ourselves
  const reply = await fetch(to, { method: request.method, headers, body: request.body, redirect: "manual" });

  if (may && forEveryone(reply)) ctx.waitUntil(caches.default.put(key, unpacked(reply.clone())));
  const at = reply.headers.get("Location");
  if (at && URL.canParse(at) && new URL(at).host === api.host) { // the framework writes whole addresses
    const moved = new Response(reply.body, reply), there = new URL(at);
    moved.headers.set("Location", there.pathname + there.search);
    return moved;
  }
  return may ? unchanged(request, reply) : reply;
}

/** The cache gives bytes back as it got them, also to a phone that wants another compression. Cloudflare compresses it again. */
function unpacked(reply) {
  const plain = new Response(reply.body, reply);
  for (const name of ["Content-Encoding", "Content-Length"]) plain.headers.delete(name);
  return plain;
}

function forEveryone(reply) {
  const rule = reply.headers.get("Cache-Control") ?? "";
  return reply.status === 200 && !reply.headers.has("Set-Cookie") && /\bpublic\b/.test(rule)
    && /\bmax-age=[1-9]/.test(rule) && !/private|no-store|no-cache/.test(rule);
}

function unchanged(request, reply) {
  const plain = (tag) => tag.trim().replace(/^W\//, ""), tag = reply.headers.get("ETag");
  const has = (request.headers.get("If-None-Match") ?? "").split(",").map(plain);
  if (reply.status !== 200 || !tag || !has.includes(plain(tag))) return reply;
  reply.body?.cancel();
  const headers = new Headers(reply.headers);
  for (const name of ["Content-Length", "Content-Type", "Content-Encoding"]) headers.delete(name);
  return new Response(null, { status: 304, headers });
}

async function sorry(request, url, env) {
  const headers = { "Retry-After": "10", "Cache-Control": "no-store" };
  if (request.method === "GET" && (request.headers.get("Accept") ?? "").includes("text/html")) {
    const page = await env.ASSETS.fetch(new URL("/down", url));
    const reply = new Response(page.body, { status: 503, headers: page.headers });
    reply.headers.set("Retry-After", headers["Retry-After"]);
    return reply;
  }
  // The same as app/errors.py says when the database does not answer.
  const body = { type: "about:blank", title: "Service Unavailable", status: 503, code: "not_available",
    detail: "The site is not available for a moment. Please try again." };
  return Response.json(body, { status: 503, headers: { ...headers, "Content-Type": "application/problem+json" } });
}
