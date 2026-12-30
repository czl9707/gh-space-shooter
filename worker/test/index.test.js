import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";

import worker from "../src/index.js";

const TOKEN = "secret-token-value";
const ORIGIN = "https://example.github.io";

let env;
let calls;
let githubReply;

beforeEach(() => {
  calls = [];
  env = {
    GH_TOKEN: TOKEN,
    ALLOWED_ORIGIN: ORIGIN,
    RATE_LIMITER: { limit: async () => ({ success: true }) },
  };
  githubReply = () => Response.json(calendar(53));
  mock.method(console, "error", () => {});
  mock.method(globalThis, "fetch", async (url, init) => {
    calls.push({ url, init });
    return githubReply();
  });
});

afterEach(() => mock.restoreAll());

function calendar(weeks) {
  return {
    data: {
      user: {
        contributionsCollection: {
          contributionCalendar: {
            totalContributions: 7,
            weeks: Array.from({ length: weeks }, (_, i) => ({
              contributionDays: [
                { date: `week-${i}`, contributionCount: i, contributionLevel: "THIRD_QUARTILE" },
              ],
            })),
          },
        },
      },
    },
  };
}

async function get(path, init) {
  const response = await worker.fetch(new Request(`https://api.test${path}`, init), env);
  const text = await response.text();
  assert.ok(!text.includes(TOKEN), "the token must never be sent to a visitor");
  assert.ok(![...response.headers.values()].some((value) => value.includes(TOKEN)));
  assert.equal(response.headers.get("Access-Control-Allow-Origin"), ORIGIN);
  return { response, body: JSON.parse(text) };
}

test("returns the last 52 weeks in the renderer's shape", async () => {
  const { response, body } = await get("/contributions?username=octocat");
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Cache-Control"), "public, max-age=3600");
  assert.equal(body.username, "octocat");
  assert.equal(body.total_contributions, 7);
  assert.equal(body.weeks.length, 52);
  assert.deepEqual(body.weeks[0], { days: [{ date: "week-1", count: 1, level: 3 }] });

  assert.equal(calls[0].init.headers.Authorization, `Bearer ${TOKEN}`);
  assert.deepEqual(JSON.parse(calls[0].init.body).variables, { username: "octocat" });
});

for (const name of ["", "a b", "-lead", "trail-", "a/b", '"}', "é", "x".repeat(101)]) {
  test(`rejects the username ${JSON.stringify(name.slice(0, 12))} without calling GitHub`, async () => {
    const { response } = await get(`/contributions?username=${encodeURIComponent(name)}`);
    assert.equal(response.status, 400);
    assert.equal(calls.length, 0);
  });
}

test("limits requests per visitor", async () => {
  const keys = [];
  env.RATE_LIMITER.limit = async ({ key }) => (keys.push(key), { success: false });
  const { response } = await get("/contributions?username=octocat", {
    headers: { "CF-Connecting-IP": "192.0.2.1" },
  });
  assert.equal(response.status, 429);
  assert.deepEqual(keys, ["192.0.2.1"]);
  assert.equal(calls.length, 0);
});

test("reports an unknown user", async () => {
  githubReply = () =>
    Response.json({ data: { user: null }, errors: [{ type: "NOT_FOUND", message: "no" }] });
  const { response, body } = await get("/contributions?username=nobody");
  assert.equal(response.status, 404);
  assert.match(body.error, /'nobody' was not found/);
});

const failures = {
  "a GitHub error status": () => new Response(`bad ${TOKEN}`, { status: 401 }),
  "a GraphQL error": () => Response.json({ errors: [{ message: `limit ${TOKEN}` }] }),
  "a reply that is not JSON": () => new Response("<html>"),
  "a network failure": () => {
    throw new TypeError("network down");
  },
};
for (const [name, makeReply] of Object.entries(failures)) {
  test(`hides the details of ${name} and does not cache it`, async () => {
    githubReply = makeReply;
    const { response } = await get("/contributions?username=octocat");
    assert.equal(response.status, 502);
    assert.equal(response.headers.get("Cache-Control"), "no-store");
  });
}

test("says when the token is missing", async () => {
  delete env.GH_TOKEN;
  assert.equal((await get("/contributions?username=octocat")).response.status, 500);
});

test("serves only GET /contributions", async () => {
  assert.equal((await get("/")).response.status, 404);
  assert.equal(
    (await get("/contributions?username=octocat", { method: "POST" })).response.status,
    405,
  );
});
