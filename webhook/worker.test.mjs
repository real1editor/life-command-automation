import assert from "node:assert/strict";

const calls = [];
globalThis.fetch = async (url, init = {}) => {
  calls.push({ url: String(url), init });
  // Mirror GitHub's workflow_dispatch validation: required voice input file_id must be non-empty.
  if (String(url).includes("/actions/workflows/telegram-voice-handler.yml/dispatches")) {
    const body = JSON.parse(init.body || "{}");
    const fileId = body && body.inputs && body.inputs.file_id;
    if (!fileId) {
      return new Response(JSON.stringify({ message: "Required input 'file_id' not provided" }), {
        status: 422,
        headers: { "content-type": "application/json" },
      });
    }
  }
  return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
};

const { default: worker } = await import("./cloudflare-worker.js");

// Default owner: 6103310477 (Social HQ -1005664780089; AI SPACE -1005632504727; AI post @as_hakimo -1006031780707).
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

const makeMessage = (fields = {}, messageId = 20) => ({
  update_id: messageId,
  message: {
    message_id: messageId,
    chat: { id: -1005632504727 },
    from: { id: 12345, username: "tester" },
    ...fields,
  },
});

const githubDispatchCalls = (workflowFile) =>
  calls.filter((c) => c.url.includes(`/actions/workflows/${workflowFile}/dispatches`));

const callbackUpdate = {
  update_id: 1,
  callback_query: {
    id: "cb1",
    from: { id: 6103310477, username: "owner" },
    message: { message_id: 10, chat: { id: -1005632504727 }, text: "Job alert" },
    data: "job:apply:0123456789abcdef",
  },
};

// Wrong secret is rejected.
let res = await worker.fetch(makeRequest("wrong-secret", callbackUpdate), env);
assert.equal(res.status, 401);

// Callback query is acknowledged and dispatched via repository_dispatch.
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

// Unauthorized callback user is rejected.
calls.length = 0;
const badUser = structuredClone(callbackUpdate);
badUser.callback_query.from.id = 999;
res = await worker.fetch(makeRequest("mock-secret", badUser), env);
assert.equal(res.status, 403);
assert.ok(!calls.some((c) => c.url.includes("/dispatches")));

// Stale ALLOWED_TELEGRAM_USER_ID neither locks out the hardcoded owner nor grants callback access.
calls.length = 0;
const staleAllowedCallback = structuredClone(callbackUpdate);
staleAllowedCallback.callback_query.from.id = 12345;
staleAllowedCallback.callback_query.message.chat.id = -1005664780089;
res = await worker.fetch(makeRequest("mock-secret", staleAllowedCallback), env);
assert.equal(res.status, 403);
assert.equal((await res.json()).error, "forbidden_user");
assert.ok(!calls.some((c) => c.url.includes("/dispatches")));

// Numeric/string type coercion: string owner id and string chat id still authorize.
calls.length = 0;
const stringOwnerUpdate = structuredClone(callbackUpdate);
stringOwnerUpdate.callback_query.from.id = "6103310477";
stringOwnerUpdate.callback_query.message.chat.id = "-1005664780089";
res = await worker.fetch(makeRequest("mock-secret", stringOwnerUpdate), env);
assert.equal(res.status, 200);
assert.equal((await res.json()).dispatched, true);

// Missing ALLOWED_TELEGRAM_USER_ID defaults to the confirmed owner 6103310477.
calls.length = 0;
const ownerEnv = { ...env, ALLOWED_TELEGRAM_USER_ID: "" };
const ownerUpdate = structuredClone(callbackUpdate);
ownerUpdate.callback_query.from.id = 6103310477;
res = await worker.fetch(makeRequest("mock-secret", ownerUpdate), ownerEnv);
assert.equal(res.status, 200);
assert.ok(calls.some((c) => c.url.includes("/dispatches")));

