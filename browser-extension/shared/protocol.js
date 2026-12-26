// Wire protocol v1: MUST mirror app/ipc/protocol.py and docs/PROTOCOL.md.
//
// The extension is the client side of a local-only WebSocket. Everything here
// is deliberately defensive: malformed agent messages must never throw in the
// service worker, and unknown message types must be ignored rather than
// crashing (the agent may add messages in later versions).

export const PROTOCOL_VERSION = "1.0.0";
export const EXTENSION_VERSION = "1.8.11";

export const HEARTBEAT_INTERVAL_MS = 5000;
export const RECONNECT_MIN_MS = 1000;
export const RECONNECT_MAX_MS = 30000;
export const HELLO_TIMEOUT_MS = 5000;

//: The agent rejects a longer icon payload; stay well under it.
export const FAVICON_MAX_CHARS = 24000;

export const DEFAULT_PORT = 17846;
export const DEFAULT_HOST = "127.0.0.1";

export const INBOUND_TYPES = {
  WELCOME: "WELCOME",
  BLOCK_DECISION: "BLOCK_DECISION",
  RULE_UPDATE: "RULE_UPDATE",
  STUDY_STATE: "STUDY_STATE",
  PING: "PING",
  ERROR: "ERROR",
};

export const BLOCK_REASONS = {
  // A study sitting's website list: not a usage rule, and the popup says so.
  STUDY_SESSION: "STUDY_SESSION",
  DAILY_LIMIT_REACHED: "DAILY_LIMIT_REACHED",
  SESSION_LIMIT_REACHED: "SESSION_LIMIT_REACHED",
  SCHEDULE_BLOCKED: "SCHEDULE_BLOCKED",
  MANUAL: "MANUAL",
  UNBLOCKED: "UNBLOCKED",
};

export function nowMs() {
  return Date.now();
}

export function buildHello({ browser, browserId, token }) {
  return {
    type: "HELLO",
    browser,
    browser_id: browserId,
    version: EXTENSION_VERSION,
    token,
    timestamp: nowMs(),
  };
}

export function buildTabActivity({
  browser,
  browserId,
  tabId,
  domain,
  active,
  windowFocused,
  audible,
  favicon,
}) {
  const icon = typeof favicon === "string" && favicon.length <= FAVICON_MAX_CHARS
    ? favicon
    : "";
  return {
    type: "TAB_ACTIVITY",
    browser,
    browser_id: browserId,
    tab_id: tabId,
    domain: domain || "",
    active: Boolean(active),
    window_focused: Boolean(windowFocused),
    audible: Boolean(audible),
    // Optional and additive: older agents ignore it. An inline data: URL for
    // the page's own icon, so the app can draw the real target instead of a
    // letter. Empty when the browser has no icon for the page.
    favicon: icon,
    timestamp: nowMs(),
  };
}

/**
 * Chrome's own cached favicon for a page, served from the extension origin by
 * the `favicon` permission. Nothing is fetched from the network: the browser
 * hands over the icon it already has for that page.
 */
export function faviconUrl(extensionBase, pageUrl, size = 32) {
  if (typeof extensionBase !== "string" || !extensionBase) return "";
  if (typeof pageUrl !== "string" || !pageUrl) return "";
  const separator = extensionBase.includes("?") ? "&" : "?";
  return `${extensionBase}${separator}pageUrl=${encodeURIComponent(pageUrl)}` +
    `&size=${Number(size) || 32}`;
}

/** Label raw image bytes as a data: URL the agent accepts, or "" if unknown. */
export function imageDataUrl(bytes, encode) {
  if (!bytes || typeof bytes.length !== "number" || bytes.length === 0) return "";
  let mime = "";
  if (bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47) {
    mime = "image/png";
  } else if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    mime = "image/jpeg";
  } else if (bytes[0] === 0x00 && bytes[1] === 0x00 &&
             (bytes[2] === 0x01 || bytes[2] === 0x02) && bytes[3] === 0x00) {
    mime = "image/x-icon";
  } else {
    return "";
  }
  const dataUrl = `data:${mime};base64,${encode(bytes)}`;
  return dataUrl.length <= FAVICON_MAX_CHARS ? dataUrl : "";
}

