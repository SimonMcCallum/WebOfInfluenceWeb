import { createContext, useContext, useEffect, useState, useCallback } from "react";

const AuthContext = createContext(null);
export const useAuth = () => useContext(AuthContext);

const API_BASE =
  (typeof window !== "undefined" && window.__APP_CONFIG__ && window.__APP_CONFIG__.API_BASE) ||
  "/php-api/index.php";

async function apiAuth(path, init = {}) {
  const res = await fetch(`${API_BASE}?route=${encodeURIComponent(path)}`, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...(init.headers || {}) },
    ...init,
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    /* empty body is fine */
  }
  if (!res.ok) {
    const err = new Error((body && body.error) || `HTTP ${res.status}`);
    err.status = res.status;
    err.body = body;
    throw err;
  }
  return body;
}

export default function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [initializing, setInitializing] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const data = await apiAuth("/auth/me", { method: "GET" });
      setUser(data?.user ?? null);
    } catch {
      setUser(null);
    }
  }, []);

  useEffect(() => {
    (async () => {
      await refresh();
      setInitializing(false);
    })();
  }, [refresh]);

  const loginEmail = useCallback(async (email, password) => {
    const data = await apiAuth("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    setUser(data?.user ?? null);
    return data?.user ?? null;
  }, []);

  const logout = useCallback(async () => {
    try {
      await apiAuth("/auth/logout", { method: "POST" });
    } finally {
      setUser(null);
    }
  }, []);

  const canEdit = !!user && (user.role === "editor" || user.role === "admin");
  const isAdmin = !!user && user.role === "admin";

  return (
    <AuthContext.Provider
      value={{ user, initializing, loginEmail, logout, refresh, canEdit, isAdmin }}
    >
      {!initializing && children}
    </AuthContext.Provider>
  );
}