// Telegram anonymous group admin bot is allowed only in Social HQ (-1005664780089).
calls.length = 0;
const hqAnonymousUpdate = structuredClone(callbackUpdate);
hqAnonymousUpdate.callback_query.from.id = "1087968824";
hqAnonymousUpdate.callback_query.message.chat.id = "-1005664780089";
res = await worker.fetch(makeRequest("mock-secret", hqAnonymousUpdate), ownerEnv);
assert.equal(res.status, 200);
const hqAnonymousBody = await res.json();
assert.equal(hqAnonymousBody.ok, true);
assert.equal(hqAnonymousBody.dispatched, true);
const hqAnonymousDispatch = calls.find((c) => c.url.includes("/repos/real1editor/life-command-automation/dispatches"));
assert.ok(hqAnonymousDispatch);
const hqAnonymousPayload = JSON.parse(hqAnonymousDispatch.init.body);
assert.equal(hqAnonymousPayload.client_payload.telegram.from_id, "1087968824");
assert.equal(hqAnonymousPayload.client_payload.telegram.chat_id, "-1005664780089");

// Anonymous admin bot is rejected in AI SPACE and any other non-HQ chat.
calls.length = 0;
const aiSpaceAnonymousUpdate = structuredClone(callbackUpdate);
aiSpaceAnonymousUpdate.callback_query.from.id = 1087968824;
aiSpaceAnonymousUpdate.callback_query.message.chat.id = -1005632504727;
res = await worker.fetch(makeRequest("mock-secret", aiSpaceAnonymousUpdate), ownerEnv);
assert.equal(res.status, 403);
assert.equal((await res.json()).error, "forbidden_user");
assert.ok(!calls.some((c) => c.url.includes("/dispatches")));
assert.ok(calls.some((c) => c.url.includes("answerCallbackQuery")));

calls.length = 0;
const otherChatAnonymousUpdate = structuredClone(callbackUpdate);
otherChatAnonymousUpdate.callback_query.from.id = 1087968824;
otherChatAnonymousUpdate.callback_query.message.chat.id = -1009999999999;
res = await worker.fetch(makeRequest("mock-secret", otherChatAnonymousUpdate), ownerEnv);
assert.equal(res.status, 403);
assert.equal((await res.json()).error, "forbidden_user");
assert.ok(!calls.some((c) => c.url.includes("/dispatches")));

// Non-owner users remain locked out even inside Social HQ.
calls.length = 0;
const hqNonOwnerUpdate = structuredClone(callbackUpdate);
hqNonOwnerUpdate.callback_query.from.id = 999;
hqNonOwnerUpdate.callback_query.message.chat.id = -1005664780089;
res = await worker.fetch(makeRequest("mock-secret", hqNonOwnerUpdate), ownerEnv);
assert.equal(res.status, 403);
assert.equal((await res.json()).error, "forbidden_user");
assert.ok(!calls.some((c) => c.url.includes("/dispatches")));

// Voice note with file_id -> dispatches telegram-voice-handler.yml with file_id.
calls.length = 0;
res = await worker.fetch(
  makeRequest("mock-secret", makeMessage({ voice: { file_id: "VOICE_FILE_123", duration: 12 } }, 21)),
  env
);
assert.equal(res.status, 200);
let body = await res.json();
assert.equal(body.ok, true);
assert.equal(body.dispatched, true);
assert.equal(body.mode, "voice");
let voiceDispatch = githubDispatchCalls("telegram-voice-handler.yml");
assert.equal(voiceDispatch.length, 1);
let voicePayload = JSON.parse(voiceDispatch[0].init.body);
assert.equal(voicePayload.inputs.file_id, "VOICE_FILE_123");
assert.equal(voicePayload.inputs.duration, "12");
assert.equal(voicePayload.inputs.chat_id, "-1005632504727");
assert.equal(voicePayload.inputs.message_id, "21");
assert.equal(githubDispatchCalls("telegram-text-handler.yml").length, 0);
assert.ok(calls.some((c) => c.url.includes("sendMessage")));

