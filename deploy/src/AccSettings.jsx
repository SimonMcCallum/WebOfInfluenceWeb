import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "./auth/AuthProvider";
import './AccSettings.css';

const API_BASE =
  (typeof window !== "undefined" && window.__APP_CONFIG__ && window.__APP_CONFIG__.API_BASE) ||
  "/php-api/index.php";

export default function AccSettings() {
  const { user } = useAuth();
  const [currentPwd, setCurrentPwd] = useState("");
  const [newPwd, setNewPwd] = useState("");
  const [confirmPwd, setConfirmPwd] = useState("");
  const [msg, setMsg] = useState("");
  const [isError, setIsError] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const navigate = useNavigate();
  const email = user?.email ?? "";
  const name = user?.name || "(no name)";
  const role = user?.role || "—";

  const handleChangePassword = async (e) => {
    e.preventDefault();
    setMsg("");
    setIsError(false);
    if (newPwd !== confirmPwd) {
      setIsError(true);
      setMsg("New password and confirmation do not match.");
      return;
    }
    if (newPwd.length < 8) {
      setIsError(true);
      setMsg("New password must be at least 8 characters.");
      return;
    }
    setIsLoading(true);
    try {
      const res = await fetch(`${API_BASE}?route=${encodeURIComponent("/auth/change-password")}`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current_password: currentPwd, new_password: newPwd }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
      setMsg("Password updated.");
      setCurrentPwd("");
      setNewPwd("");
      setConfirmPwd("");
    } catch (err) {
      setIsError(true);
      setMsg(err.message || "Could not change password.");
    } finally {
      setIsLoading(false);
    }
  };

  const handleBackToHome = () => navigate('/');

  return (
    <div className="settings-container">
      <div className="settings-header">
        <div className="settings-header-content">
          <h1 className="settings-title">
            <span className="settings-icon">⚙️</span>
            Account Settings
          </h1>
          <button onClick={handleBackToHome} className="back-button">
            ← Back to Home
          </button>
        </div>
      </div>

      <div className="settings-content">
        <div className="settings-card">
          <div className="card-header">
            <div className="card-icon">👤</div>
            <h2 className="card-title">Profile Information</h2>
          </div>
          <div className="profile-info">
            <div className="info-item">
              <span className="info-label">Email Address</span>
              <span className="info-value">{email}</span>
            </div>
            <div className="info-item">
              <span className="info-label">Name</span>
              <span className="info-value">{name}</span>
            </div>
            <div className="info-item">
              <span className="info-label">Role</span>
              <span className="info-value">{role}</span>
            </div>
          </div>
        </div>

        <div className="settings-card">
          <div className="card-header">
            <div className="card-icon">🔒</div>
            <h2 className="card-title">Change Password</h2>
          </div>
          <form className="password-section" onSubmit={handleChangePassword}>
            <div className="input-group" style={{ marginBottom: '0.75rem' }}>
              <label className="input-label" htmlFor="current_password">Current password</label>
              <input
                id="current_password"
                type="password"
                className="login-input"
                value={currentPwd}
                onChange={(e) => setCurrentPwd(e.target.value)}
                required
              />
            </div>
            <div className="input-group" style={{ marginBottom: '0.75rem' }}>
              <label className="input-label" htmlFor="new_password">New password (min 8 chars)</label>
              <input
                id="new_password"
                type="password"
                className="login-input"
                value={newPwd}
                onChange={(e) => setNewPwd(e.target.value)}
                required
                minLength={8}
              />
            </div>
            <div className="input-group" style={{ marginBottom: '0.75rem' }}>
              <label className="input-label" htmlFor="confirm_password">Confirm new password</label>
              <input
                id="confirm_password"
                type="password"
                className="login-input"
                value={confirmPwd}
                onChange={(e) => setConfirmPwd(e.target.value)}
                required
                minLength={8}
              />
            </div>
            <button type="submit" className="reset-button" disabled={isLoading}>
              {isLoading ? "Saving…" : "Update password"}
            </button>
            {msg && (
              <div className={`message ${isError ? 'error' : 'success'}`}>
                {msg}
              </div>
            )}
          </form>
        </div>
      </div>
    </div>
  );
}
