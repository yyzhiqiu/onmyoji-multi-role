import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  AuthExpiredError,
  computeBackoffMs,
  createApiClient,
  detectApiBase,
  detectHomeUrl,
  detectLoginUrl,
  fetchSystemHealth,
  isAuthExpiredResponse,
} from "../../workbench/js/core/api-client.js";

function makeResponse({
  status = 200,
  ok = status >= 200 && status < 300,
  redirected = false,
  url = "http://localhost:8080/android/task-api/role-catalog",
  contentType = "application/json",
  body = "{}",
} = {}) {
  return {
    status,
    ok,
    redirected,
    url,
    headers: new Headers({ "content-type": contentType }),
    async json() {
      return typeof body === "string" ? JSON.parse(body) : body;
    },
    async text() {
      return typeof body === "string" ? body : JSON.stringify(body);
    },
    clone() {
      return makeResponse({ status, ok, redirected, url, contentType, body });
    },
  };
}

describe("core/api-client", () => {
  it("auto-detects API base, home URL, and login URL across Caddy and FastAPI mounts", () => {
    assert.equal(detectApiBase({}, { pathname: "/android/tasks/" }), "/android/task-api");
    assert.equal(detectApiBase({}, { pathname: "/workbench/" }), "");
    assert.equal(
      detectApiBase({ __OAS_API_BASE__: "/custom/api///" }, { pathname: "/workbench/" }),
      "/custom/api",
    );
    assert.equal(detectApiBase({ __OAS_API_BASE__: "" }, { pathname: "/android/tasks/" }), "");

    assert.equal(detectHomeUrl({ pathname: "/android/tasks/" }), "/android/tasks/");
    assert.equal(detectHomeUrl({ pathname: "/workbench/" }), "/workbench/");
    assert.equal(detectLoginUrl({ pathname: "/android/tasks/" }), "/android/login?next=tasks");
    assert.equal(detectLoginUrl({ pathname: "/workbench/" }), "/login");
  });

  it("computes exponential backoff 6s -> 12s -> 24s -> 60s", () => {
    assert.equal(computeBackoffMs(1), 6000);
    assert.equal(computeBackoffMs(2), 12000);
    assert.equal(computeBackoffMs(3), 24000);
    assert.equal(computeBackoffMs(4), 60000);
    assert.equal(computeBackoffMs(9), 60000);
  });

  it("detects 401, login redirect, and HTML content-type as auth-expired", () => {
    assert.equal(isAuthExpiredResponse(makeResponse({ status: 401 })), true);
    assert.equal(
      isAuthExpiredResponse(
        makeResponse({ status: 200, redirected: true, url: "http://localhost/android/login?next=tasks" }),
      ),
      true,
    );
    assert.equal(
      isAuthExpiredResponse(makeResponse({ status: 200, contentType: "text/html; charset=utf-8" })),
      true,
    );
    assert.equal(isAuthExpiredResponse(makeResponse({ status: 200 })), false);
  });

  it("throws AuthExpiredError and invokes onAuthExpired on JSON and log text fetches (P0 fix)", async () => {
    let notified = 0;
    const client = createApiClient({
      base: "/android/task-api",
      loginUrl: "/android/login?next=tasks",
      onAuthExpired: () => {
        notified += 1;
      },
      fetchImpl: async (url) => {
        if (url.includes("recent-log")) {
          return makeResponse({
            status: 200,
            contentType: "text/html; charset=utf-8",
            body: "<html><body>Login Form</body></html>",
          });
        }
        return makeResponse({ status: 401, body: { detail: "Unauthorized" } });
      },
    });

    await assert.rejects(() => client.fetchJSON("/role-catalog"), (err) => err instanceof AuthExpiredError);
    await assert.rejects(
      () => client.fetchText("/rp/r1/oas1/recent-log"),
      (err) => err instanceof AuthExpiredError,
    );
    assert.equal(notified, 2);
  });

  it("sends PUT JSON body for saveTaskArg and falls back only on legacy query-param 422", async () => {
    const calls = [];
    const modernClient = createApiClient({
      base: "/android/task-api",
      fetchImpl: async (url, opts) => {
        calls.push({ url, opts });
        return makeResponse({ status: 200, body: { ok: true } });
      },
    });

    await modernClient.saveTaskArg("r1", "Hunt", "scheduler", "enable", "boolean", true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/android/task-api/rp/r1/oas1/Hunt/scheduler/enable/value");
    assert.equal(calls[0].opts.method, "PUT");
    assert.deepEqual(JSON.parse(calls[0].opts.body), { types: "boolean", value: "true" });

    // Legacy backend returning 422 missing query param -> transparent single retry
    const legacyCalls = [];
    const legacyClient = createApiClient({
      base: "",
      fetchImpl: async (url, opts) => {
        legacyCalls.push({ url, opts });
        if (!url.includes("?")) {
          return makeResponse({
            status: 422,
            body: { detail: [{ loc: ["query", "types"], msg: "Field required" }] },
          });
        }
        return makeResponse({ status: 200, body: { ok: true } });
      },
    });
    await legacyClient.saveTaskArg("r1", "Hunt", "scheduler", "enable", "boolean", false);
    assert.equal(legacyCalls.length, 2);
    assert.match(legacyCalls[1].url, /\?types=boolean&value=false$/);

    // Body validation 422 on modern backend must NOT retry with query params
    const badValCalls = [];
    const strictClient = createApiClient({
      base: "",
      fetchImpl: async (url, opts) => {
        badValCalls.push({ url, opts });
        return makeResponse({
          status: 422,
          body: { detail: [{ loc: ["body", "value"], msg: "Invalid value" }] },
        });
      },
    });
    await assert.rejects(() => strictClient.saveTaskArg("r1", "Hunt", "scheduler", "priority", "integer", "bad"));
    assert.equal(badValCalls.length, 1);
  });

  it("fetchSystemHealth calls /role-catalog/system-health and gracefully returns null on 404 or error", async () => {
    const requested = [];
    const okClient = createApiClient({
      base: "/android/task-api",
      fetchImpl: async (url) => {
        requested.push(url);
        return makeResponse({
          status: 200,
          body: { ocr: { connected: true }, memory: { used_mb: 720, limit_mb: 4096 } },
        });
      },
    });
    const health = await okClient.fetchSystemHealth();
    assert.deepEqual(requested, ["/android/task-api/role-catalog/system-health"]);
    assert.equal(health.memory.used_mb, 720);

    const notFoundClient = createApiClient({
      base: "",
      fetchImpl: async () => makeResponse({ status: 404, body: { detail: "Not Found" } }),
    });
    assert.equal(await notFoundClient.fetchSystemHealth(), null);

    const brokenClient = createApiClient({
      base: "",
      fetchImpl: async () => {
        throw new Error("ECONNREFUSED");
      },
    });
    assert.equal(await brokenClient.fetchSystemHealth(), null);

    // Standalone helper
    const standalone = await fetchSystemHealth({
      base: "/android/task-api/",
      fetchImpl: async (url) => {
        assert.equal(url, "/android/task-api/role-catalog/system-health");
        return makeResponse({ status: 200, body: { ocr_mode: "shared" } });
      },
    });
    assert.deepEqual(standalone, { ocr_mode: "shared" });
    assert.equal(
      await fetchSystemHealth({
        base: "",
        fetchImpl: async () => makeResponse({ status: 404, body: {} }),
      }),
      null,
    );
  });
});
