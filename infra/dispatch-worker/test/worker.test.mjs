import assert from "node:assert/strict";
import test from "node:test";

import worker, { dispatchWorkflow } from "../src/index.js";

const baseEnv = {
  GITHUB_OWNER: "acme",
  GITHUB_REPO: "2027",
  GITHUB_REF: "main",
  WORKFLOW_FILE: "get_up.yml",
  GITHUB_TOKEN: "dummy-token",
  DISPATCH_KEY: "test-dispatch-key",
  RETRY_DELAY_MS: "0",
};

const expectedUrl =
  "https://api.github.com/repos/acme/2027/actions/workflows/get_up.yml/dispatches";

async function withMockFetch(handler, run) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = handler;
  try {
    return await run();
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test("scheduled() dispatches get_up.yml on main with a GitHub token", async () => {
  const calls = [];
  await withMockFetch(
    async (url, init) => {
      calls.push({ url, init });
      return new Response(null, { status: 204 });
    },
    () => worker.scheduled({}, baseEnv),
  );

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, expectedUrl);
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.headers.Authorization, "Bearer dummy-token");
  assert.equal(calls[0].init.headers.Accept, "application/vnd.github+json");
  assert.deepEqual(JSON.parse(calls[0].init.body), { ref: "main" });
});

test("scheduled() retries 5xx responses and throws after the last attempt", async () => {
  let callCount = 0;
  await withMockFetch(
    async () => {
      callCount += 1;
      return new Response("upstream error", { status: 500 });
    },
    () =>
      assert.rejects(
        () => worker.scheduled({}, baseEnv),
        /dispatch failed: 500/,
      ),
  );
  assert.equal(callCount, 3);
});

test("scheduled() does not retry 4xx responses", async () => {
  let callCount = 0;
  await withMockFetch(
    async () => {
      callCount += 1;
      return new Response('{"message":"Bad credentials"}', { status: 401 });
    },
    () =>
      assert.rejects(
        () => worker.scheduled({}, baseEnv),
        /dispatch failed: 401/,
      ),
  );
  assert.equal(callCount, 1);
});

test("scheduled() throws when GITHUB_TOKEN is missing", async () => {
  await withMockFetch(
    async () => {
      throw new Error("fetch should not be called");
    },
    () =>
      assert.rejects(
        () => worker.scheduled({}, { ...baseEnv, GITHUB_TOKEN: "" }),
        /GITHUB_TOKEN/,
      ),
  );
});

test("POST /dispatch with the right key triggers a dispatch", async () => {
  let dispatched = 0;
  await withMockFetch(
    async () => {
      dispatched += 1;
      return new Response(null, { status: 204 });
    },
    async () => {
      const request = new Request("https://worker.example/dispatch", {
        method: "POST",
        headers: { "x-dispatch-key": "test-dispatch-key" },
      });
      const response = await worker.fetch(request, baseEnv);
      assert.equal(response.status, 200);
      assert.deepEqual(await response.json(), { ok: true, status: 204 });
    },
  );
  assert.equal(dispatched, 1);
});

test("POST /dispatch without the right key is rejected", async () => {
  let dispatched = 0;
  await withMockFetch(
    async () => {
      dispatched += 1;
      return new Response(null, { status: 204 });
    },
    async () => {
      const request = new Request("https://worker.example/dispatch", {
        method: "POST",
        headers: { "x-dispatch-key": "wrong-key" },
      });
      const response = await worker.fetch(request, baseEnv);
      assert.equal(response.status, 401);
    },
  );
  assert.equal(dispatched, 0);
});

test("GET / is a health check", async () => {
  const response = await worker.fetch(
    new Request("https://worker.example/"),
    baseEnv,
  );
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {
    ok: true,
    service: "moning-get-up-dispatch",
  });
});

test("dispatchWorkflow() reports missing GITHUB_OWNER", async () => {
  const result = await dispatchWorkflow({ ...baseEnv, GITHUB_OWNER: "" });
  assert.equal(result.ok, false);
  assert.match(result.error, /GITHUB_OWNER/);
});
