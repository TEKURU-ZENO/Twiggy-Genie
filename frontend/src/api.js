const API_BASE = (import.meta.env.VITE_API_BASE || "").trim().replace(/\/+$/, "");

export function getToken() {
  return localStorage.getItem("twiggy_token") || "";
}

export function setToken(tok) {
  if (tok) localStorage.setItem("twiggy_token", tok);
  else localStorage.removeItem("twiggy_token");
}

// FastAPI reports bad form fields as a list: turn the first into a sentence.
function fieldError(detail) {
  if (!Array.isArray(detail) || !detail[0]) return "";
  const field = String(detail[0].loc?.at(-1) || "").replace(/_rs$/, "").replace(/_/g, " ");
  return `Check the ${field}: ${String(detail[0].msg).replace(/^Value error, /, "")}.`;
}

async function req(path, options = {}) {
  const token = getToken();
  const headers = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };
  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  } catch {
    throw new Error("Can't reach the server. Check your connection and try again.");
  }
  const data = await res.json().catch(() => null);
  if (data === null) {
    // A static host answering with its own HTML page usually means VITE_API_BASE is not set.
    const err = new Error(`The server didn't answer properly (HTTP ${res.status}). Try again in a minute.`);
    err.status = res.status;
    throw err;
  }
  if (!res.ok) {
    const msg = fieldError(data?.detail) || data?.message || data?.detail?.message || `The server refused that (HTTP ${res.status}).`;
    const err = new Error(msg);
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

export const api = {
  mintQuickEvalProfile: (profile) =>
    req("/api/eval/token", { method: "POST", body: JSON.stringify(profile) }),
  login: (email, password) =>
    req("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  signup: (account) => req("/api/auth/signup", { method: "POST", body: JSON.stringify(account) }),
  me: () => req("/api/me"),
  updateMe: (patch) => req("/api/me", { method: "PATCH", body: JSON.stringify(patch) }),
  chat: (message, session_id) =>
    req("/api/chat", { method: "POST", body: JSON.stringify({ message, session_id }) }),
  cart: () => req("/api/cart"),
  clearCart: () => req("/api/cart", { method: "DELETE" }),
  orders: () => req("/api/orders"),
  cancelOrder: (id, reason = "Cancelled from web UI") =>
    req(`/api/orders/${id}/cancel`, { method: "POST", body: JSON.stringify({ reason }) }),
  listTokens: () => req("/api/tokens"),
  mintMcpToken: (label) =>
    req("/api/tokens", { method: "POST", body: JSON.stringify({ label }) }),
  revokeToken: (prefix) => req(`/api/tokens/${prefix}`, { method: "DELETE" }),
  streamUrl: () => {
    const tok = encodeURIComponent(getToken());
    return `${API_BASE}/api/orders/stream?token=${tok}`;
  },
  mcpUrl: () => `${API_BASE || window.location.origin}/mcp/`,
};
