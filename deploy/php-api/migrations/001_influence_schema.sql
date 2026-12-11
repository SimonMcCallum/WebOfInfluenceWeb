-- Web of Influence — migration 001: "follow the money" schema
--
-- Adds provenance, parliamentary/ministerial roles, register of pecuniary
-- interests, party donations, company officers, meeting participants,
-- policy items/impacts, alignment scores and a human review queue.
--
-- Portable across MySQL 8.4 (ludogogy cPanel) and MariaDB 11 (Docker).
-- Applied once by /admin/migrate, which records the version in
-- schema_migrations. Statements are separated by lines ending in ';'.

-- ─── Provenance: every fact points at the document it came from ─────────
CREATE TABLE IF NOT EXISTS source_documents (
  id              INT NOT NULL AUTO_INCREMENT,
  source_id       VARCHAR(64)  NOT NULL COMMENT 'key in pipeline/sources.yaml',
  url             VARCHAR(1024) NULL,
  title           VARCHAR(512) NULL,
  sha256          CHAR(64)     NOT NULL,
  content_type    VARCHAR(128) NULL,
  bytes           INT          NULL,
  published_date  DATE         NULL,
  period_start    DATE         NULL,
  period_end      DATE         NULL,
  fetched_at      DATETIME     NULL,
  fetched_by      VARCHAR(128) NULL COMMENT 'collector host / person',
  archive_path    VARCHAR(512) NULL COMMENT 'path in the raw document store',
  parse_status    ENUM('pending','parsed','partial','failed','skipped') NOT NULL DEFAULT 'pending',
  notes           TEXT NULL,
  created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_source_documents_sha (sha256),
  KEY idx_source_documents_source (source_id, published_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── People: external identifiers ────────────────────────────────────────
ALTER TABLE people
  ADD COLUMN wikidata_id     VARCHAR(32)  NULL,
  ADD COLUMN parliament_url  VARCHAR(512) NULL,
  ADD COLUMN wikipedia_title VARCHAR(255) NULL;

-- ─── Organisations: company register identity and sector ─────────────────
ALTER TABLE organizations
  ADD COLUMN nzbn            CHAR(13)     NULL,
  ADD COLUMN company_number  VARCHAR(32)  NULL,
  ADD COLUMN entity_type     VARCHAR(64)  NULL COMMENT 'company, trust, charity, union, iwi, govt, party, ...',
  ADD COLUMN anzsic_code     VARCHAR(16)  NULL,
  ADD COLUMN status          VARCHAR(32)  NULL,
  ADD COLUMN website         VARCHAR(512) NULL,
  ADD KEY idx_org_nzbn (nzbn),
  ADD KEY idx_org_company_number (company_number);

CREATE TABLE IF NOT EXISTS organization_aliases (
  id               INT NOT NULL AUTO_INCREMENT,
  organization_id  INT NOT NULL,
  alias            VARCHAR(512) NOT NULL,
  normalized_alias VARCHAR(512) NOT NULL,
  source           VARCHAR(64)  NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_org_alias (normalized_alias(255)),
  KEY idx_org_alias_org (organization_id),
  CONSTRAINT fk_org_alias_org FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── Who sat in Parliament, and who held which portfolio when ────────────
CREATE TABLE IF NOT EXISTS parliament_memberships (
  id             INT NOT NULL AUTO_INCREMENT,
  person_id      INT NOT NULL,
  parliament_no  SMALLINT NOT NULL COMMENT '54 = elected Oct 2023',
  party_id       INT NULL,
  electorate_id  INT NULL COMMENT 'NULL for list MPs',
  is_list        TINYINT(1) NOT NULL DEFAULT 0,
  start_date     DATE NULL,
  end_date       DATE NULL,
  source_document_id INT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_pm_person_parliament (person_id, parliament_no, start_date),
  KEY idx_pm_parliament (parliament_no),
  CONSTRAINT fk_pm_person FOREIGN KEY (person_id) REFERENCES people(id),
  CONSTRAINT fk_pm_party FOREIGN KEY (party_id) REFERENCES parties(id),
  CONSTRAINT fk_pm_electorate FOREIGN KEY (electorate_id) REFERENCES electorates(id),
  CONSTRAINT fk_pm_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS ministerial_roles (
  id             INT NOT NULL AUTO_INCREMENT,
  person_id      INT NOT NULL,
  portfolio      VARCHAR(255) NOT NULL,
  role_title     VARCHAR(255) NULL COMMENT 'Minister / Associate Minister / Parliamentary Under-Secretary',
  rank_group     ENUM('cabinet','outside_cabinet','support_party','under_secretary') NULL,
  start_date     DATE NULL,
  end_date       DATE NULL,
  source_document_id INT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_mr (person_id, portfolio(190), start_date),
  KEY idx_mr_portfolio (portfolio(190)),
  CONSTRAINT fk_mr_person FOREIGN KEY (person_id) REFERENCES people(id),
  CONSTRAINT fk_mr_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── Register of Pecuniary and Other Specified Interests ─────────────────
-- One row per line item in an MP's annual return. Categories follow the
-- Standing Orders appendix (company directorships, other companies, employment,
-- trusts, organisations seeking govt funding, real property, superannuation,
-- debtors, creditors, overseas travel, gifts, discharged debts, payments for
-- activities, other).
CREATE TABLE IF NOT EXISTS interest_declarations (
  id                 INT NOT NULL AUTO_INCREMENT,
  person_id          INT NOT NULL,
  register_year      SMALLINT NOT NULL COMMENT 'year of the return; period ends 31 Jan of that year',
  category_code      VARCHAR(32)  NOT NULL,
  category_label     VARCHAR(255) NULL,
  raw_text           TEXT NOT NULL COMMENT 'verbatim line from the register',
  counterparty_name  VARCHAR(512) NULL,
  organization_id    INT NULL,
  counterparty_person_id INT NULL,
  activity           VARCHAR(512) NULL COMMENT 'nature of business / role',
  location           VARCHAR(255) NULL,
  value_text         VARCHAR(255) NULL,
  source_document_id INT NULL,
  source_page        SMALLINT NULL,
  extraction_method  VARCHAR(64) NULL COMMENT 'pdf-layout | llm:<model> | manual',
  confidence         DECIMAL(4,3) NULL,
  review_status      ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  created_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_id_person_year (person_id, register_year),
  KEY idx_id_org (organization_id),
  KEY idx_id_category (category_code),
  CONSTRAINT fk_id_person FOREIGN KEY (person_id) REFERENCES people(id),
  CONSTRAINT fk_id_org FOREIGN KEY (organization_id) REFERENCES organizations(id),
  CONSTRAINT fk_id_cp FOREIGN KEY (counterparty_person_id) REFERENCES people(id),
  CONSTRAINT fk_id_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── Party donations and loans (Electoral Commission annual + 10-day) ───
CREATE TABLE IF NOT EXISTS party_donations (
  id                 INT NOT NULL AUTO_INCREMENT,
  party_id           INT NOT NULL,
  donor_id           INT NULL COMMENT 'NULL for anonymous / protected-source',
  year               SMALLINT NOT NULL,
  date_received      DATE NULL,
  amount             DECIMAL(14,2) NOT NULL,
  kind               ENUM('donation','loan','contribution','anonymous','overseas','protected_source') NOT NULL DEFAULT 'donation',
  donor_raw_name     VARCHAR(512) NULL,
  donor_address      VARCHAR(512) NULL,
  return_type        VARCHAR(64) NULL COMMENT 'annual | 10-day | election',
  source_document_id INT NULL,
  created_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_pd_party_year (party_id, year),
  KEY idx_pd_donor (donor_id),
  CONSTRAINT fk_pd_party FOREIGN KEY (party_id) REFERENCES parties(id),
  CONSTRAINT fk_pd_donor FOREIGN KEY (donor_id) REFERENCES donors(id),
  CONSTRAINT fk_pd_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE donations
  ADD COLUMN source_document_id INT NULL,
  ADD CONSTRAINT fk_donations_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id);

-- ─── Companies Office: directors and shareholders ────────────────────────
CREATE TABLE IF NOT EXISTS company_roles (
  id                 INT NOT NULL AUTO_INCREMENT,
  organization_id    INT NOT NULL COMMENT 'the company',
  person_id          INT NULL,
  holder_org_id      INT NULL COMMENT 'corporate shareholder',
  holder_raw_name    VARCHAR(512) NOT NULL,
  role               ENUM('director','shareholder','ultimate_holding_company','trustee','officer') NOT NULL,
  shares             BIGINT NULL,
  share_pct          DECIMAL(7,4) NULL,
  appointed_date     DATE NULL,
  ceased_date        DATE NULL,
  match_confidence   DECIMAL(4,3) NULL,
  review_status      ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  source_document_id INT NULL,
  retrieved_at       DATETIME NULL,
  PRIMARY KEY (id),
  KEY idx_cr_org (organization_id),
  KEY idx_cr_person (person_id),
  KEY idx_cr_holder_org (holder_org_id),
  CONSTRAINT fk_cr_org FOREIGN KEY (organization_id) REFERENCES organizations(id),
  CONSTRAINT fk_cr_person FOREIGN KEY (person_id) REFERENCES people(id),
  CONSTRAINT fk_cr_holder_org FOREIGN KEY (holder_org_id) REFERENCES organizations(id),
  CONSTRAINT fk_cr_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── Ministerial diaries: who was in the room ────────────────────────────
ALTER TABLE meetings
  ADD COLUMN source_document_id INT NULL,
  ADD COLUMN source_page SMALLINT NULL,
  ADD CONSTRAINT fk_meetings_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id);

CREATE TABLE IF NOT EXISTS meeting_participants (
  id               INT NOT NULL AUTO_INCREMENT,
  meeting_id       INT NOT NULL,
  raw_name         VARCHAR(512) NOT NULL,
  person_id        INT NULL,
  organization_id  INT NULL,
  participant_role VARCHAR(64) NULL COMMENT 'attendee | host | officials | lobbyist ...',
  match_method     VARCHAR(64) NULL,
  match_confidence DECIMAL(4,3) NULL,
  review_status    ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  PRIMARY KEY (id),
  KEY idx_mp_meeting (meeting_id),
  KEY idx_mp_person (person_id),
  KEY idx_mp_org (organization_id),
  CONSTRAINT fk_mpart_meeting FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE,
  CONSTRAINT fk_mpart_person FOREIGN KEY (person_id) REFERENCES people(id),
  CONSTRAINT fk_mpart_org FOREIGN KEY (organization_id) REFERENCES organizations(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── Policy analysis: decisions, votes, who wins and who loses ──────────
CREATE TABLE IF NOT EXISTS policy_items (
  id                 INT NOT NULL AUTO_INCREMENT,
  kind               ENUM('bill','cabinet_decision','regulation','budget_initiative','announcement','ministerial_decision','procurement') NOT NULL,
  title              VARCHAR(512) NOT NULL,
  reference          VARCHAR(128) NULL COMMENT 'bill number, CAB minute, etc.',
  portfolio          VARCHAR(255) NULL,
  responsible_person_id INT NULL,
  announced_date     DATE NULL,
  decided_date       DATE NULL,
  status             VARCHAR(64) NULL,
  url                VARCHAR(1024) NULL,
  ris_url            VARCHAR(1024) NULL COMMENT 'Regulatory Impact Statement',
  summary            TEXT NULL,
  source_document_id INT NULL,
  created_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_policy_ref (kind, reference),
  KEY idx_policy_person (responsible_person_id),
  KEY idx_policy_dates (decided_date),
  CONSTRAINT fk_policy_person FOREIGN KEY (responsible_person_id) REFERENCES people(id),
  CONSTRAINT fk_policy_source FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS policy_votes (
  id          INT NOT NULL AUTO_INCREMENT,
  policy_id   INT NOT NULL,
  stage       VARCHAR(64) NOT NULL COMMENT 'first reading, third reading, SOP ...',
  vote_date   DATE NULL,
  party_id    INT NULL,
  person_id   INT NULL COMMENT 'set for personal/conscience votes',
  position    ENUM('aye','no','abstain','absent') NOT NULL,
  vote_count  SMALLINT NULL,
  PRIMARY KEY (id),
  KEY idx_pv_policy (policy_id),
  KEY idx_pv_party (party_id),
  KEY idx_pv_person (person_id),
  CONSTRAINT fk_pv_policy FOREIGN KEY (policy_id) REFERENCES policy_items(id) ON DELETE CASCADE,
  CONSTRAINT fk_pv_party FOREIGN KEY (party_id) REFERENCES parties(id),
  CONSTRAINT fk_pv_person FOREIGN KEY (person_id) REFERENCES people(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Groups a policy can help or hurt: industry sectors (ANZSIC) and
-- population groups (workers, beneficiaries, renters ...).
CREATE TABLE IF NOT EXISTS stakeholder_groups (
  id          INT NOT NULL AUTO_INCREMENT,
  code        VARCHAR(64) NOT NULL,
  name        VARCHAR(255) NOT NULL,
  kind        ENUM('sector','population') NOT NULL,
  anzsic_code VARCHAR(16) NULL,
  population_estimate INT NULL COMMENT 'people in group, for population groups',
  description TEXT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_sg_code (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS organization_sectors (
  organization_id      INT NOT NULL,
  stakeholder_group_id INT NOT NULL,
  weight               DECIMAL(4,3) NOT NULL DEFAULT 1.000,
  basis                VARCHAR(64) NULL COMMENT 'anzsic | manual | llm',
  PRIMARY KEY (organization_id, stakeholder_group_id),
  CONSTRAINT fk_os_org FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
  CONSTRAINT fk_os_group FOREIGN KEY (stakeholder_group_id) REFERENCES stakeholder_groups(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- One assessed effect of a policy on a group or named organisation.
-- direction: -2 strongly harms … +2 strongly benefits.
CREATE TABLE IF NOT EXISTS policy_impacts (
  id                   INT NOT NULL AUTO_INCREMENT,
  policy_id            INT NOT NULL,
  stakeholder_group_id INT NULL,
  organization_id      INT NULL,
  direction            TINYINT NOT NULL,
  magnitude_nzd        DECIMAL(16,2) NULL COMMENT 'annual $ effect where an official estimate exists',
  magnitude_basis      VARCHAR(255) NULL,
  confidence           ENUM('low','medium','high') NOT NULL DEFAULT 'low',
  rationale            TEXT NULL,
  evidence_url         VARCHAR(1024) NULL,
  evidence_quote       TEXT NULL,
  assessed_by          VARCHAR(128) NOT NULL COMMENT 'human:<name> | llm:<model>',
  review_status        ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_pi_policy (policy_id),
  KEY idx_pi_group (stakeholder_group_id),
  KEY idx_pi_org (organization_id),
  CONSTRAINT fk_pi_policy FOREIGN KEY (policy_id) REFERENCES policy_items(id) ON DELETE CASCADE,
  CONSTRAINT fk_pi_group FOREIGN KEY (stakeholder_group_id) REFERENCES stakeholder_groups(id),
  CONSTRAINT fk_pi_org FOREIGN KEY (organization_id) REFERENCES organizations(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Precomputed by pipeline/woi/analysis/alignment.py; details holds the
-- per-policy breakdown so every score can be traced back to evidence.
CREATE TABLE IF NOT EXISTS alignment_scores (
  id                 INT NOT NULL AUTO_INCREMENT,
  person_id          INT NOT NULL,
  method_version     VARCHAR(32) NOT NULL,
  period_start       DATE NULL,
  period_end         DATE NULL,
  donor_alignment    DECIMAL(6,3) NULL COMMENT '-1..1: decisions vs donor-sector interests',
  public_alignment   DECIMAL(6,3) NULL COMMENT '-1..1: decisions vs population-weighted interests',
  n_policies         INT NOT NULL DEFAULT 0,
  n_reviewed_impacts INT NOT NULL DEFAULT 0,
  details            LONGTEXT NULL COMMENT 'JSON',
  computed_at        DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_align (person_id, method_version, period_start),
  CONSTRAINT fk_align_person FOREIGN KEY (person_id) REFERENCES people(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── Human verification queue ────────────────────────────────────────────
-- Entity matches, LLM extractions and impact assessments land here until a
-- person confirms or rejects them. Nothing marked 'unreviewed' should be
-- presented as established fact in the UI.
CREATE TABLE IF NOT EXISTS review_tasks (
  id            INT NOT NULL AUTO_INCREMENT,
  task_type     VARCHAR(64) NOT NULL COMMENT 'entity_match | extraction | impact | fetch',
  subject_table VARCHAR(64) NULL,
  subject_id    INT NULL,
  title         VARCHAR(512) NOT NULL,
  payload       LONGTEXT NULL COMMENT 'JSON: context shown to the reviewer',
  suggestion    LONGTEXT NULL COMMENT 'JSON: proposed resolution',
  status        ENUM('open','accepted','rejected','edited','skipped') NOT NULL DEFAULT 'open',
  priority      TINYINT NOT NULL DEFAULT 5,
  resolved_by   VARCHAR(255) NULL,
  resolved_at   DATETIME NULL,
  resolution    LONGTEXT NULL COMMENT 'JSON',
  created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_rt_status (status, priority),
  KEY idx_rt_subject (subject_table, subject_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ─── The web: every money/meeting/role tie as one edge list ──────────────
CREATE OR REPLACE VIEW v_influence_edges AS
  SELECT 'candidate_donation' AS edge_type,
         'donor' AS src_type, d.donor_id AS src_id,
         'person' AS dst_type, d.candidate_person_id AS dst_id,
         d.amount AS amount, d.date AS edge_date, CAST(d.year AS UNSIGNED) AS year,
         d.source_document_id AS source_document_id, 'confirmed' AS review_status
    FROM donations d
  UNION ALL
  SELECT 'party_donation', 'donor', pd.donor_id, 'party', pd.party_id,
         pd.amount, pd.date_received, pd.year, pd.source_document_id, 'confirmed'
    FROM party_donations pd WHERE pd.donor_id IS NOT NULL
  UNION ALL
  SELECT CONCAT('interest:', i.category_code), 'person', i.person_id,
         'organization', i.organization_id, NULL, NULL, i.register_year,
         i.source_document_id, i.review_status
    FROM interest_declarations i WHERE i.organization_id IS NOT NULL
  UNION ALL
  SELECT CONCAT('company:', cr.role), 'person', cr.person_id,
         'organization', cr.organization_id, NULL, cr.appointed_date, YEAR(cr.appointed_date),
         cr.source_document_id, cr.review_status
    FROM company_roles cr WHERE cr.person_id IS NOT NULL
  UNION ALL
  SELECT 'meeting', 'person', m.minister_person_id,
         'organization', mp.organization_id, NULL, m.date, YEAR(m.date),
         m.source_document_id, mp.review_status
    FROM meeting_participants mp JOIN meetings m ON m.id = mp.meeting_id
   WHERE mp.organization_id IS NOT NULL;
