-- Influence register: who politicians are, who funds or meets them, and a
-- ledger with one row per donation, loan or diary contact.
--
-- politicians and influence_activity are derived and rebuilt by `woi influence build`.
-- influence_entities keeps its ids and review decisions across rebuilds.

CREATE TABLE IF NOT EXISTS candidacies (
  id INT AUTO_INCREMENT PRIMARY KEY,
  person_id INT NOT NULL,
  election_year SMALLINT NOT NULL,
  party_id INT NULL,
  electorate_id INT NULL COMMENT 'NULL for list-only candidates',
  list_rank SMALLINT NULL,
  source VARCHAR(32) NOT NULL COMMENT 'candidate_return | wikipedia',
  source_document_id INT NULL,
  UNIQUE KEY uq_candidacy (person_id, election_year),
  KEY idx_candidacy_year (election_year),
  CONSTRAINT fk_cand_person FOREIGN KEY (person_id) REFERENCES people (id),
  CONSTRAINT fk_cand_party FOREIGN KEY (party_id) REFERENCES parties (id),
  CONSTRAINT fk_cand_electorate FOREIGN KEY (electorate_id) REFERENCES electorates (id),
  CONSTRAINT fk_cand_source FOREIGN KEY (source_document_id) REFERENCES source_documents (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS politicians (
  person_id INT PRIMARY KEY,
  name VARCHAR(512) NOT NULL,
  party_id INT NULL COMMENT 'most recent known party',
  electorate_id INT NULL COMMENT 'most recent known electorate',
  is_current_mp TINYINT(1) NOT NULL DEFAULT 0,
  was_mp_54 TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'member at the time the 54th roster was read',
  is_minister_54 TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'held a portfolio in the 54th Parliament',
  first_election SMALLINT NULL,
  last_election SMALLINT NULL,
  elections_contested SMALLINT NOT NULL DEFAULT 0,
  built_at DATETIME NOT NULL,
  CONSTRAINT fk_pol_person FOREIGN KEY (person_id) REFERENCES people (id),
  CONSTRAINT fk_pol_party FOREIGN KEY (party_id) REFERENCES parties (id),
  CONSTRAINT fk_pol_electorate FOREIGN KEY (electorate_id) REFERENCES electorates (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS influence_entities (
  id INT AUTO_INCREMENT PRIMARY KEY,
  kind ENUM('organisation','individual') NOT NULL,
  name VARCHAR(255) NOT NULL,
  name_key VARCHAR(255) NOT NULL COMMENT 'folded name without legal suffix',
  category VARCHAR(32) NOT NULL DEFAULT 'unclassified',
  category_basis ENUM('curated','pattern','donor_return','manual') NOT NULL,
  is_external TINYINT(1) NOT NULL DEFAULT 1 COMMENT '0 = public sector, local government or party unit',
  organization_id INT NULL,
  nzbn CHAR(13) NULL,
  company_number VARCHAR(32) NULL,
  review_status ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_entity (kind, name_key),
  KEY idx_entity_category (category),
  CONSTRAINT fk_ie_org FOREIGN KEY (organization_id) REFERENCES organizations (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS influence_activity (
  id INT AUTO_INCREMENT PRIMARY KEY,
  entity_id INT NOT NULL,
  person_id INT NULL COMMENT 'politician; NULL when the recipient is a party',
  party_id INT NULL COMMENT 'recipient party, or the party of the politician',
  activity ENUM('party_donation','party_loan','candidate_donation','diary_contact') NOT NULL,
  contact_kind ENUM('meeting','event') NULL COMMENT 'event = speech, visit, function or launch',
  activity_date DATE NULL,
  year SMALLINT NULL,
  amount DECIMAL(14,2) NULL,
  counts_in_total TINYINT(1) NOT NULL DEFAULT 1 COMMENT '0 = notice repeated in an annual return, or a row loaded twice',
  description VARCHAR(512) NULL,
  match_method VARCHAR(32) NOT NULL,
  source_table VARCHAR(32) NOT NULL,
  source_row_id INT NOT NULL,
  source_document_id INT NULL,
  source_page SMALLINT NULL,
  UNIQUE KEY uq_activity (source_table, source_row_id, entity_id),
  KEY idx_activity_person (person_id, activity_date),
  KEY idx_activity_party (party_id, year),
  CONSTRAINT fk_ia_entity FOREIGN KEY (entity_id) REFERENCES influence_entities (id) ON DELETE CASCADE,
  CONSTRAINT fk_ia_person FOREIGN KEY (person_id) REFERENCES people (id),
  CONSTRAINT fk_ia_party FOREIGN KEY (party_id) REFERENCES parties (id),
  CONSTRAINT fk_ia_source FOREIGN KEY (source_document_id) REFERENCES source_documents (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE OR REPLACE VIEW v_influence_entities AS
SELECT e.id, e.kind, e.name, e.category, e.category_basis, e.is_external, e.nzbn, e.company_number, e.review_status,
       COALESCE(SUM(CASE WHEN a.activity = 'party_donation' AND a.counts_in_total THEN a.amount END), 0) AS party_donations,
       COALESCE(SUM(CASE WHEN a.activity = 'candidate_donation' AND a.counts_in_total THEN a.amount END), 0) AS candidate_donations,
       COALESCE(SUM(CASE WHEN a.activity = 'party_loan' AND a.counts_in_total THEN a.amount END), 0) AS party_loans,
       COUNT(DISTINCT CASE WHEN a.activity = 'diary_contact' AND a.contact_kind = 'meeting' THEN a.source_row_id END) AS meetings,
       COUNT(DISTINCT CASE WHEN a.activity = 'diary_contact' AND a.contact_kind = 'event' THEN a.source_row_id END) AS events,
       COUNT(DISTINCT CASE WHEN a.activity = 'diary_contact' THEN a.person_id END) AS ministers_met,
       MIN(a.year) AS first_year, MAX(a.year) AS last_year
FROM influence_entities e JOIN influence_activity a ON a.entity_id = e.id
WHERE e.review_status <> 'rejected'
GROUP BY e.id;

CREATE OR REPLACE VIEW v_influence_politicians AS
SELECT p.person_id, p.name, pa.name AS party, el.name AS electorate, p.is_current_mp, p.was_mp_54, p.is_minister_54,
       p.first_election, p.last_election, p.elections_contested,
       COALESCE(SUM(CASE WHEN a.activity = 'candidate_donation' AND a.counts_in_total THEN a.amount END), 0) AS candidate_donations,
       COUNT(DISTINCT CASE WHEN a.activity = 'candidate_donation' THEN a.entity_id END) AS candidate_donors,
       COUNT(DISTINCT CASE WHEN a.activity = 'diary_contact' AND a.contact_kind = 'meeting' AND e.is_external THEN a.source_row_id END) AS external_meetings,
       COUNT(DISTINCT CASE WHEN a.activity = 'diary_contact' AND e.is_external THEN a.entity_id END) AS external_organisations
FROM politicians p
LEFT JOIN parties pa ON pa.id = p.party_id
LEFT JOIN electorates el ON el.id = p.electorate_id
LEFT JOIN influence_activity a ON a.person_id = p.person_id
LEFT JOIN influence_entities e ON e.id = a.entity_id
GROUP BY p.person_id;

-- Entities that gave to a party and also met a minister of that party.
-- A descriptive overlap: it says nothing about why either event happened.
CREATE OR REPLACE VIEW v_influence_overlap AS
SELECT e.id AS entity_id, e.name, e.category, e.review_status, pa.name AS party, d.donated, d.first_donation, d.last_donation,
       m.contacts, m.ministers, m.first_contact, m.last_contact
FROM influence_entities e
JOIN (SELECT entity_id, party_id, SUM(amount) AS donated, MIN(year) AS first_donation, MAX(year) AS last_donation FROM influence_activity
      WHERE activity IN ('party_donation','candidate_donation') AND counts_in_total GROUP BY entity_id, party_id) d ON d.entity_id = e.id
JOIN (SELECT entity_id, party_id, COUNT(DISTINCT source_row_id) AS contacts, COUNT(DISTINCT person_id) AS ministers,
             MIN(activity_date) AS first_contact, MAX(activity_date) AS last_contact
      FROM influence_activity WHERE activity = 'diary_contact' GROUP BY entity_id, party_id) m
  ON m.entity_id = e.id AND m.party_id = d.party_id
JOIN parties pa ON pa.id = d.party_id
WHERE e.is_external AND e.review_status <> 'rejected';
