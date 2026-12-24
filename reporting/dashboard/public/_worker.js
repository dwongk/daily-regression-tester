// Advanced-mode Pages Worker (supported by both Wrangler and dashboard
// Direct Upload, unlike a functions/ folder which dashboard uploads cannot
// compile). Serves static assets, and proxies /api/* to the private R2
// results bucket bound as RESULTS. The whole site sits behind Cloudflare
// Access, so unauthenticated requests never reach this code.
//
// Routes:
//   /api/manifest.json            -> manifest.json
//   /api/results/<run_id>.ndjson  -> results/<run_id>.ndjson
//   /api/progress.json            -> combined live run-progress view
//                                    (progress/current.json plus the
//                                    per-job progress objects it names)
//   /allure/<run_id>.html         -> allure/<run_id>.html.gz (single-file
//                                    Allure report, stored gzipped)
const ALLOWED = [/^manifest\.json$/, /^results\/[A-Za-z0-9_.-]+\.ndjson$/];
const SAFE_NAME = /^[A-Za-z0-9_.-]+$/;
const ALLURE_PATH = /^\/allure\/([A-Za-z0-9_.-]+)\.html$/;

async function getJson(env, key) {
  const object = await env.RESULTS.get(key);
  if (object === null) return null;
  try {
    return await object.json();
  } catch {
    return null;
  }
}

async function progressResponse(env) {
  const current = await getJson(env, "progress/current.json");
  const payload = { active: false, server_now: new Date().toISOString() };
  if (current && SAFE_NAME.test(current.run_id || "")) {
    payload.current = current;
    payload.active = current.state === "running";
    payload.jobs = {};
    const names = ["prepare", ...(current.configs || []), "report"];
    await Promise.all(names.filter((n) => SAFE_NAME.test(n)).map(async (name) => {
      const job = await getJson(env, `progress/${current.run_id}/${name}.json`);
      if (job) payload.jobs[name] = job;
    }));
  }
  return new Response(JSON.stringify(payload), {
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const allureMatch = url.pathname.match(ALLURE_PATH);
    if (allureMatch) {
      const object = await env.RESULTS.get(`allure/${allureMatch[1]}.html.gz`);
      if (object === null) {
        return new Response("Not found", { status: 404 });
      }
      // Decompress in the worker rather than relying on a
      // content-encoding response header: the header did not survive
      // to the browser in practice, which rendered the raw gzip bytes.
      const stream = object.body.pipeThrough(new DecompressionStream("gzip"));
      return new Response(stream, {
        headers: {
          "content-type": "text/html; charset=utf-8",
          "cache-control": "private, max-age=3600",
        },
      });
    }
    if (!url.pathname.startsWith("/api/")) {
      return env.ASSETS.fetch(request);
    }
    const path = url.pathname.slice("/api/".length);
    if (path === "progress.json") {
      return progressResponse(env);
    }
    if (!ALLOWED.some((re) => re.test(path))) {
      return new Response("Not found", { status: 404 });
    }
    const object = await env.RESULTS.get(path);
    if (object === null) {
      return new Response("Not found", { status: 404 });
    }
    const headers = new Headers();
    headers.set("content-type", path.endsWith(".json") ? "application/json" : "application/x-ndjson");
    headers.set("cache-control", "private, max-age=60");
    return new Response(object.body, { headers });
  },
};
