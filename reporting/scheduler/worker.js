// External scheduler for the Daily regression workflow.
//
// GitHub's `schedule` trigger is best-effort: runs start hours late
// or never appear (observed: a daily slot produced no run
// at all). This Worker replaces it: a Cloudflare Cron Trigger fires
// at 06:17 UTC daily and calls the workflow_dispatch API, which
// queues the run immediately.
//
// Secret: GH_DISPATCH_TOKEN — fine-grained GitHub token scoped to
// the tester repository with Actions read/write only.
// The fetch handler exists so the dispatch can be tested on demand:
// POST /dispatch with header X-Dispatch-Secret matching the
// TEST_SECRET secret. Everything else returns 404.

const DISPATCH_URL =
  "https://api.github.com/repos/<owner>/<repo>/actions/workflows/daily-regression.yml/dispatches";

async function dispatch(env) {
  const res = await fetch(DISPATCH_URL, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "regression-scheduler-worker",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref: "main" }),
  });
  // 204 = queued. Anything else is logged for the dashboard's
  // Workers Logs; the next day's trigger is the retry.
  console.log(`dispatch -> ${res.status}`);
  return res.status;
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(dispatch(env));
  },
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/dispatch" && request.method === "POST") {
      if (!env.TEST_SECRET || request.headers.get("X-Dispatch-Secret") !== env.TEST_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const status = await dispatch(env);
      return new Response(`dispatch -> ${status}`, { status: status === 204 ? 200 : 502 });
    }
    return new Response("not found", { status: 404 });
  },
};
