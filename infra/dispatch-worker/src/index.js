// Cloudflare Worker：每天按 Cron Trigger 调 GitHub API 的 workflow_dispatch 接口，
// 触发 GET UP 工作流。部署步骤见同目录 README.md。

const DEFAULT_ATTEMPTS = 3;
const DEFAULT_RETRY_DELAY_MS = 2000;

export default {
  async scheduled(_controller, env) {
    const result = await dispatchWorkflow(env);
    if (!result.ok) {
      throw new Error(`dispatch failed: ${result.error}`);
    }
  },

  async fetch(request, env) {
    const url = new URL(request.url);

    // 手动触发入口（用于部署后验证）：POST /dispatch，请求头 X-Dispatch-Key。
    if (url.pathname === "/dispatch") {
      if (request.method !== "POST") {
        return Response.json(
          { ok: false, error: "method not allowed" },
          { status: 405 },
        );
      }
      const providedKey = request.headers.get("x-dispatch-key");
      if (!env.DISPATCH_KEY || providedKey !== env.DISPATCH_KEY) {
        return Response.json({ ok: false, error: "unauthorized" }, { status: 401 });
      }
      const result = await dispatchWorkflow(env);
      return Response.json(result, { status: result.ok ? 200 : 502 });
    }

    return Response.json({ ok: true, service: "moning-get-up-dispatch" });
  },
};

export async function dispatchWorkflow(env) {
  const owner = env.GITHUB_OWNER;
  const repo = env.GITHUB_REPO || "2027";
  const workflow = env.WORKFLOW_FILE || "get_up.yml";
  const ref = env.GITHUB_REF || "main";

  if (!owner) {
    return { ok: false, error: "GITHUB_OWNER is not configured" };
  }
  if (!env.GITHUB_TOKEN) {
    return { ok: false, error: "GITHUB_TOKEN is not configured" };
  }

  const apiUrl = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`;
  const attempts = Number(env.DISPATCH_ATTEMPTS ?? DEFAULT_ATTEMPTS);
  const retryDelayMs = Number(env.RETRY_DELAY_MS ?? DEFAULT_RETRY_DELAY_MS);

  let lastError = "";
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      const response = await fetch(apiUrl, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GITHUB_TOKEN}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "moning-get-up-dispatch",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ ref }),
      });

      if (response.status === 204) {
        console.log(`dispatched ${owner}/${repo} ${workflow}@${ref}`);
        return { ok: true, status: 204 };
      }

      lastError = `${response.status} ${await response.text()}`;
      // 4xx 除 429 限流外重试没有意义，直接结束。
      if (response.status >= 400 && response.status < 500 && response.status !== 429) {
        break;
      }
    } catch (error) {
      lastError = error instanceof Error ? error.message : String(error);
    }

    if (attempt < attempts) {
      await new Promise((resolve) => setTimeout(resolve, retryDelayMs * attempt));
    }
  }

  console.error(`dispatch failed: ${lastError}`);
  return { ok: false, error: lastError };
}
