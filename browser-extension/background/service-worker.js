// Time Manager Companion: MV3 service worker.
//
// Responsibilities:
//   1. keep one authenticated WebSocket to ws://127.0.0.1:<port>/ alive,
//   2. report the *active* tab's domain + focus state on every change,
//   3. enforce the agent's BLOCK_DECISION answers inside pages,
//   4. never lie: if the agent is unreachable, nothing is counted.
//
// MV3 lifetime note: a service worker is normally evicted after ~30 s idle.
// Since Chrome 116 (our minimum) activity on a WebSocket resets that timer, so
// the 5 s HEARTBEAT below also serves as the keep-alive. If the worker is
// evicted anyway (sleep, extension reload), the agent stops counting website
// time after 15 s: failing closed, never inventing usage, until we reconnect
// on the next tab event, alarm or browser restart.

import {
  HEARTBEAT_INTERVAL_MS,
  HELLO_TIMEOUT_MS,
  RECONNECT_MAX_MS,
  RECONNECT_MIN_MS,
  buildBlockQuery,
  buildHeartbeat,
  buildHello,
  buildPong,
  buildTabActivity,
  detectBrowserName,
  faviconUrl,
  imageDataUrl,
  parseAgentMessage,
  parseRules,
  parseStudyState,
} from "../shared/protocol.js";
import { getSettings, markConnected, saveSettings, socketUrl } from "../shared/settings.js";
import { domainFromUrl, domainMatches } from "../shared/normalize.js";

const RECONNECT_ALARM = "tm-reconnect";
const STATE_ALARM = "tm-state-refresh";

/** In-memory session state (rebuilt on every worker start). */
const state = {
  socket: null,
  attempt: 0, // increments per connection attempt; stale handlers check it
  status: "disconnected", // disconnected | connecting | connected | error
  lastError: "",
  agentVersion: "",
  //: The app's appearance ("airy" | "navy" | "fluent"), sent in WELCOME so the
  //: popup matches the desktop window. "" = the agent did not say.
  theme: "",
  enabled: true,
  rules: new Map(), // domain -> rule payload
  //: The study sitting's website allow-list (see parseStudyState). null when no
  //: sitting is running, which is the same as "no restriction".
  study: null,
  decisions: new Map(), // domain -> {blocked, reason, message, reset_at}
  tabId: null,
  tabDomain: "",
  tabActive: false,
  windowFocused: true,
  reconnectDelay: RECONNECT_MIN_MS,
  heartbeatTimer: null,
  helloDeadline: null,
  browserId: "",
  port: 0,
  lastActivitySent: 0,
  sentCount: 0,
  receivedCount: 0,
  icons: new Map(), // domain -> { dataUrl, at }: the page's own favicon
};

// --------------------------------------------------------------------- logging
function log(...args) {
  console.debug("[time-manager]", ...args);
}

// Agent ERROR codes are protocol values, not sentences. The popup, the options
// page and the badge show these instead, so a wrong token never reads as
// "agent not reachable".
const AGENT_ERROR_TEXT = {
  AUTH_FAILED: "The agent answered and rejected the pairing token. Copy the " +
    "current token from Time Manager (Settings, Browser extension) and paste it " +
    "here. If the token is current, check the port too: a Time Manager on a " +
    "different port than the one above has a different token.",
  BAD_MESSAGE: "The agent could not read a message from this extension. " +
    "Reconnecting usually fixes it.",
  RATE_LIMITED: "The agent is throttling this browser; it reconnects on its own.",
  SERVER_ERROR: "The agent reported an internal error.",
};

function describeAgentError(message) {
  const code = String(message.code || "");
  const detail = String(message.message || "").trim();
  const known = AGENT_ERROR_TEXT[code];
  if (known) return known;
  return detail || "The agent reported an error.";
}