// Telegram audio attachment with file_id is also routed to the voice handler.
calls.length = 0;
res = await worker.fetch(
  makeRequest("mock-secret", makeMessage({ audio: { file_id: "AUDIO_FILE_456", duration: 30 } }, 22)),
  env
);
assert.equal(res.status, 200);
body = await res.json();
assert.equal(body.mode, "voice");
voiceDispatch = githubDispatchCalls("telegram-voice-handler.yml");
assert.equal(voiceDispatch.length, 1);
voicePayload = JSON.parse(voiceDispatch[0].init.body);
assert.equal(voicePayload.inputs.file_id, "AUDIO_FILE_456");

// Voice payload without file_id is rejected locally (no workflow dispatch / no 422).
calls.length = 0;
res = await worker.fetch(
  makeRequest("mock-secret", makeMessage({ voice: { duration: 5 } }, 23)),
  env
);
assert.equal(res.status, 400);
body = await res.json();
assert.equal(body.error, "missing_voice_file_id");
assert.equal(githubDispatchCalls("telegram-voice-handler.yml").length, 0);
assert.ok(calls.some((c) => c.url.includes("sendMessage")));

// Overlong voice notes are rejected locally.
calls.length = 0;
res = await worker.fetch(
  makeRequest("mock-secret", makeMessage({ voice: { file_id: "VOICE_FILE_LONG", duration: 121 } }, 24)),
  env
);
assert.equal(res.status, 400);
body = await res.json();
assert.equal(body.error, "voice_too_long");
assert.equal(calls.filter((c) => c.url.includes("/dispatches")).length, 0);

// Plain text greeting ("hi") is handled in the worker; no GitHub dispatch and no file_id requirement.
calls.length = 0;
res = await worker.fetch(makeRequest("mock-secret", makeMessage({ text: "hi" }, 30)), env);
assert.equal(res.status, 200);
body = await res.json();
assert.equal(body.ok, true);
assert.equal(body.dispatched, false);
assert.equal(body.mode, "text");
assert.equal(body.handled, "greeting");
assert.equal(calls.filter((c) => c.url.includes("/dispatches")).length, 0);
const helpCall = calls.find((c) => c.url.includes("sendMessage"));
assert.ok(helpCall);
assert.match(JSON.parse(helpCall.init.body).text, /voice notes and text commands/i);

// Plain text commands route to the text handler (not the voice workflow, no file_id input).
calls.length = 0;
res = await worker.fetch(makeRequest("mock-secret", makeMessage({ text: "/status" }, 31)), env);
assert.equal(res.status, 200);
body = await res.json();
assert.equal(body.ok, true);
assert.equal(body.dispatched, true);
assert.equal(body.mode, "text");
assert.equal(githubDispatchCalls("telegram-voice-handler.yml").length, 0);
const textDispatch = githubDispatchCalls("telegram-text-handler.yml");
assert.equal(textDispatch.length, 1);
const textPayload = JSON.parse(textDispatch[0].init.body);
assert.deepEqual(textPayload.inputs, {
  chat_id: "-1005632504727",
  message_id: "31",
  text: "/status",
});
assert.ok(!("file_id" in textPayload.inputs));
assert.ok(!JSON.stringify(textPayload).includes("file_id"));

// Empty non-audio messages are ignored without network calls.
calls.length = 0;
res = await worker.fetch(makeRequest("mock-secret", makeMessage({}, 32)), env);
assert.equal(res.status, 200);
body = await res.json();
assert.equal(body.ignored, "empty_message");
assert.equal(calls.length, 0);

// Scheduled cron backup: dispatches morning workflow when no run exists today.
calls.length = 0;
const cronEnv = { ...env, GITHUB_TOKEN: "mock-dispatch-token" };
let cronRes = await worker.scheduled({ scheduledTime: Date.parse("2026-12-20T02:00:00Z") }, cronEnv, {});
assert.equal(cronRes.dispatched, true);
const cronDispatch = calls.find((c) => c.url.includes("/actions/workflows/morning-command.yml/dispatches"));
assert.ok(cronDispatch);
const cronPayload = JSON.parse(cronDispatch.init.body);
assert.equal(cronPayload.inputs.trigger, "cloudflare_cron");
assert.ok(!calls.some((c) => c.url.includes("api.telegram.org")));

