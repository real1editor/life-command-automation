/**
 * Cloudflare Worker: Telegram webhook -> GitHub repository_dispatch (Phase 1)
 *
 * Required env vars (Worker secrets/vars):
 *   TELEGRAM_WEBHOOK_SECRET  - must match secret_token used in setWebhook
 *   TELEGRAM_BOT_TOKEN       - bot token for answerCallbackQuery / editMessage
 *   GITHUB_PAT               - fine-grained PAT with Actions:write (or repo dispatch) on target repo
 *   GITHUB_REPO              - "owner/repo" (default: real1editor/life-command-automation)
 *   ALLOWED_TELEGRAM_USER_ID - numeric Telegram user id allowed to press buttons
 *
 * Optional:
 *   GITHUB_EVENT_TYPE        - default "telegram_callback"
 */

const GITHUB_API = "https://api.github.com";
const OWNER_TELEGRAM_USER_ID = "6103310477";
const DEFAULT_ALLOWED_TELEGRAM_USER_ID = OWNER_TELEGRAM_USER_ID;
const ANONYMOUS_ADMIN_BOT_ID = "1087968824";
const SOCIAL_HQ_CHAT_ID = "-1005664780089";
const AI_SPACE_CHAT_ID = "-1005632504727";
const CALLBACK_DEDUPE_TTL_MS = 10 * 60 * 1000;
const CALLBACK_DEDUPE_MAX = 500;
const processedCallbacks = new Map();

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function normalizeTelegramId(value) {
  if (value === null || value === undefined) return "";
  return String(value).trim();
}

const CHANNEL_PROFILES = new Set([
  "telegram_private", "telegram_public", "linkedin", "threads", "x", "buffer_draft",
]);

function normalizeChannel(channel) {
  const key = String(channel || "").trim().toLowerCase().replace(/\s+/g, "_");
  return CHANNEL_PROFILES.has(key) ? key : "buffer_draft";
}

function formatForChannel(text, channel = "telegram_private") {
  if (text === null || text === undefined) return "";
  const profile = normalizeChannel(channel);
  let s = String(text)
    .replace(/\r\n?/g, "\n")
    .replace(/[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffd]/g, "")
    .replace(/dY[`’'"~^?]{1,4}/g, "")
    .replace(/\\r\\n|\\n|\\r/g, "\n")
    .replace(/\\([\\`*_{}\[\]()#+\-.!>~|])/g, "$1")
    .replace(/^\s*```[^\n]*$/gm, "")
    .replace(/```/g, "")
    .replace(/^\s*(?:[-*_]\s*){3,}$/gm, "")
    .replace(/^(\s{0,3})#{1,6}\s+(.+?)\s*$/gm, "$2")
    .replace(/^\s*>\s?/gm, "")
    .replace(/^(\s*)[*+]\s+/gm, "$1- ")
    .replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, "$1")
    .replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (m, label, url) => (
      label === url || url.includes(label) ? label : `${label} (${url})`
    ))
    .replace(/\*\*\*(.+?)\*\*\*/g, "$1")
    .replace(/\*\*(.+?)\*\*|__(.+?)__/g, (m, a, b) => a || b || "")
    .replace(/~~(.+?)~~/g, "$1")
    .replace(/(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])/g, "$1")
    .replace(/(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])/g, "$1")
    .replace(/`+([^`]+)`+/g, "$1")
    .replace(/\*\*|__|~~|`+/g, "");

  if (profile === "telegram_private" || profile === "telegram_public") {
    s = s.replace(/<\/?[A-Za-z][^>]*>/g, " ").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  }
  return s
    .split("\n")
    .map((line) => line.replace(/[ \t]+/g, " ").trim())
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function isAllowedUser(env, fromId) {
  const allowed = String(
    (env && env.ALLOWED_TELEGRAM_USER_ID) || DEFAULT_ALLOWED_TELEGRAM_USER_ID
  ).trim();
  if (!allowed) return false;
  return normalizeTelegramId(fromId) === allowed;
}

function isAllowedCallbackUser(fromId, chatId) {
  const uid = normalizeTelegramId(fromId);
  const cid = normalizeTelegramId(chatId);
  if (uid === OWNER_TELEGRAM_USER_ID) {
    return cid === AI_SPACE_CHAT_ID || cid === SOCIAL_HQ_CHAT_ID;
  }
  return uid === ANONYMOUS_ADMIN_BOT_ID && cid === SOCIAL_HQ_CHAT_ID;
}

