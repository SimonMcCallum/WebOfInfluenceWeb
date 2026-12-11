-- Web of Influence — local auth schema
-- Runs after the main data dump on first DB init.
-- Idempotent: safe to re-apply.

USE webofinfluence;

CREATE TABLE IF NOT EXISTS auth_users (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  email           VARCHAR(255)    NOT NULL,
  name            VARCHAR(255)    NULL,
  password_hash   VARCHAR(255)    NULL,
  google_sub      VARCHAR(255)    NULL,
  role            ENUM('admin','editor','viewer') NOT NULL DEFAULT 'viewer',
  is_active       TINYINT(1)      NOT NULL DEFAULT 1,
  created_at      TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_login_at   TIMESTAMP       NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_auth_users_email (email),
  UNIQUE KEY uq_auth_users_google_sub (google_sub)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS auth_sessions (
  id            CHAR(64)        NOT NULL,
  user_id       BIGINT UNSIGNED NOT NULL,
  created_at    TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_seen_at  TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at    TIMESTAMP       NOT NULL,
  user_agent    VARCHAR(255)    NULL,
  ip            VARCHAR(64)     NULL,
  PRIMARY KEY (id),
  KEY idx_auth_sessions_user (user_id),
  KEY idx_auth_sessions_expires (expires_at),
  CONSTRAINT fk_auth_sessions_user FOREIGN KEY (user_id) REFERENCES auth_users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
