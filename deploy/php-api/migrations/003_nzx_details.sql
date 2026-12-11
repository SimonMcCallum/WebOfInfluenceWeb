-- Web of Influence — migration 003: fields the NZX collector needs
--
-- NZX lists officers (CEO, CFO, company secretary) alongside directors, each
-- with a position title; announcements carry a price-sensitive flag; and the
-- disclosure forms have more fields than the summary columns, kept as JSON so
-- a reviewer can see exactly what the parser read.

ALTER TABLE company_roles
  ADD COLUMN role_title VARCHAR(255) NULL COMMENT 'position as published, e.g. Independent Non-Executive Director' AFTER role;

ALTER TABLE securities
  ADD COLUMN issuer_code VARCHAR(16) NULL COMMENT 'exchange issuer id, e.g. NZX companyId FPH000000' AFTER ticker;

ALTER TABLE market_announcements
  ADD COLUMN is_price_sensitive TINYINT(1) NULL AFTER category;

ALTER TABLE holding_disclosures
  ADD COLUMN details LONGTEXT NULL COMMENT 'JSON: every field read from the notice, verbatim' AFTER consideration_nzd;