function isAllowedMessageChat(chatId) {
  return normalizeTelegramId(chatId) === AI_SPACE_CHAT_ID;
}

function callbackDedupeKey(update, cq) {
  const callbackId = normalizeTelegramId(cq && cq.id);
  if (!callbackId) return "";
  const updateId = normalizeTelegramId(update && update.update_id);
  return `${updateId}|${callbackId}`;
}

function isDuplicateCallback(key) {
  if (!key) return false;
  const now = Date.now();
  for (const [entryKey, timestamp] of processedCallbacks) {
    if (now - timestamp > CALLBACK_DEDUPE_TTL_MS) {
      processedCallbacks.delete(entryKey);
    }
  }
  return processedCallbacks.has(key);
}

function rememberCallback(key) {
  if (!key) return;
  processedCallbacks.set(key, Date.now());
  while (processedCallbacks.size > CALLBACK_DEDUPE_MAX) {
    const oldest = processedCallbacks.keys().next().value;
    processedCallbacks.delete(oldest);
  }
}

async function telegramApi(env, method, payload) {
  const token = env.TELEGRAM_BOT_TOKEN;
  if (!token) throw new Error("TELEGRAM_BOT_TOKEN not configured");
  const channel = String((payload && payload.chat_id) || "") === SOCIAL_HQ_CHAT_ID
    ? "telegram_public"
    : "telegram_private";
  const outgoing = { ...(payload || {}) };
  for (const field of ["text", "caption"]) {
    if (typeof outgoing[field] === "string") {
      outgoing[field] = formatForChannel(outgoing[field], channel);
    }
  }
  const res = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(outgoing),
  });
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { ok: false, raw: text }; }
  if (!res.ok || data.ok === false) {
    console.log("telegram api error", method, res.status, text.slice(0, 500));
  }
  return { ok: res.ok && data.ok !== false, status: res.status, data };
}

function redactSecrets(value, env, maxLen = 300) {
  let text = String(value == null ? "" : value);
  const secrets = [
    env && env.GITHUB_TOKEN,
    env && env.GH_DISPATCH_TOKEN,
    env && env.GITHUB_PAT,
    env && env.TELEGRAM_BOT_TOKEN,
  ]
    .map((item) => String(item || "").trim())
    .filter(Boolean)
    .sort((a, b) => b.length - a.length);
  for (const secret of new Set(secrets)) {
    text = text.split(secret).join("[redacted]");
  }
  text = text.replace(/Bearer\s+[A-Za-z0-9._~+/-]+=*/gi, "Bearer [redacted]");
  return text.slice(0, maxLen);
}

function githubErrorReason(text, status, env) {
  let raw = "";
  try {
    const parsed = JSON.parse(text);
    if (parsed && typeof parsed.message === "string") raw = parsed.message;
  } catch {}
  if (!raw) raw = String(text || "").trim();
  return redactSecrets(raw || `http_${status}`, env, 200);
}

async function dispatchGithub(env, callbackPayload) {
  const repo = env.GITHUB_REPO || "real1editor/life-command-automation";
  const pat = dispatchToken(env);
  if (!pat) {
    const err = new Error("No GitHub dispatch token configured (GITHUB_TOKEN, GH_DISPATCH_TOKEN, or GITHUB_PAT)");
    err.reason = "missing_github_token";
    err.status = null;
    throw err;
  }
  const eventType = env.GITHUB_EVENT_TYPE || "telegram_callback";
  const url = `${GITHUB_API}/repos/${repo}/dispatches`;
  const body = {
    event_type: eventType,
    client_payload: callbackPayload,
  };
  let res;
  try {
    res = await fetch(url, {
      method: "POST",
      headers: {
        "authorization": `Bearer ${pat}`,
        "accept": "application/vnd.github+json",
        "content-type": "application/json",
        "user-agent": "life-agent-telegram-webhook",
        "x-github-api-version": "2022-11-28",
      },
      body: JSON.stringify(body),
    });
  } catch (e) {
    const reason = redactSecrets((e && e.message) || e || "network_error", env, 200);
    console.log("github dispatch request failed", `status=none`, `reason=${reason}`);
    const err = new Error(`GitHub dispatch request failed: ${reason}`);
    err.reason = reason;
    err.status = null;
    throw err;
  }
  const text = await res.text();
  if (!res.ok) {
    const reason = githubErrorReason(text, res.status, env);
    console.log("github dispatch failed", `status=${res.status}`, `reason=${reason}`);
    const err = new Error(`GitHub dispatch failed: status=${res.status} reason=${reason}`);
    err.reason = reason;
    err.status = res.status;
    throw err;
  }
  return { ok: true, status: res.status };
}

