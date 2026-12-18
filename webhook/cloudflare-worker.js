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

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function isAllowedUser(env, fromId) {
  const allowed = String(env.ALLOWED_TELEGRAM_USER_ID || "").trim();
  if (!allowed) return false;
  return String(fromId) === allowed;
}

async function telegramApi(env, method, payload) {
  const token = env.TELEGRAM_BOT_TOKEN;
  if (!token) throw new Error("TELEGRAM_BOT_TOKEN not configured");
  const res = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { ok: false, raw: text }; }
  if (!res.ok || data.ok === false) {
    console.log("telegram api error", method, res.status, text.slice(0, 500));
  }
  return { ok: res.ok && data.ok !== false, status: res.status, data };
}

async function dispatchGithub(env, callbackPayload) {
  const repo = env.GITHUB_REPO || "real1editor/life-command-automation";
  const pat = env.GITHUB_PAT;
  if (!pat) throw new Error("GITHUB_PAT not configured");
  const eventType = env.GITHUB_EVENT_TYPE || "telegram_callback";
  const url = `${GITHUB_API}/repos/${repo}/dispatches`;
  const body = {
    event_type: eventType,
    client_payload: callbackPayload,
  };
  const res = await fetch(url, {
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
  const text = await res.text();
  if (!res.ok) {
    console.log("github dispatch failed", res.status, text.slice(0, 500));
    throw new Error(`GitHub dispatch failed: ${res.status}`);
  }
  return { ok: true, status: res.status };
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
    "job:apply": "Draft/apply requested.",
    "job:ignore": "Ignored.",
    "social:approve": "Approved for queue.",
    "social:rewrite": "Rewrite requested.",
  };
  return map[`${domain}:${action}`] || "Action received.";
}

export default {
  async fetch(request, env) {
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
      return json({ ok: true, ignored: "not_callback_query" }, 200);
    }

    const from = cq.from || {};
    const fromId = from.id;
    const chatId = cq.message && cq.message.chat && cq.message.chat.id;
    const messageId = cq.message && cq.message.message_id;
    const data = String(cq.data || "");

    // Enforce allowed user
    if (!isAllowedUser(env, fromId)) {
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

    // Answer callback immediately (Telegram expects fast ack)
    await telegramApi(env, "answerCallbackQuery", {
      callback_query_id: cq.id,
      text: statusLine(parsed.domain, parsed.action),
      show_alert: false,
    });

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
      console.log("dispatchGithub error", String(e));
      // We already answered callback; return 200 to avoid Telegram retries storm,
      // but include error for observability in Worker logs/response.
      return json({ ok: false, error: "dispatch_failed" }, 200);
    }

    return json({ ok: true, dispatched: true, domain: parsed.domain, action: parsed.action, id: parsed.id }, 200);
  },
};