// ------------------------------------------------------------------ connection
async function ensureConnected(force = false) {
  const settings = await getSettings();
  state.browserId = settings.browserId;
  state.port = settings.port;
  state.enabled = settings.enabled !== false;

  if (!settings.enabled) {
    state.status = "disabled";
    closeSocket();
    return;
  }
  if (!settings.token) {
    state.status = "error";
    state.lastError = "No agent token configured. Open the extension options.";
    return;
  }
  if (state.socket && (state.socket.readyState === WebSocket.OPEN ||
                       state.socket.readyState === WebSocket.CONNECTING) && !force) {
    return;
  }
  // A forced reconnect that arrives while an attempt is already opening is the
  // same request: collapse it. Save & test used to fire two (the settings
  // change and an explicit RECONNECT), and the second closed the first.
  if (force && state.socket && state.socket.readyState === WebSocket.CONNECTING) {
    return;
  }
  closeSocket();
  // A retry does not erase a reason the agent itself gave us (a rejected
  // token): the popup and the options page keep showing it until a connection
  // succeeds (WELCOME clears it), so a bad token stops looking like a closed
  // app. A transport failure resets the status in its own handler.
  if (state.status !== "error") state.status = "connecting";
  const attempt = ++state.attempt;
  let socket;
  try {
    socket = new WebSocket(socketUrl(settings));
  } catch (error) {
    state.status = "error";
    state.lastError = String(error);
    scheduleReconnect();
    return;
  }
  state.socket = socket;

  socket.addEventListener("open", () => {
    log("socket open; sending HELLO");
    socket.send(JSON.stringify(buildHello({
      browser: detectBrowserName(),
      browserId: settings.browserId,
      token: settings.token,
    })));
    // If the agent does not answer HELLO in time, treat it as a failed link.
    state.helloDeadline = setTimeout(() => {
      if (state.status !== "connected") {
        state.status = "error";
        state.lastError = "Agent did not reply to HELLO (wrong token or wrong port?).";
        socket.close();
      }
    }, HELLO_TIMEOUT_MS);
  });

  socket.addEventListener("message", (event) => {
    state.receivedCount += 1;
    handleAgentMessage(event.data);
  });

  socket.addEventListener("close", (event) => {
    // A newer attempt owns the state now: this socket is the one it replaced,
    // and nulling the live socket here is what orphaned it before.
    if (attempt !== state.attempt) return;
    stopHeartbeat();
    clearTimeout(state.helloDeadline);
    if (state.status === "connected") log("socket closed", event.code, event.reason);
    if (state.status !== "error") state.status = "disconnected";
    state.socket = null;
    scheduleReconnect();
  });

  socket.addEventListener("error", () => {
    if (attempt !== state.attempt) return;
    // A transport failure is not an answer from the agent: it replaces any
    // earlier reason and reads as "not reachable", never as a rejected token.
    state.status = "disconnected";
    state.lastError = "WebSocket error (is the agent running?)";
  });
}

function closeSocket() {
  stopHeartbeat();
  if (state.socket) {
    try {
      state.socket.close();
    } catch {
      /* already gone */
    }
  }
  state.socket = null;
}

function scheduleReconnect() {
  const delay = Math.min(state.reconnectDelay, RECONNECT_MAX_MS);
  state.reconnectDelay = Math.min(state.reconnectDelay * 2, RECONNECT_MAX_MS);
  // setTimeout keeps working while the worker lives; the alarm is the safety
  // net if the worker is evicted before it fires.
  setTimeout(() => ensureConnected(), delay);
  chrome.alarms.create(RECONNECT_ALARM, { delayInMinutes: 1 });
}

// ------------------------------------------------------------------ heartbeat
function startHeartbeat() {
  stopHeartbeat();
  state.heartbeatTimer = setInterval(() => {
    send(buildHeartbeat({ browser: detectBrowserName(), browserId: state.browserId }));
  }, HEARTBEAT_INTERVAL_MS);
}

function stopHeartbeat() {
  if (state.heartbeatTimer) clearInterval(state.heartbeatTimer);
  state.heartbeatTimer = null;
}

// ------------------------------------------------------------------ sending
function send(payload) {
  if (!state.socket || state.socket.readyState !== WebSocket.OPEN) return false;
  try {
    state.socket.send(JSON.stringify(payload));
    state.sentCount += 1;
    return true;
  } catch (error) {
    log("send failed", error);
    return false;
  }
}

