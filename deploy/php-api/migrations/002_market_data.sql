-- Web of Influence — migration 002: listed companies and market disclosures
--
-- Links organisations to NZX/ASX securities so we can ask: did a company an
-- MP holds shares in (or that donated) move when a decision was announced?
-- Who are the directors/substantial holders, and when did they trade?

CREATE TABLE IF NOT EXISTS securities (
  id               INT NOT NULL AUTO_INCREMENT,
  organization_id  INT NULL,
  exchange         VARCHAR(16) NOT NULL COMMENT 'NZX | ASX | NXT ...',
  ticker           VARCHAR(16) NOT NULL,
  isin             CHAR(12) NULL,
  name             VARCHAR(255) NOT NULL,
  security_type    VARCHAR(32) NULL COMMENT 'ordinary share, bond, fund ...',
  listed_date      DATE NULL,
  delisted_date    DATE NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_security (exchange, ticker),
  KEY idx_security_org (organization_id),
  CONSTRAINT fk_security_org FOREIGN KEY (organization_id) REFERENCES organizations(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS security_prices (
  security_id  INT NOT NULL,
  trade_date   DATE NOT NULL,
  open_price   DECIMAL(14,4) NULL,
  high_price   DECIMAL(14,4) NULL,
  low_price    DECIMAL(14,4) NULL,
  close_price  DECIMAL(14,4) NULL,
  adj_close    DECIMAL(14,4) NULL,
  volume       BIGINT NULL,
  source       VARCHAR(32) NULL,
  PRIMARY KEY (security_id, trade_date),
  CONSTRAINT fk_price_security FOREIGN KEY (security_id) REFERENCES securities(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS market_announcements (
  id                 INT NOT NULL AUTO_INCREMENT,
  security_id        INT NOT NULL,
  external_id        VARCHAR(64) NULL COMMENT 'exchange announcement id',
  announced_at       DATETIME NOT NULL,
  category           VARCHAR(128) NULL COMMENT 'SHINTR, MKTUPDTE, GENERAL ...',
  title              VARCHAR(1024) NOT NULL,
  url                VARCHAR(1024) NULL,
  source_document_id INT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_announcement (security_id, external_id),
  KEY idx_announcement_date (announced_at),
  CONSTRAINT fk_ann_security FOREIGN KEY (security_id) REFERENCES securities(id) ON DELETE CASCADE,
  CONSTRAINT fk_ann_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Director/senior-manager ongoing disclosures and substantial-holder notices,
-- plus top-20 holder snapshots from annual reports.
CREATE TABLE IF NOT EXISTS holding_disclosures (
  id                  INT NOT NULL AUTO_INCREMENT,
  security_id         INT NOT NULL,
  announcement_id     INT NULL,
  disclosure_type     ENUM('director_dealing','substantial_holder','top20_snapshot','register_extract') NOT NULL,
  holder_raw_name     VARCHAR(512) NOT NULL,
  person_id           INT NULL,
  holder_org_id       INT NULL,
  relevant_interest   VARCHAR(255) NULL COMMENT 'registered holder, beneficial owner, trustee ...',
  transaction_date    DATE NULL,
  transaction_kind    VARCHAR(64) NULL COMMENT 'acquisition, disposal, issue, snapshot',
  units_before        BIGINT NULL,
  units_after         BIGINT NULL,
  pct_after           DECIMAL(7,4) NULL,
  consideration_nzd   DECIMAL(16,2) NULL,
  match_confidence    DECIMAL(4,3) NULL,
  review_status       ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  source_document_id  INT NULL,
  PRIMARY KEY (id),
  KEY idx_hd_security_date (security_id, transaction_date),
  KEY idx_hd_person (person_id),
  KEY idx_hd_holder_org (holder_org_id),
  CONSTRAINT fk_hd_security FOREIGN KEY (security_id) REFERENCES securities(id) ON DELETE CASCADE,
  CONSTRAINT fk_hd_announcement FOREIGN KEY (announcement_id) REFERENCES market_announcements(id) ON DELETE SET NULL,
  CONSTRAINT fk_hd_person FOREIGN KEY (person_id) REFERENCES people(id),
  CONSTRAINT fk_hd_holder_org FOREIGN KEY (holder_org_id) REFERENCES organizations(id),
  CONSTRAINT fk_hd_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event study: abnormal return of a security around a policy decision,
-- written by pipeline/woi/analysis/event_study.py.
CREATE TABLE IF NOT EXISTS policy_market_reactions (
  policy_id        INT NOT NULL,
  security_id      INT NOT NULL,
  event_date       DATE NOT NULL,
  window_days      SMALLINT NOT NULL DEFAULT 3,
  abnormal_return  DECIMAL(9,6) NULL COMMENT 'vs NZX50 market model',
  t_stat           DECIMAL(8,3) NULL,
  method_version   VARCHAR(32) NOT NULL,
  computed_at      DATETIME NOT NULL,
  PRIMARY KEY (policy_id, security_id, window_days),
  CONSTRAINT fk_pmr_policy FOREIGN KEY (policy_id) REFERENCES policy_items(id) ON DELETE CASCADE,
  CONSTRAINT fk_pmr_security FOREIGN KEY (security_id) REFERENCES securities(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- MP shareholdings declared in the register, joined to market data.
CREATE OR REPLACE VIEW v_mp_listed_holdings AS
  SELECT i.person_id, i.register_year, i.category_code, i.raw_text,
         s.id AS security_id, s.exchange, s.ticker, s.name AS security_name
    FROM interest_declarations i
    JOIN securities s ON s.organization_id = i.organization_id
   WHERE i.review_status <> 'rejected';