async function dispatchWorkflow(env, workflowFile, inputs, ref = "master") {
  const repo = env.GITHUB_REPO || "real1editor/life-command-automation";
  const pat = env.GITHUB_PAT;
  if (!pat) throw new Error("GITHUB_PAT not configured");
  if (!/^[A-Za-z0-9._-]+\.ya?ml$/.test(String(workflowFile || ""))) {
    throw new Error("invalid workflow file");
  }
  const url = `${GITHUB_API}/repos/${repo}/actions/workflows/${workflowFile}/dispatches`;
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "authorization": `Bearer ${pat}`,
      "accept": "application/vnd.github+json",
      "content-type": "application/json",
      "user-agent": "life-agent-telegram-webhook",
      "x-github-api-version": "2022-11-28",
    },
    body: JSON.stringify({ ref: ref || "master", inputs: inputs || {} }),
  });
  const text = await res.text();
  if (!res.ok) {
    console.log("workflow_dispatch failed", res.status, text.slice(0, 500));
    throw new Error(`workflow_dispatch failed: ${res.status}`);
  }
  return { ok: true, status: res.status };
}

function dispatchToken(env) {
  return String((env && (env.GITHUB_TOKEN || env.GH_DISPATCH_TOKEN || env.GITHUB_PAT)) || "").trim();
}

function eatDateFromMs(ms) {
  const d = new Date(Number(ms || Date.now()) + 3 * 3600 * 1000);
  return d.toISOString().slice(0, 10);
}

async function morningRunAlreadyExists(env, pat, workflowFile, nowMs) {
  const repo = env.GITHUB_REPO || "real1editor/life-command-automation";
  const url = `${GITHUB_API}/repos/${repo}/actions/workflows/${workflowFile}/runs?per_page=10`;
  try {
    const res = await fetch(url, { method: "GET", headers: githubAuthHeaders(pat) });
    if (!res.ok) return false;
    const data = await res.json();
    const runs = Array.isArray(data && data.workflow_runs) ? data.workflow_runs : [];
    const today = eatDateFromMs(nowMs);
    return runs.some((r) => r && r.created_at && eatDateFromMs(Date.parse(r.created_at)) === today);
  } catch (e) {
    console.log("morning run check failed", String(e));
    return false;
  }
}

function githubAuthHeaders(pat) {
  return {
    "authorization": `Bearer ${pat}`,
    "accept": "application/vnd.github+json",
    "content-type": "application/json",
    "user-agent": "life-agent-telegram-webhook",
    "x-github-api-version": "2022-11-28",
  };
}

function parseCallbackData(data) {
  // format: <domain>:<action>:<short_id>
  const parts = String(data || "").split(":");
  if (parts.length !== 3) return null;
  const [domain, action, id] = parts;
  if (!domain || !action || !id) return null;
  if (!/^[a-z]+$/.test(domain) || !/^[a-z0-9_-]+$/.test(action) || !/^[a-f0-9]{6,32}$/.test(id)) return null;
  return { domain, action, id, raw: data };
}

function statusLine(domain, action) {
  const map = {
    "focus:done": "Marked done.",
    "focus:snooze": "Snoozed for 2h.",
    "job:approve": "Draft approved (manual send only).",
    "job:skip": "Skipped.",
    "job:apply": "Draft/apply requested.",
    "job:ignore": "Ignored.",
    "social:approve": "Approved for queue.",
    "social:skip": "Skipped.",
    "social:rewrite": "Rewrite requested.",
  };
  return map[`${domain}:${action}`] || "Action received.";
}