// ------------------------------------------------------- agent -> extension
function handleAgentMessage(raw) {
  const message = parseAgentMessage(raw);
  if (!message) return;
  switch (message.type) {
    case "WELCOME":
      state.status = "connected";
      state.lastError = "";
      state.agentVersion = String(message.agent_version || "");
      state.theme = typeof message.theme === "string" ? message.theme : "";
      state.reconnectDelay = RECONNECT_MIN_MS;
      state.rules = parseRules(message.website_rules);
      state.study = null; // the agent re-sends it on the next tick
      markConnected();
      clearTimeout(state.helloDeadline);
      startHeartbeat();
      broadcastBadge();
      pushDecisionsToTabs();
      reportTabState({ urgent: true }); // announce where we are right now
      break;
    case "RULE_UPDATE":
      state.rules = parseRules(message.website_rules);
      pushDecisionsToTabs();
      break;
    case "STUDY_STATE":
      state.study = parseStudyState(message);
      // The subject and the remaining time change the popup's own line, so the
      // tabs and the badge both get the new answer at once.
      pushDecisionsToTabs();
      broadcastBadge();
      break;
    case "BLOCK_DECISION":
      applyDecision(message);
      break;
    case "PING":
      send(buildPong({ browserId: state.browserId }));
      break;
    case "ERROR":
      // Keep the reason and the status: the close that follows this must not
      // turn a rejected token into "not reachable".
      state.lastError = describeAgentError(message);
      if (message.code === "AUTH_FAILED") {
        state.status = "error";
        closeSocket(); // do not hammer the agent with a bad token
      }
      break;
    default:
      log("ignoring unknown agent message", message.type);
  }
}

function applyDecision(message) {
  if (typeof message.domain !== "string" || !message.domain) return;
  const decision = {
    domain: message.domain,
    blocked: message.blocked === true,
    reason: String(message.reason || "UNBLOCKED"),
    message: String(message.message || ""),
    resetAt: String(message.reset_at || ""),
  };
  state.decisions.set(decision.domain, decision);
  const rule = state.rules.get(decision.domain);
  if (rule) rule.blocked = decision.blocked;
  chrome.tabs.query({}, (tabs) => {
    for (const tab of tabs) {
      if (!tab.id || !tab.url) continue;
      const domain = domainFromUrl(tab.url);
      if (!domain || !domainMatches(decision.domain, domain)) continue;
      chrome.tabs.sendMessage(tab.id, { type: "DECISION", decision }).catch(() => {});
    }
  });
  broadcastBadge();
}

function pushDecisionsToTabs() {
  chrome.tabs.query({}, (tabs) => {
    for (const tab of tabs) {
      if (!tab.id || !tab.url) continue;
      const domain = domainFromUrl(tab.url);
      if (!domain) continue;
      const decision = decisionFor(domain);
      chrome.tabs.sendMessage(tab.id, { type: "DECISION", decision }).catch(() => {});
    }
  });
  broadcastBadge();
}

/**
 * The study sitting's answer for this domain, or null when it has none.
 *
 * While a sitting runs with a website list, the list is the whole answer: a
 * site on it is allowed even if a usage rule would have blocked it, and a site
 * off it is blocked even if no rule mentions it. A break releases the list for
 * its length, exactly as the desktop releases the applications, and a sitting
 * with no website list says nothing at all.
 */
function studyDecisionFor(domain) {
  const study = state.study;
  if (!study || !study.active) return null;
  if (study.onBreak) return null;
  // "open" means study mode adds no website restriction of its own; an
  // ordinary site rule still applies, which is why this returns null rather
  // than an allow.
  if (study.websitePolicy === "open") return null;
  // "block_all": every site is outside the list. "allowlist": only the listed
  // hosts are inside it (an empty list allows nothing).
  if (study.websitePolicy === "allowlist"
      && study.allowed.some((host) => domainMatches(host, domain))) return null;
  return {
    domain,
    blocked: true,
    reason: "STUDY_SESSION",
    message: study.subject ? `Study: ${study.subject}` : "Study session",
    resetAt: "",
    study: true,
  };
}

