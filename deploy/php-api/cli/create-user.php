<?php
declare(strict_types=1);

/**
 * Create or update a Web of Influence user from the CLI.
 *
 * Usage (from inside the woi-app container):
 *   php /var/www/html/php-api/cli/create-user.php <email> <password> [admin|editor|viewer] [name]
 *
 * From the host (Docker):
 *   sudo docker compose exec woi-app \
 *     php /var/www/html/php-api/cli/create-user.php you@example.com 's3cret' admin 'Your Name'
 *
 * - If the email already exists, the password / role / name are updated.
 * - DB credentials are read from the same env vars the web API uses.
 */

if (php_sapi_name() !== 'cli') {
  fwrite(STDERR, "This script must be run from the CLI.\n");
  exit(1);
}

$argv = $GLOBALS['argv'] ?? [];
if (count($argv) < 3) {
  fwrite(STDERR, "Usage: php create-user.php <email> <password> [admin|editor|viewer] [name]\n");
  exit(2);
}

$email    = strtolower(trim((string)$argv[1]));
$password = (string)$argv[2];
$role     = strtolower(trim((string)($argv[3] ?? 'admin')));
$name     = trim((string)($argv[4] ?? ''));

if (!filter_var($email, FILTER_VALIDATE_EMAIL)) {
  fwrite(STDERR, "Invalid email: {$email}\n");
  exit(3);
}
if (strlen($password) < 8) {
  fwrite(STDERR, "Password must be at least 8 characters.\n");
  exit(4);
}
if (!in_array($role, ['admin', 'editor', 'viewer'], true)) {
  fwrite(STDERR, "Invalid role: {$role} (must be admin|editor|viewer)\n");
  exit(5);
}

// Bootstrap the same config + pdo() helper the API uses.
// Suppress JSON output side-effects from index.php helpers by stubbing json_response only if needed.
$root = dirname(__DIR__);
require_once $root . '/auth.php';

// Minimal config + pdo() — copied from index.php so we don't pull in the whole router.
$CONFIG = [
  'DB_HOST' => getenv('DB_HOST') ?: 'localhost',
  'DB_USER' => getenv('DB_USER') ?: null,
  'DB_PASS' => getenv('DB_PASSWORD') ?: null,
  'DB_NAME' => getenv('DB_NAME') ?: null,
];
$configFile = $root . '/config.php';
if (is_file($configFile)) {
  $loaded = include $configFile;
  if (is_array($loaded)) $CONFIG = array_merge($CONFIG, $loaded);
}

function json_response($data, int $status = 200): void {
  fwrite(STDERR, "json_response invoked unexpectedly: " . json_encode($data) . "\n");
  exit($status >= 400 ? 10 : 0);
}

function pdo() {
  static $pdo = null;
  global $CONFIG;
  if ($pdo !== null) return $pdo;
  $dsn = "mysql:host={$CONFIG['DB_HOST']};dbname={$CONFIG['DB_NAME']};charset=utf8mb4";
  $pdo = new PDO($dsn, $CONFIG['DB_USER'], $CONFIG['DB_PASS'], [
    PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
    PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    PDO::ATTR_EMULATE_PREPARES => false,
  ]);
  return $pdo;
}

try {
  $db = pdo();
} catch (Throwable $e) {
  fwrite(STDERR, "DB connection failed: " . $e->getMessage() . "\n");
  exit(11);
}

$hash = password_hash($password, PASSWORD_DEFAULT);

$existing = $db->prepare("SELECT id FROM auth_users WHERE email = :email LIMIT 1");
$existing->execute([':email' => $email]);
$row = $existing->fetch();

if ($row) {
  $upd = $db->prepare("
    UPDATE auth_users
       SET password_hash = :h,
           role = :role,
           name = COALESCE(NULLIF(:name, ''), name),
           is_active = 1
     WHERE id = :id
  ");
  $upd->execute([':h' => $hash, ':role' => $role, ':name' => $name, ':id' => $row['id']]);
  echo "Updated user {$email} (id={$row['id']}, role={$role}).\n";
} else {
  $ins = $db->prepare("
    INSERT INTO auth_users (email, name, password_hash, role, is_active)
    VALUES (:email, :name, :h, :role, 1)
  ");
  $ins->execute([
    ':email' => $email,
    ':name'  => $name !== '' ? $name : null,
    ':h'     => $hash,
    ':role'  => $role,
  ]);
  echo "Created user {$email} (id=" . $db->lastInsertId() . ", role={$role}).\n";
}