function getAudioAttachment(msg) {
  const candidates = [msg && msg.voice, msg && msg.audio].filter(
    (item) => item && typeof item === "object"
  );
  return candidates.find((item) => item.file_id) || candidates[0] || null;
}

function isGreetingOrHelp(text) {
  const cleaned = String(text || "")
    .trim()
    .toLowerCase()
    .replace(/[!.?]+$/g, "")
    .replace(/^\/+/, "");
  if (!cleaned) return false;
  if (cleaned === "start" || cleaned.startsWith("start@")) return true;
  if (cleaned === "help" || cleaned.startsWith("help@")) return true;
  if (/^(ok|okay|k|thanks|thank you|thx|cheers|got it|noted|ok thanks|okay thanks)$/.test(cleaned)) return true;
  return /^(hi|hello|hey|hiya|yo|salam|salaam|good (morning|afternoon|evening))(\s+there)?$/.test(cleaned);
}

const TEXT_HELP_REPLY =
  "Hi! I can process voice notes and text commands. Send a voice note any time, or type a command like /status. For approvals, tap the buttons on a card.";

async function handleTextMessage(env, msg, chatId, messageId, text) {
  if (isGreetingOrHelp(text)) {
    try {
      await telegramApi(env, "sendMessage", {
        chat_id: chatId,
        text: TEXT_HELP_REPLY,
        reply_to_message_id: msg.message_id,
      });
    } catch (e) { console.log("help reply failed", String(e)); }
    return json({ ok: true, dispatched: false, mode: "text", handled: "greeting" }, 200);
  }

  try {
    await telegramApi(env, "sendMessage", {
      chat_id: chatId,
      text: "✍️ Processing your command...",
      reply_to_message_id: msg.message_id,
    });
  } catch (e) { console.log("ack send failed", String(e)); }

  const inputs = {
    chat_id: chatId,
    message_id: messageId,
    text: text.slice(0, 4000),
  };

  try {
    await dispatchWorkflow(env, "telegram-text-handler.yml", inputs, env.GITHUB_REF || "master");
  } catch (e) {
    console.log("text workflow dispatch failed", String(e));
    try {
      await telegramApi(env, "sendMessage", {
        chat_id: chatId,
        text: "Could not queue the text request. Please try again.",
        reply_to_message_id: msg.message_id,
      });
    } catch (e2) { console.log("text failure notify failed", String(e2)); }
    return json({ ok: false, dispatched: false, mode: "text", error: "dispatch_failed" }, 200);
  }
  return json({ ok: true, dispatched: true, mode: "text" }, 200);
}

async function handleVoiceOrText(env, update) {
  const msg = update && update.message;
  if (!msg || !msg.chat) return json({ ok: true, ignored: "no_message" }, 200);

  const from = msg.from || {};
  if (!isAllowedUser(env, from.id)) {
    try {
      await telegramApi(env, "sendMessage", { chat_id: msg.chat.id, text: "Not authorized." });
    } catch (e) { console.log("unauthorized reply failed", String(e)); }
    return json({ ok: false, error: "forbidden_user" }, 403);
  }

  const chatId = String(msg.chat.id);
  if (!isAllowedMessageChat(chatId)) {
    try {
      await telegramApi(env, "sendMessage", { chat_id: chatId, text: "This chat is not authorized." });
    } catch (e) { console.log("unauthorized chat reply failed", String(e)); }
    return json({ ok: false, error: "forbidden_chat" }, 403);
  }
  const messageId = String(msg.message_id || "");
  const voice = getAudioAttachment(msg);
  const text = String(msg.text || msg.caption || "").trim();
  const isVoice = Boolean(voice && voice.file_id);

  if (voice && !voice.file_id) {
    await telegramApi(env, "sendMessage", {
      chat_id: chatId,
      text: "I received a voice note but no file id. Please resend it.",
      reply_to_message_id: msg.message_id,
    });
    return json({ ok: false, error: "missing_voice_file_id" }, 400);
  }

  if (!isVoice && !text) return json({ ok: true, ignored: "empty_message" }, 200);

  if (!isVoice) {
    return await handleTextMessage(env, msg, chatId, messageId, text);
  }

  const duration = Number(voice && voice.duration ? voice.duration : 0);
  if (duration > 120) {
    await telegramApi(env, "sendMessage", {
      chat_id: chatId,
      text: "Voice note is longer than 120 seconds. Please send a shorter note.",
      reply_to_message_id: msg.message_id,
    });
    return json({ ok: false, error: "voice_too_long", duration }, 400);
  }

  try {
    await telegramApi(env, "sendMessage", {
      chat_id: chatId,
      text: "🎙️ Processing your voice note...",
      reply_to_message_id: msg.message_id,
    });
  } catch (e) { console.log("ack send failed", String(e)); }

  const inputs = {
    chat_id: chatId,
    message_id: messageId,
    file_id: String(voice.file_id),
    duration: String(duration),
    mime_type: String(voice.mime_type || ""),
    text: text.slice(0, 4000),
  };

  try {
    await dispatchWorkflow(env, "telegram-voice-handler.yml", inputs, env.GITHUB_REF || "master");
  } catch (e) {
    console.log("voice workflow dispatch failed", String(e));
    try {
      await telegramApi(env, "sendMessage", {
        chat_id: chatId,
        text: "Could not queue the voice request. Please try again.",
        reply_to_message_id: msg.message_id,
      });
    } catch (e2) { console.log("voice failure notify failed", String(e2)); }
    return json({ ok: false, dispatched: false, mode: "voice", error: "dispatch_failed" }, 200);
  }
  return json({ ok: true, dispatched: true, mode: "voice" }, 200);
}