/** Best answer we can give a page right now (cached rules, never blocking). */
function decisionFor(domain) {
  if (!domain) return { domain: "", blocked: false, reason: "UNBLOCKED", message: "", resetAt: "" };
  const study = studyDecisionFor(domain);
  if (study) return study;
  const cached = state.decisions.get(domain);
  if (cached) return cached;
  for (const [ruleDomain, rule] of state.rules) {
    if (domainMatches(ruleDomain, domain)) {
      return {
        domain: ruleDomain,
        blocked: rule.blocked === true,
        reason: rule.reason || (rule.blocked ? "DAILY_LIMIT_REACHED" : "UNBLOCKED"),
        message: "",
        resetAt: "",
      };
    }
  }
  return { domain, blocked: false, reason: "UNBLOCKED", message: "", resetAt: "" };
}

// -------------------------------------------------------------------- favicons
// The rule rows in the app draw the real target instead of a letter. The icon
// is the one Chrome already holds for the page: the `favicon` permission serves
// it from the extension's own origin, so this reads a local cache, not a site.
// Nothing here contacts a server, and the payload is only ever an inline image.
const FAVICON_SIZE = 32;
const FAVICON_TIMEOUT_MS = 1000;
const FAVICON_RETRY_MS = 10 * 60 * 1000;

function encodeBase64(bytes) {
  let binary = "";
  const chunk = 0x8000; // btoa takes a string; 32k at a time keeps it cheap
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

async function readFavicon(pageUrl) {
  const base = chrome.runtime.getURL("/_favicon/");
  const endpoint = faviconUrl(base, pageUrl, FAVICON_SIZE);
  if (!endpoint) return "";
  const response = await fetch(endpoint);
  if (!response || response.ok === false) return "";
  const buffer = await response.arrayBuffer();
  return imageDataUrl(new Uint8Array(buffer || new ArrayBuffer(0)), encodeBase64);
}

/** The page's icon as a data: URL, or "" when the browser has none for it. */
async function faviconFor(pageUrl, domain) {
  if (!pageUrl || !domain) return "";
  const cached = state.icons.get(domain);
  const now = Date.now();
  if (cached && (cached.dataUrl || now - cached.at < FAVICON_RETRY_MS)) {
    return cached.dataUrl;
  }
  let dataUrl = "";
  try {
    dataUrl = await Promise.race([
      readFavicon(pageUrl),
      new Promise((resolve) => setTimeout(() => resolve(""), FAVICON_TIMEOUT_MS)),
    ]);
  } catch {
    dataUrl = ""; // no icon permission, no cache entry, unreadable image
  }
  state.icons.set(domain, { dataUrl: typeof dataUrl === "string" ? dataUrl : "", at: now });
  return state.icons.get(domain).dataUrl;
}

// ------------------------------------------------------------ tab reporting
async function reportTabState({ urgent = false } = {}) {
  const browser = detectBrowserName();
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const windows = await chrome.windows.getLastFocused().catch(() => null);
  const windowFocused = windows ? windows.focused !== false : true;

  if (!tab) {
    state.tabId = null;
    state.tabDomain = "";
    state.tabActive = false;
    send(buildTabActivity({
      browser, browserId: state.browserId, tabId: -1, domain: "",
      active: false, windowFocused, audible: false, favicon: "",
    }));
    return;
  }

  const fullUrl = tab.url || tab.pendingUrl || "";
  const domain = domainFromUrl(fullUrl);
  state.tabId = tab.id ?? null;
  state.tabDomain = domain;
  state.tabActive = tab.active !== false;
  state.windowFocused = windowFocused;
  state.lastActivitySent = Date.now();

  const favicon = await faviconFor(fullUrl, domain);
  send(buildTabActivity({
    browser,
    browserId: state.browserId,
    tabId: typeof tab.id === "number" && tab.id >= 0 ? tab.id : 0,
    domain,
    active: state.tabActive,
    windowFocused,
    audible: tab.audible === true,
    favicon,
  }));
  if (urgent) {
    const decision = decisionFor(domain);
    if (decision.blocked) {
      chrome.tabs.sendMessage(tab.id, { type: "DECISION", decision }).catch(() => {});
    }
  }
  broadcastBadge();
}

function broadcastBadge() {
  const blockedHere = state.tabDomain && decisionFor(state.tabDomain).blocked;
  const text = state.status === "connected" ? (blockedHere ? "⛔" : "") : "!";
  try {
    chrome.action.setBadgeText({ text });
    chrome.action.setBadgeBackgroundColor({ color: blockedHere ? "#c0392b" : "#888888" });
    chrome.action.setTitle({
      title: state.status === "connected"
        ? `Time Manager: connected to the agent (v${state.agentVersion})`
        : `Time Manager: ${state.status} (${state.lastError || "agent not reachable"})`,
    });
  } catch {
    /* action API unavailable in some contexts */
  }
}

// ------------------------------------------------------------------ listeners
chrome.runtime.onInstalled.addListener((details) => {
  chrome.alarms.create(STATE_ALARM, { periodInMinutes: 1 });
  ensureConnected(true);
  // Fresh install (not an update/reload): open the guide once. It is a local
  // page inside the extension: no network, nothing fetched, and it tells the
  // user the one thing that is not obvious: the desktop app must be running
  // and the pairing token pasted before any website rule does anything.
  if (details && details.reason === "install") {
    chrome.tabs.create({ url: chrome.runtime.getURL("guide/guide.html") });
  }
});

chrome.runtime.onStartup.addListener(() => {
  ensureConnected(true);
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === RECONNECT_ALARM || alarm.name === STATE_ALARM) {
    if (!state.socket || state.socket.readyState > WebSocket.OPEN) ensureConnected();
  }
});

