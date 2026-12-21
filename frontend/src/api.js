const API_BASE = import.meta.env.VITE_API_BASE || "";

export function getToken() {
  return localStorage.getItem("twiggy_token") || "";
}

export function setToken(tok) {
  if (tok) localStorage.setItem("twiggy_token", tok);
  else localStorage.removeItem("twiggy_token");
}

async function req(path, options = {}) {
  const token = getToken();
  const headers = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };
  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = data?.message || data?.detail?.message || `HTTP ${res.status}`;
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
  mcpUrl: () => `${window.location.origin}/mcp`,
};
