-- Web of Influence — migration 005: party donation returns in detail
--
-- pipeline/woi/parse/ec.py loads the Electoral Commission's party annual
-- returns and the over-$20,000 (election-year) donation notices into
-- party_donations. This adds what that needs to stay traceable:
--
--   part              form part the row came from (A itemised donations,
--                     C anonymous, D overseas, F protected source, G other
--                     donations up to the threshold, H loans)
--   is_aggregate      1 = a part total from the summary page (or a
--                     "continues on attached schedule" carry-forward), not
--                     one donor's money
--   superseded        1 = an amended return for the same party-year was
--                     loaded; kept for history, excluded from the views
--   dates_text, via_name, has_contributions, source_page, extraction_method,
--   notes, review_status
--
-- Double counting. A donation over $20,000 in an election year is disclosed
-- first in a notice (return_type 'notice') and again, aggregated per donor,
-- in that year's annual return (return_type 'annual'). Both rows are kept;
-- the loader leaves a 'dedupe' review task when the amount or date agrees.
-- v_party_donations_preferred is the one place totals should come from: it
-- uses the annual return for any party-year that has one loaded and falls
-- back to notices only for party-years with no annual return yet (e.g. 2026
-- until the returns are published in May 2027). Loans are excluded.

ALTER TABLE party_donations
  MODIFY kind ENUM('donation','loan','contribution','anonymous','overseas','protected_source','other_small')
       NOT NULL DEFAULT 'donation',
  ADD COLUMN part              CHAR(1)      NULL COMMENT 'return form part: A,C,D,F,G,H',
  ADD COLUMN is_aggregate      TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1 = part total, not one donor',
  ADD COLUMN dates_text        VARCHAR(255) NULL COMMENT 'dates as written (aggregated donations list several)',
  ADD COLUMN via_name          VARCHAR(255) NULL COMMENT '"X Ltd via <person>": the person named',
  ADD COLUMN has_contributions TINYINT(1)   NULL COMMENT 'Part A: contains contributions over the threshold',
  ADD COLUMN source_page       SMALLINT     NULL,
  ADD COLUMN extraction_method VARCHAR(64)  NULL COMMENT 'pdf-text | ocr:<engine> | manual',
  ADD COLUMN superseded        TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1 = replaced by an amended return',
  ADD COLUMN notes             TEXT         NULL,
  ADD COLUMN review_status     ENUM('unreviewed','confirmed','edited','rejected') NOT NULL DEFAULT 'unreviewed',
  ADD KEY idx_pd_source (source_document_id),
  ADD KEY idx_pd_return (return_type, year);

-- The rows that count: annual returns where loaded, notices otherwise.
CREATE OR REPLACE VIEW v_party_donations_preferred AS
  SELECT pd.*
    FROM party_donations pd
   WHERE pd.superseded = 0
     AND pd.kind <> 'loan'
     AND pd.review_status <> 'rejected'
     AND (pd.return_type = 'annual'
          OR NOT EXISTS (SELECT 1 FROM party_donations a
                          WHERE a.party_id = pd.party_id AND a.year = pd.year
                            AND a.return_type = 'annual' AND a.superseded = 0));

CREATE OR REPLACE VIEW v_party_donation_totals AS
  SELECT p.party_id, p.year,
         MAX(p.return_type)                                                   AS basis,
         SUM(p.amount)                                                        AS total,
         SUM(CASE WHEN p.is_aggregate = 0 AND p.kind = 'donation' THEN p.amount ELSE 0 END) AS itemised,
         SUM(CASE WHEN p.kind = 'anonymous' THEN p.amount ELSE 0 END)         AS anonymous,
         SUM(CASE WHEN p.kind = 'overseas' THEN p.amount ELSE 0 END)          AS overseas,
         SUM(CASE WHEN p.kind = 'protected_source' THEN p.amount ELSE 0 END)  AS protected_source,
         SUM(CASE WHEN p.kind = 'other_small' THEN p.amount ELSE 0 END)       AS under_threshold,
         SUM(CASE WHEN p.is_aggregate = 0 AND p.donor_id IS NOT NULL THEN 1 ELSE 0 END) AS n_named
    FROM v_party_donations_preferred p
   GROUP BY p.party_id, p.year;

-- Same edge list as 001, but party donations come from the preferred view so
-- a notice and the annual-return row for the same money are not both drawn.
CREATE OR REPLACE VIEW v_influence_edges AS
  SELECT 'candidate_donation' AS edge_type,
         'donor' AS src_type, d.donor_id AS src_id,
         'person' AS dst_type, d.candidate_person_id AS dst_id,
         d.amount AS amount, d.date AS edge_date, CAST(d.year AS UNSIGNED) AS year,
         d.source_document_id AS source_document_id, 'confirmed' AS review_status
    FROM donations d
  UNION ALL
  SELECT 'party_donation', 'donor', pd.donor_id, 'party', pd.party_id,
         pd.amount, pd.date_received, pd.year, pd.source_document_id, pd.review_status
    FROM v_party_donations_preferred pd WHERE pd.donor_id IS NOT NULL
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