chrome.tabs.onActivated.addListener(() => reportTabState());
chrome.tabs.onRemoved.addListener(() => reportTabState());
chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (!changeInfo.url && changeInfo.status !== "complete") return;
  if (tab && tab.active) reportTabState();
});
chrome.windows.onFocusChanged.addListener(() => reportTabState());

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local") return;
  if (changes.agentToken || changes.agentPort || changes.agentHost || changes.enabled) {
    log("settings changed; reconnecting");
    state.status = "disconnected";
    state.decisions.clear();
    ensureConnected(true);
  }
});

// Messages from content scripts and the popup.
chrome.runtime.onMessage.addListener((request, _sender, sendResponse) => {
  if (!request || typeof request.type !== "string") return undefined;
  switch (request.type) {
    case "GET_DECISION":
      sendResponse(decisionFor(String(request.domain || "")));
      return true;
    case "GET_STATUS":
      sendResponse({
        status: state.status,
        lastError: state.lastError,
        agentVersion: state.agentVersion,
        port: state.port,
        browserId: state.browserId,
        rules: Array.from(state.rules.values()),
        theme: state.theme,
        enabled: state.enabled !== false,
        sentCount: state.sentCount,
        receivedCount: state.receivedCount,
        tabDomain: state.tabDomain,
      });
      return true;
    case "SET_ENABLED": {
      // The popup's switch: counting on or off for this browser. The stored
      // setting is the source of truth; the reconnect applies it at once.
      const enabled = request.enabled !== false;
      state.enabled = enabled;
      saveSettings({ enabled }).then(() => ensureConnected(true));
      sendResponse({ enabled });
      return true;
    }
    case "RECONNECT":
      ensureConnected(true);
      sendResponse({ status: "connecting" });
      return true;
    case "BLOCK_QUERY":
      send(buildBlockQuery({
        browser: detectBrowserName(),
        browserId: state.browserId,
        domain: String(request.domain || ""),
      }));
      sendResponse({ sent: true });
      return true;
    default:
      return undefined;
  }
});

// Keep the worker warm enough for the heartbeat chain.
setInterval(() => {
  if (state.status === "connected") return; // heartbeat already pings the agent
  if (state.status !== "connecting") ensureConnected();
}, 20000);

ensureConnected(true);
