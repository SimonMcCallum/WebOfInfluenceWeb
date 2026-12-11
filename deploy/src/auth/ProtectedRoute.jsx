import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "./AuthProvider";

const ROLE_RANK = { viewer: 1, editor: 2, admin: 3 };

export default function ProtectedRoute({ minRole = "viewer" }) {
  const { user, initializing } = useAuth();
  const loc = useLocation();

  if (initializing) {
    return (
      <div style={{ padding: 24, textAlign: 'center' }}>
        <h2>Checking authentication…</h2>
      </div>
    );
  }

  if (!user) {
    return <Navigate to="/login" replace state={{ from: loc }} />;
  }

  const need = ROLE_RANK[minRole] || 1;
  const have = ROLE_RANK[user.role] || 0;
  if (have < need) {
    return (
      <div style={{ padding: 24, textAlign: 'center' }}>
        <h2>Insufficient permissions</h2>
        <p>This page requires the <strong>{minRole}</strong> role. You are signed in as <strong>{user.role}</strong>.</p>
      </div>
    );
  }

  return <Outlet />;
}
