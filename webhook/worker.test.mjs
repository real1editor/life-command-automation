import assert from "node:assert/strict";

const calls = [];
globalThis.fetch = async (url, init = {}) => {
  calls.push({ url, init });
  return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
};

const { default: worker } = await import("./cloudflare-worker.js");

const env = {
  TELEGRAM_WEBHOOK_SECRET: "mock-secret",
  TELEGRAM_BOT_TOKEN: "mock-bot-token",
  GITHUB_PAT: "mock-pat",
  GITHUB_REPO: "real1editor/life-command-automation",
  ALLOWED_TELEGRAM_USER_ID: "12345",
};

const makeRequest = (secret, update) => ({
  method: "POST",
  headers: { get: (k) => (k.toLowerCase() === "x-telegram-bot-api-secret-token" ? secret : null) },
  json: async () => update,
});

const callbackUpdate = {
  update_id: 1,
  callback_query: {
    id: "cb1",
    from: { id: 12345, username: "tester" },
    message: { message_id: 10, chat: { id: -1005632504727 }, text: "Job alert" },
    data: "job:apply:0123456789abcdef",
  },
};

let res = await worker.fetch(makeRequest("wrong-secret", callbackUpdate), env);
assert.equal(res.status, 401);

calls.length = 0;
res = await worker.fetch(makeRequest("mock-secret", callbackUpdate), env);
assert.equal(res.status, 200);
assert.ok(calls.some((c) => c.url.includes("answerCallbackQuery")));
assert.ok(calls.some((c) => c.url.includes("/dispatches")));
const dispatch = calls.find((c) => c.url.includes("/dispatches"));
const payload = JSON.parse(dispatch.init.body);
assert.equal(payload.event_type, "telegram_callback");
assert.equal(payload.client_payload.domain, "job");
assert.equal(payload.client_payload.action, "apply");

calls.length = 0;
const badUser = structuredClone(callbackUpdate);
badUser.callback_query.from.id = 999;
res = await worker.fetch(makeRequest("mock-secret", badUser), env);
assert.equal(res.status, 403);
assert.ok(!calls.some((c) => c.url.includes("/dispatches")));

console.log("WORKER MOCK TEST OK");
