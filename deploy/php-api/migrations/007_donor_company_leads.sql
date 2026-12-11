-- Leads from individual donors to companies, on the strength of a shared name only.
--
-- A row says "someone with this donor's name is or was a director, officer or
-- shareholder of this company". It does not say they are the same person. Nothing
-- here is added to any total, and nothing should be published until a person has
-- confirmed it. `woi influence build` refreshes the rows and keeps review decisions.

CREATE TABLE IF NOT EXISTS donor_company_leads (
  id INT AUTO_INCREMENT PRIMARY KEY,
  entity_id INT NOT NULL COMMENT 'the individual donor',
  organization_id INT NOT NULL COMMENT 'the company',
  company_entity_id INT NULL COMMENT 'the same company in the influence register, if it donated or is in a diary',
  holder_names VARCHAR(512) NOT NULL COMMENT 'names as the company record gives them',
  roles VARCHAR(64) NOT NULL COMMENT 'director, officer, shareholder',
  name_agreement ENUM('middle_names_agree','first_and_last_only') NOT NULL,
  people_with_name SMALLINT NOT NULL COMMENT 'distinct holders in our company records who fit the donor name',
  timing ENUM('during','before','after','unknown') NOT NULL COMMENT 'role compared with the years of the donations',
  same_name_as_politician TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'donor shares a name with an MP or candidate, often the same person',
  review_status ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  built_at DATETIME NOT NULL,
  UNIQUE KEY uq_lead (entity_id, organization_id),
  CONSTRAINT fk_dcl_entity FOREIGN KEY (entity_id) REFERENCES influence_entities (id) ON DELETE CASCADE,
  CONSTRAINT fk_dcl_org FOREIGN KEY (organization_id) REFERENCES organizations (id) ON DELETE CASCADE,
  CONSTRAINT fk_dcl_company FOREIGN KEY (company_entity_id) REFERENCES influence_entities (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE OR REPLACE VIEW v_donor_company_leads AS
SELECT l.id AS lead_id, d.name AS donor, m.parties, m.donated, m.first_year, m.last_year,
       o.name AS company, l.holder_names, l.roles, l.name_agreement, l.people_with_name, l.timing, l.same_name_as_politician,
       c.name AS company_in_register, COALESCE(x.meetings, 0) AS company_meetings, COALESCE(x.events, 0) AS company_events,
       COALESCE(x.ministers, 0) AS company_ministers, COALESCE(x.own_donations, 0) AS company_donations, l.review_status
FROM donor_company_leads l
JOIN influence_entities d ON d.id = l.entity_id
JOIN organizations o ON o.id = l.organization_id
LEFT JOIN influence_entities c ON c.id = l.company_entity_id
JOIN (SELECT a.entity_id, GROUP_CONCAT(DISTINCT p.name ORDER BY p.name SEPARATOR ', ') AS parties,
             SUM(CASE WHEN a.counts_in_total AND a.activity IN ('party_donation','candidate_donation') THEN a.amount ELSE 0 END) AS donated,
             MIN(a.year) AS first_year, MAX(a.year) AS last_year
      FROM influence_activity a LEFT JOIN parties p ON p.id = a.party_id GROUP BY a.entity_id) m ON m.entity_id = l.entity_id
LEFT JOIN (SELECT entity_id, COUNT(DISTINCT CASE WHEN activity = 'diary_contact' AND contact_kind = 'meeting' THEN source_row_id END) AS meetings,
                  COUNT(DISTINCT CASE WHEN activity = 'diary_contact' AND contact_kind = 'event' THEN source_row_id END) AS events,
                  COUNT(DISTINCT CASE WHEN activity = 'diary_contact' THEN person_id END) AS ministers,
                  SUM(CASE WHEN activity IN ('party_donation','candidate_donation') AND counts_in_total THEN amount ELSE 0 END) AS own_donations
           FROM influence_activity GROUP BY entity_id) x ON x.entity_id = l.company_entity_id
WHERE l.review_status <> 'rejected' AND d.review_status <> 'rejected';