async function handleMorningCron(env, event) {
  const nowMs = (event && event.scheduledTime) || Date.now();
  const workflowFile = String((env && env.MORNING_WORKFLOW_FILE) || "morning-command.yml").trim();
  if (!/^[A-Za-z0-9._-]+\.ya?ml$/.test(workflowFile)) {
    return { dispatched: false, reason: "invalid_workflow" };
  }
  const pat = dispatchToken(env);
  if (!pat) {
    console.log("morning cron: no GITHUB_TOKEN/GH_DISPATCH_TOKEN/GITHUB_PAT configured; skipping dispatch");
    return { dispatched: false, reason: "no_token" };
  }
  if (await morningRunAlreadyExists(env, pat, workflowFile, nowMs)) {
    console.log("morning cron: workflow already ran today (EAT); skipping dispatch");
    return { dispatched: false, reason: "already_ran_today" };
  }
  const repo = (env && env.GITHUB_REPO) || "real1editor/life-command-automation";
  const ref = (env && env.GITHUB_REF) || "master";
  const url = `${GITHUB_API}/repos/${repo}/actions/workflows/${workflowFile}/dispatches`;
  const res = await fetch(url, {
    method: "POST",
    headers: githubAuthHeaders(pat),
    body: JSON.stringify({ ref, inputs: { trigger: "cloudflare_cron" } }),
  });
  if (!res.ok) {
    const text = await res.text();
    console.log("morning workflow dispatch failed", res.status, text.slice(0, 300));
    return { dispatched: false, reason: "dispatch_failed", status: res.status };
  }
  console.log("morning cron: dispatched", workflowFile, "on", ref);
  return { dispatched: true, status: res.status, workflow: workflowFile };
}

