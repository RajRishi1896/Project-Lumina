// Lumina remote rendezvous: maps a school ID to its current public endpoints.
// KV records expire after ten minutes, so a dead hub stops being advertised
// without any cleanup request.
//
// The same Worker is also the stable public origin for the hub: any path that
// is not a rendezvous API route is reverse-proxied to the current Quick Tunnel
// URL, so the shared workers.dev link keeps working across hub restarts even
// though Cloudflare assigns a new trycloudflare.com hostname each time.

const KEY_PREFIX = "hub:";
const RECORD_TTL_SECONDS = 600;
// A resolve is a KV read, and the free tier bills them. Edge-caching the
// answer for half a minute turns a retry storm (an app relaunching in a loop)
// into one read, without making a fresh publish invisible: publish and delete
// purge this key before returning.
const RESOLVE_CACHE_SECONDS = 30;
const SCHOOL_ID_PATTERN = /^LUMINA-[A-F0-9]{8}$/;
const TUNNEL_PATTERN = /^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/;

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

function schoolIdFrom(pathname, prefix) {
  if (!pathname.startsWith(prefix)) return null;
  const id = decodeURIComponent(pathname.slice(prefix.length));
  return SCHOOL_ID_PATTERN.test(id) ? id : null;
}

function authorized(request, env) {
  const header = request.headers.get("Authorization") || "";
  if (!env.PUBLISH_SECRET) return false;
  return header === `Bearer ${env.PUBLISH_SECRET}`;
}

function invalid(field, detail) {
  return json({ error: "invalid_record", field, detail }, 400);
}

function resolveCacheKey(schoolId, origin) {
  return new Request(`${origin}/resolve/${schoolId}`, { method: "GET" });
}

function validate(record, schoolId) {
  if (record.school_id !== schoolId) return invalid("school_id", "must match the URL");
  if (record.tunnel_url !== null && !TUNNEL_PATTERN.test(record.tunnel_url || "")) {
    return invalid("tunnel_url", "must be a trycloudflare.com URL or null");
  }
  if (record.wan_url !== null) {
    try {
      const parsed = new URL(record.wan_url);
      if (!["http:", "https:"].includes(parsed.protocol)) throw new Error("scheme");
    } catch {
      return invalid("wan_url", "must be an http(s) URL or null");
    }
  }
  return null;
}

// Build the upstream URL by assigning pathname/search on the validated tunnel
// origin. Concatenating them into new URL(...) treats "//host" as a new origin.
export function buildUpstreamUrl(tunnelUrl, pathname, search) {
  const target = new URL(tunnelUrl);
  target.pathname = pathname;
  target.search = search;
  return target;
}

// Reverse-proxy a non-API request to the newest published tunnel URL.
async function proxyToHub(request, env, url) {
  if (url.pathname.startsWith("//")) {
    return json({ error: "invalid_path" }, 400);
  }
  const listing = await env.LUMINA_KV.list({ prefix: KEY_PREFIX, limit: 1 });
  if (!listing.keys.length) {
    return json({ error: "hub_offline", detail: "No hub is currently published." }, 503);
  }
  const record = await env.LUMINA_KV.get(listing.keys[0].name, { type: "json" });
  const tunnelUrl = record && record.tunnel_url;
  if (!tunnelUrl || !TUNNEL_PATTERN.test(tunnelUrl)) {
    return json({ error: "hub_offline", detail: "The hub has no active tunnel." }, 503);
  }

  const tunnelOrigin = new URL(tunnelUrl);
  const target = buildUpstreamUrl(tunnelUrl, url.pathname, url.search);
  const headers = new Headers(request.headers);
  headers.delete("host");
  const init = { method: request.method, headers, redirect: "manual" };
  if (request.method !== "GET" && request.method !== "HEAD") {
    init.body = request.body;
  }

  let response;
  try {
    response = await fetch(target.toString(), init);
  } catch (error) {
    return json({ error: "hub_unreachable", detail: String(error) }, 502);
  }

  const responseHeaders = new Headers(response.headers);
  const location = responseHeaders.get("location");
  if (location) {
    try {
      const resolved = new URL(location, tunnelOrigin);
      if (resolved.origin === tunnelOrigin.origin) {
        responseHeaders.set("location", resolved.pathname + resolved.search + resolved.hash);
      }
    } catch {
      // Leave an unparseable Location untouched.
    }
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers: responseHeaders,
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return json({ ok: true });
    }

    if (request.method === "GET" && url.pathname.startsWith("/resolve/")) {
      // The endpoint is public so an unpaired device can find the hub. The
      // native binding meters per client IP at the edge; without it (local
      // development) the edge cache below still absorbs a retry storm.
      if (env.RESOLVE_LIMITER) {
        const clientIp = request.headers.get("CF-Connecting-IP") || "unknown";
        const verdict = await env.RESOLVE_LIMITER.limit({ key: clientIp });
        if (!verdict.success) return json({ error: "rate_limited" }, 429);
      }
      const schoolId = schoolIdFrom(url.pathname, "/resolve/");
      if (!schoolId) return json({ error: "invalid_school_id" }, 400);
      const cacheKey = resolveCacheKey(schoolId, url.origin);
      const hit = await caches.default.match(cacheKey);
      if (hit) return hit;
      const record = await env.LUMINA_KV.get(KEY_PREFIX + schoolId, { type: "json" });
      if (!record) return json({ error: "not_found" }, 404);
      // proxy_url is this Worker's stable origin. The hub is served there at
      // any path, so devices do not depend on Cloudflare publishing the fresh
      // trycloudflare.com hostname before they can connect.
      const response = json({ ...record, proxy_url: url.origin });
      response.headers.set("Cache-Control", `public, max-age=${RESOLVE_CACHE_SECONDS}`);
      await caches.default.put(cacheKey, response.clone());
      return response;
    }

    if (request.method === "PUT" && url.pathname.startsWith("/publish/")) {
      if (!authorized(request, env)) return json({ error: "unauthorized" }, 401);
      const schoolId = schoolIdFrom(url.pathname, "/publish/");
      if (!schoolId) return json({ error: "invalid_school_id" }, 400);
      let record;
      try {
        record = await request.json();
      } catch {
        return json({ error: "invalid_json" }, 400);
      }
      const problem = validate(record, schoolId);
      if (problem) return problem;
      const stored = {
        school_id: schoolId,
        tunnel_url: record.tunnel_url ?? null,
        wan_url: record.wan_url ?? null,
        wan_usable: Boolean(record.wan_usable),
        updated_at: Number(record.updated_at) || Date.now(),
      };
      await env.LUMINA_KV.put(KEY_PREFIX + schoolId, JSON.stringify(stored), {
        expirationTtl: RECORD_TTL_SECONDS,
      });
      await caches.default.delete(resolveCacheKey(schoolId, url.origin));
      return json({ ok: true, ttl: RECORD_TTL_SECONDS });
    }

    if (request.method === "DELETE" && url.pathname.startsWith("/publish/")) {
      if (!authorized(request, env)) return json({ error: "unauthorized" }, 401);
      const schoolId = schoolIdFrom(url.pathname, "/publish/");
      if (!schoolId) return json({ error: "invalid_school_id" }, 400);
      await env.LUMINA_KV.delete(KEY_PREFIX + schoolId);
      await caches.default.delete(resolveCacheKey(schoolId, url.origin));
      return json({ ok: true });
    }

    // Every other path belongs to the hub web app (the stable public origin).
    return proxyToHub(request, env, url);
  },
};