export function buildHeartbeat({ browser, browserId }) {
  return { type: "HEARTBEAT", browser, browser_id: browserId, timestamp: nowMs() };
}

export function buildBlockQuery({ browser, browserId, domain }) {
  return { type: "BLOCK_QUERY", browser, browser_id: browserId, domain, timestamp: nowMs() };
}

export function buildPong({ browserId }) {
  return { type: "PONG", browser_id: browserId, timestamp: nowMs() };
}

/** Parse an agent message; returns null for anything unusable. */
export function parseAgentMessage(raw) {
  if (typeof raw !== "string" || raw.length > 64 * 1024) return null;
  let message;
  try {
    message = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!message || typeof message !== "object" || typeof message.type !== "string") return null;
  return message;
}

/**
 * Normalize a STUDY_STATE message into what the worker enforces.
 *
 * The allow-list is a list of hosts. An empty list with `active: true` means
 * "this sitting restricts applications but not websites", which must NOT block
 * the web: that is the behaviour of every sitting stored before this existed.
 */
export function parseStudyState(message) {
  if (!message || message.type !== "STUDY_STATE") return null;
  const active = message.active === true;
  const domains = (list) => (Array.isArray(list) ? list : [])
    .filter((item) => typeof item === "string" && item.trim())
    .map((item) => item.trim().toLowerCase());
  // The policy is explicit when the agent sends it, and it is never inferred
  // from an empty list: an empty allow-list under "allowlist" means no site is
  // allowed, which is not the same as "open". An older agent sends only
  // website_mode, and its two states map onto the two restrictive policies.
  const policy = ["block_all", "allowlist", "open"].includes(message.website_policy)
    ? message.website_policy
    : message.website_mode === "unrestricted" ? "open"
    : message.website_mode === "allowlist" ? "allowlist"
    : "block_all";
  return {
    active,
    subject: typeof message.subject === "string" ? message.subject : "",
    allowed: domains(message.allowed_domains),
    counted: domains(message.counted_domains),
    websitePolicy: policy,
    onBreak: message.on_break === true,
    paused: message.paused === true,
    remainingSeconds:
      typeof message.remaining_seconds === "number" ? message.remaining_seconds : null,
  };
}

/** Normalize `website_rules` from WELCOME/RULE_UPDATE into a Map by domain. */
export function parseRules(websiteRules) {
  const rules = new Map();
  if (!Array.isArray(websiteRules)) return rules;
  for (const entry of websiteRules) {
    if (!entry || typeof entry.domain !== "string" || !entry.domain) continue;
    rules.set(entry.domain, {
      domain: entry.domain,
      blocked: entry.blocked === true,
      remainingSeconds:
        typeof entry.remaining_seconds === "number" ? entry.remaining_seconds : null,
      usedSeconds: typeof entry.used_seconds === "number" ? entry.used_seconds : null,
      limitSeconds: typeof entry.limit_seconds === "number" ? entry.limit_seconds : null,
      // The rolling seven-day window (additive v1 fields; null when the rule
      // has no weekly limit, or when an older agent does not send them).
      weeklyRemainingSeconds: typeof entry.weekly_remaining_seconds === "number"
        ? entry.weekly_remaining_seconds : null,
      weeklyUsedSeconds: typeof entry.weekly_used_seconds === "number"
        ? entry.weekly_used_seconds : null,
      weeklyLimitSeconds: typeof entry.weekly_limit_seconds === "number"
        ? entry.weekly_limit_seconds : null,
      schedule: entry.schedule ?? null,
      reason: typeof entry.reason === "string" ? entry.reason : "UNBLOCKED",
    });
  }
  return rules;
}

export function isBrowserName(value) {
  return value === "chrome" || value === "edge" || value === "firefox";
}

/** Detect which Chromium-family browser we are running in. */
export function detectBrowserName() {
  const ua = (globalThis.navigator && globalThis.navigator.userAgent) || "";
  if (ua.includes("Edg/")) return "edge";
  return "chrome";
}