export default {
  async scheduled(event, env, ctx) {
    try {
      return await handleMorningCron(env, event);
    } catch (e) {
      console.log("morning cron fatal", String(e));
      return { dispatched: false, reason: "worker_error" };
    }
  },

  async fetch(request, env) {
    try {
    if (request.method !== "POST") {
      return json({ ok: true, message: "telegram callback worker alive" }, 200);
    }

    // Verify Telegram secret token header
    const secret = String(env.TELEGRAM_WEBHOOK_SECRET || "");
    const got = request.headers.get("x-telegram-bot-api-secret-token") || "";
    if (!secret || got !== secret) {
      return json({ ok: false, error: "unauthorized" }, 401);
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return json({ ok: false, error: "invalid json" }, 400);
    }

    // Only handle callback_query updates (inline button presses)
    const cq = update && update.callback_query;
    if (!cq) {
      return await handleVoiceOrText(env, update);
    }

    const from = cq.from || {};
    const fromId = from.id;
    const chatId = cq.message && cq.message.chat && cq.message.chat.id;
    const messageId = cq.message && cq.message.message_id;
    const data = String(cq.data || "");

    // Enforce callback owner (hardcoded, independent of ALLOWED_TELEGRAM_USER_ID);
    // Telegram's anonymous group admin bot is allowed only inside Social HQ.
    if (!isAllowedCallbackUser(fromId, chatId)) {
      try {
        await telegramApi(env, "answerCallbackQuery", {
          callback_query_id: cq.id,
          text: "Not authorized.",
          show_alert: true,
        });
      } catch (e) { console.log("answerCallbackQuery unauthorized failed", String(e)); }
      return json({ ok: false, error: "forbidden_user" }, 403);
    }

    const parsed = parseCallbackData(data);
    if (!parsed) {
      await telegramApi(env, "answerCallbackQuery", {
        callback_query_id: cq.id,
        text: "Invalid action.",
        show_alert: true,
      });
      return json({ ok: false, error: "invalid_callback_data" }, 400);
    }

    const dedupeKey = callbackDedupeKey(update, cq);
    if (isDuplicateCallback(dedupeKey)) {
      console.log("duplicate callback ignored", dedupeKey);
      return json({
        ok: true,
        dispatched: false,
        duplicate: true,
        domain: parsed.domain,
        action: parsed.action,
        id: parsed.id,
      }, 200);
    }

    // Answer callback immediately (Telegram expects fast ack)
    try {
      await telegramApi(env, "answerCallbackQuery", {
        callback_query_id: cq.id,
        text: statusLine(parsed.domain, parsed.action),
        show_alert: false,
      });
    } catch (e) { console.log("answerCallbackQuery failed", String(e)); }

    // Optional: update message to reflect the chosen action (best-effort)
    if (chatId && messageId) {
      const original = (cq.message && (cq.message.text || cq.message.caption)) || "";
      const stamp = statusLine(parsed.domain, parsed.action);
      const suffix = `\n\n[Action] ${stamp}`;
      const nextText = original.includes("[Action]") ? original : (original + suffix).slice(0, 4000);
      try {
        // Remove buttons to prevent double-press confusion; handler is also idempotent.
        await telegramApi(env, "editMessageReplyMarkup", {
          chat_id: chatId,
          message_id: messageId,
          reply_markup: { inline_keyboard: [] },
        });
      } catch (e) { console.log("editMessageReplyMarkup failed", String(e)); }
      try {
        if (cq.message.text) {
          await telegramApi(env, "editMessageText", { chat_id: chatId, message_id: messageId, text: nextText });
        } else if (cq.message.caption) {
          await telegramApi(env, "editMessageCaption", { chat_id: chatId, message_id: messageId, caption: nextText });
        }
      } catch (e) { console.log("editMessage text/caption failed", String(e)); }
    }

    // Dispatch to GitHub Actions (repository_dispatch)
    const clientPayload = {
      domain: parsed.domain,
      action: parsed.action,
      id: parsed.id,
      callback_data: parsed.raw,
      telegram: {
        update_id: update.update_id,
        callback_query_id: cq.id,
        from_id: fromId,
        from_username: from.username || null,
        chat_id: chatId,
        message_id: messageId,
        message_date: cq.message && cq.message.date || null,
      },
      received_at: new Date().toISOString(),
    };

    try {
      await dispatchGithub(env, clientPayload);
    } catch (e) {
      const failureStatus = e && e.status != null ? e.status : null;
      const failureReason = redactSecrets(
        (e && (e.reason || e.message)) || "unknown_error",
        env,
        200
      );
      console.log(
        "dispatchGithub error",
        `status=${failureStatus === null ? "none" : failureStatus}`,
        `reason=${failureReason}`
      );
      try {
        await telegramApi(env, "sendMessage", {
          chat_id: chatId,
          text: "Action was tapped, but queueing failed. Please tap again.",
        });
      } catch (e2) { console.log("dispatch failure notify failed", String(e2)); }
      return json({
        ok: false,
        dispatched: false,
        error: "dispatch_failed",
        reason: failureReason,
        status: failureStatus,
      }, 200);
    }

    rememberCallback(dedupeKey);
    return json({ ok: true, dispatched: true, domain: parsed.domain, action: parsed.action, id: parsed.id }, 200);
    } catch (e) {
      console.log("worker fatal", String(e));
      return json({ ok: false, error: "worker_error" }, 200);
    }
  },
};
