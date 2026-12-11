<?php
declare(strict_types=1);

/**
 * Web of Influence — local auth module.
 * Cookie-based sessions stored in MariaDB (auth_sessions). No Firebase.
 * Roles: admin > editor > viewer. Anonymous = public-readonly.
 */

const WOI_SESSION_COOKIE = 'woi_sid';
const WOI_SESSION_TTL_SECONDS = 60 * 60 * 24 * 30; // 30 days
const WOI_ROLE_RANK = ['viewer' => 1, 'editor' => 2, 'admin' => 3];

function auth_random_token(): string {
  return bin2hex(random_bytes(32));
}

function auth_is_https(): bool {
  if (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off') return true;
  $xfp = $_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '';
  return strtolower($xfp) === 'https';
}

function auth_set_session_cookie(string $sid, int $expires): void {
  setcookie(WOI_SESSION_COOKIE, $sid, [
    'expires'  => $expires,
    'path'     => '/',
    'secure'   => auth_is_https(),
    'httponly' => true,
    'samesite' => 'Lax',
  ]);
}

function auth_clear_session_cookie(): void {
  setcookie(WOI_SESSION_COOKIE, '', [
    'expires'  => time() - 3600,
    'path'     => '/',
    'secure'   => auth_is_https(),
    'httponly' => true,
    'samesite' => 'Lax',
  ]);
}

function auth_current_user(): ?array {
  static $cached = false;
  static $user = null;
  if ($cached) return $user;
  $cached = true;

  $sid = $_COOKIE[WOI_SESSION_COOKIE] ?? '';
  if (!$sid || !preg_match('/^[a-f0-9]{64}$/', $sid)) return $user = null;

  $pdo = pdo();
  $stmt = $pdo->prepare("
    SELECT u.id, u.email, u.name, u.role, u.is_active, s.expires_at
    FROM auth_sessions s
    JOIN auth_users u ON u.id = s.user_id
    WHERE s.id = :sid AND s.expires_at > NOW()
    LIMIT 1
  ");
  $stmt->execute([':sid' => $sid]);
  $row = $stmt->fetch();
  if (!$row || (int)$row['is_active'] !== 1) return $user = null;

  // Touch last_seen_at (best-effort, ignore errors)
  try {
    $pdo->prepare("UPDATE auth_sessions SET last_seen_at = NOW() WHERE id = :sid")
        ->execute([':sid' => $sid]);
  } catch (Throwable $e) { /* noop */ }

  return $user = [
    'id'    => (int)$row['id'],
    'email' => $row['email'],
    'name'  => $row['name'],
    'role'  => $row['role'],
  ];
}

function auth_require_role(string $minRole): array {
  $user = auth_current_user();
  $need = WOI_ROLE_RANK[$minRole] ?? PHP_INT_MAX;
  $have = $user ? (WOI_ROLE_RANK[$user['role']] ?? 0) : 0;
  if (!$user) {
    json_response(['error' => 'Authentication required'], 401);
  }
  if ($have < $need) {
    json_response(['error' => 'Forbidden', 'detail' => "Requires role: {$minRole}"], 403);
  }
  return $user;
}

function auth_login(string $email, string $password): array {
  $pdo = pdo();
  $stmt = $pdo->prepare("SELECT id, email, name, role, password_hash, is_active FROM auth_users WHERE email = :email LIMIT 1");
  $stmt->execute([':email' => strtolower(trim($email))]);
  $row = $stmt->fetch();
  if (!$row || (int)$row['is_active'] !== 1 || empty($row['password_hash'])) {
    json_response(['error' => 'Invalid credentials'], 401);
  }
  if (!password_verify($password, $row['password_hash'])) {
    json_response(['error' => 'Invalid credentials'], 401);
  }
  // Re-hash on outdated cost
  if (password_needs_rehash($row['password_hash'], PASSWORD_DEFAULT)) {
    $newHash = password_hash($password, PASSWORD_DEFAULT);
    $pdo->prepare("UPDATE auth_users SET password_hash = :h WHERE id = :id")
        ->execute([':h' => $newHash, ':id' => $row['id']]);
  }

  $sid = auth_random_token();
  $expiresAt = time() + WOI_SESSION_TTL_SECONDS;
  $pdo->prepare("
    INSERT INTO auth_sessions (id, user_id, expires_at, user_agent, ip)
    VALUES (:sid, :uid, FROM_UNIXTIME(:exp), :ua, :ip)
  ")->execute([
    ':sid' => $sid,
    ':uid' => $row['id'],
    ':exp' => $expiresAt,
    ':ua'  => substr((string)($_SERVER['HTTP_USER_AGENT'] ?? ''), 0, 255),
    ':ip'  => substr((string)($_SERVER['REMOTE_ADDR'] ?? ''), 0, 64),
  ]);

  $pdo->prepare("UPDATE auth_users SET last_login_at = NOW() WHERE id = :id")
      ->execute([':id' => $row['id']]);

  auth_set_session_cookie($sid, $expiresAt);

  return [
    'id'    => (int)$row['id'],
    'email' => $row['email'],
    'name'  => $row['name'],
    'role'  => $row['role'],
  ];
}

function auth_logout(): void {
  $sid = $_COOKIE[WOI_SESSION_COOKIE] ?? '';
  if ($sid && preg_match('/^[a-f0-9]{64}$/', $sid)) {
    try {
      pdo()->prepare("DELETE FROM auth_sessions WHERE id = :sid")->execute([':sid' => $sid]);
    } catch (Throwable $e) { /* noop */ }
  }
  auth_clear_session_cookie();
}

/**
 * Gate write actions and admin routes.
 * Public GETs pass through; everything else needs at least 'editor'.
 * Admin routes need 'admin'.
 */
function auth_gate_request(string $method, string $route): void {
  // Anything under /admin requires admin role
  if (strpos($route, '/admin') === 0) {
    auth_require_role('admin');
    return;
  }
  // Auth endpoints handle themselves
  if (strpos($route, '/auth/') === 0 || $route === '/auth') {
    return;
  }
  // Non-GET methods (POST/PUT/PATCH/DELETE) require editor role
  if ($method !== 'GET' && $method !== 'OPTIONS' && $method !== 'HEAD') {
    auth_require_role('editor');
    return;
  }
  // GET is public
}

/** Dispatch /auth/* routes. Returns true if handled, false otherwise. */
function auth_dispatch(string $method, string $route): bool {
  if ($method === 'GET' && $route === '/auth/me') {
    $user = auth_current_user();
    json_response(['user' => $user]);
  }
  if ($method === 'POST' && $route === '/auth/login') {
    $payload = json_decode(file_get_contents('php://input') ?: '', true);
    if (!is_array($payload)) $payload = $_POST;
    $email = (string)($payload['email'] ?? '');
    $password = (string)($payload['password'] ?? '');
    if ($email === '' || $password === '') {
      json_response(['error' => 'email and password required'], 400);
    }
    $user = auth_login($email, $password);
    json_response(['user' => $user]);
  }
  if ($method === 'POST' && $route === '/auth/logout') {
    auth_logout();
    json_response(['ok' => true]);
  }
  if ($method === 'POST' && $route === '/auth/change-password') {
    $user = auth_current_user();
    if (!$user) json_response(['error' => 'Authentication required'], 401);
    $payload = json_decode(file_get_contents('php://input') ?: '', true);
    if (!is_array($payload)) $payload = $_POST;
    $current = (string)($payload['current_password'] ?? '');
    $new     = (string)($payload['new_password'] ?? '');
    if (strlen($new) < 8) {
      json_response(['error' => 'New password must be at least 8 characters'], 400);
    }
    $pdo = pdo();
    $stmt = $pdo->prepare("SELECT password_hash FROM auth_users WHERE id = :id LIMIT 1");
    $stmt->execute([':id' => $user['id']]);
    $row = $stmt->fetch();
    if (!$row || empty($row['password_hash']) || !password_verify($current, $row['password_hash'])) {
      json_response(['error' => 'Current password is incorrect'], 401);
    }
    $newHash = password_hash($new, PASSWORD_DEFAULT);
    $pdo->prepare("UPDATE auth_users SET password_hash = :h WHERE id = :id")
        ->execute([':h' => $newHash, ':id' => $user['id']]);
    // Invalidate all other sessions for this user; keep current one
    $sid = $_COOKIE[WOI_SESSION_COOKIE] ?? '';
    $pdo->prepare("DELETE FROM auth_sessions WHERE user_id = :uid AND id <> :sid")
        ->execute([':uid' => $user['id'], ':sid' => $sid]);
    json_response(['ok' => true]);
  }
  return false;
}