// No token: safe no-op (no network calls).
calls.length = 0;
const noTokenEnv = { ...env, GITHUB_PAT: "", GITHUB_TOKEN: "", GH_DISPATCH_TOKEN: "" };
cronRes = await worker.scheduled({ scheduledTime: Date.parse("2026-12-20T02:00:00Z") }, noTokenEnv, {});
assert.equal(cronRes.dispatched, false);
assert.equal(calls.length, 0);

// Callback dispatch uses dispatchToken fallback order (GITHUB_TOKEN, GH_DISPATCH_TOKEN, GITHUB_PAT).
calls.length = 0;
const fallbackTokenEnv = {
  ...env,
  GITHUB_PAT: "",
  GITHUB_TOKEN: "",
  GH_DISPATCH_TOKEN: "mock-gh-dispatch-token",
};
res = await worker.fetch(makeRequest("mock-secret", callbackUpdate), fallbackTokenEnv);
assert.equal(res.status, 200);
body = await res.json();
assert.equal(body.ok, true);
assert.equal(body.dispatched, true);
let callbackDispatch = calls.find((c) => c.url.includes("/repos/real1editor/life-command-automation/dispatches"));
assert.ok(callbackDispatch);
assert.equal(callbackDispatch.init.headers.authorization, "Bearer mock-gh-dispatch-token");

// GITHUB_TOKEN takes precedence over GH_DISPATCH_TOKEN and GITHUB_PAT.
calls.length = 0;
const preferredTokenEnv = {
  ...env,
  GITHUB_PAT: "mock-pat",
  GH_DISPATCH_TOKEN: "mock-gh-dispatch-token",
  GITHUB_TOKEN: "mock-github-token",
};
res = await worker.fetch(makeRequest("mock-secret", callbackUpdate), preferredTokenEnv);
assert.equal(res.status, 200);
body = await res.json();
assert.equal(body.dispatched, true);
callbackDispatch = calls.find((c) => c.url.includes("/repos/real1editor/life-command-automation/dispatches"));
assert.ok(callbackDispatch);
assert.equal(callbackDispatch.init.headers.authorization, "Bearer mock-github-token");

// Missing all dispatch tokens returns a safe reason/status without leaking config details.
calls.length = 0;
res = await worker.fetch(makeRequest("mock-secret", callbackUpdate), noTokenEnv);
assert.equal(res.status, 200);
body = await res.json();
assert.equal(body.ok, false);
assert.equal(body.dispatched, false);
assert.equal(body.error, "dispatch_failed");
assert.equal(body.reason, "missing_github_token");
assert.equal(body.status, null);
assert.ok(!calls.some((c) => c.url.includes("/dispatches")));

// Failed dispatch surfaces status/reason in the response and logs without leaking secrets.
const originalFetch = globalThis.fetch;
const originalLog = console.log;
const capturedLogs = [];
console.log = (...args) => { capturedLogs.push(args.map(String).join(" ")); };
try {
  globalThis.fetch = async (url, init = {}) => {
    if (String(url).includes("/repos/real1editor/life-command-automation/dispatches")) {
      return new Response(JSON.stringify({ message: "Bad credentials for mock-pat" }), {
        status: 401,
        headers: { "content-type": "application/json" },
      });
    }
    return originalFetch(url, init);
  };
  calls.length = 0;
  res = await worker.fetch(makeRequest("mock-secret", callbackUpdate), env);
  assert.equal(res.status, 200);
  body = await res.json();
  assert.equal(body.ok, false);
  assert.equal(body.dispatched, false);
  assert.equal(body.error, "dispatch_failed");
  assert.equal(body.status, 401);
  assert.match(body.reason, /Bad credentials/);
  const serializedResponse = JSON.stringify(body);
  const allLogs = capturedLogs.join("\n");
  assert.ok(!serializedResponse.includes("mock-pat"));
  assert.ok(!allLogs.includes("mock-pat"));
  assert.ok(capturedLogs.some((line) => line.includes("dispatchGithub error") && line.includes("status=401")));
} finally {
  globalThis.fetch = originalFetch;
  console.log = originalLog;
}

console.log("WORKER MOCK TEST OK");
