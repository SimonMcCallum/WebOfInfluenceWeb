<?php
declare(strict_types=1);

/**
 * Web of Influence — "follow the money" API.
 *
 * Read endpoints (public GET):
 *   /influence/mps                         current MPs with headline counts
 *   /influence/person?id=                  one person's full web: roles, interests, meetings, money
 *   /influence/organization?id=            everyone tied to one organisation
 *   /influence/graph?person_id=&hops=1|2   nodes + edges for the network view
 *   /influence/search?q=                   people + organisations by name
 *   /influence/source?id=                  provenance of one source document
 *
 * Human verification (editor+, enforced by auth_gate_request for non-GET):
 *   GET  /influence/review?status=open&type=   queue of entity matches / extractions
 *   POST /influence/review/resolve              {id, action: accept|reject|skip|edit, resolution?}
 *
 * Every fact returned carries source_document_id and review_status so the UI
 * can show where it came from and whether a person has checked it.
 */

function influence_dispatch(string $method, string $route): void {
  if (strpos($route, '/influence') !== 0) return;
  if ($method === 'GET'  && $route === '/influence/mps') influence_mps();
  if ($method === 'GET'  && $route === '/influence/person') influence_person();
  if ($method === 'GET'  && $route === '/influence/organization') influence_organization();
  if ($method === 'GET'  && $route === '/influence/graph') influence_graph();
  if ($method === 'GET'  && $route === '/influence/search') influence_search();
  if ($method === 'GET'  && $route === '/influence/source') influence_source();
  if ($method === 'GET'  && $route === '/influence/review') { auth_require_role('editor'); influence_review_list(); }
  if ($method === 'POST' && $route === '/influence/review/resolve') influence_review_resolve();
  json_response(['error' => 'Not found', 'route' => $route], 404);
}

function q_all(string $sql, array $args = []): array {
  $st = pdo()->prepare($sql);
  $st->execute($args);
  return $st->fetchAll();
}

function q_one(string $sql, array $args = []): ?array {
  $rows = q_all($sql, $args);
  return $rows[0] ?? null;
}

function int_param(string $name): int {
  $v = $_GET[$name] ?? '';
  if (!preg_match('/^\d+$/', (string)$v)) json_response(['error' => "$name must be an integer"], 400);
  return (int)$v;
}

const PARLIAMENT_NO = 54;

/** GET /influence/mps */
function influence_mps(): void {
  $rows = q_all("
    SELECT p.id, p.first_name, p.last_name, pa.name AS party, e.name AS electorate, pm.is_list,
           (SELECT GROUP_CONCAT(DISTINCT mr.rank_group) FROM ministerial_roles mr WHERE mr.person_id = p.id AND mr.end_date IS NULL) AS minister_rank,
           (SELECT COUNT(*) FROM ministerial_roles mr WHERE mr.person_id = p.id AND mr.end_date IS NULL) AS n_portfolios,
           (SELECT COUNT(*) FROM interest_declarations i WHERE i.person_id = p.id
              AND i.register_year = (SELECT MAX(register_year) FROM interest_declarations)) AS n_interests,
           (SELECT COUNT(DISTINCT i.organization_id) FROM interest_declarations i WHERE i.person_id = p.id
              AND i.category_code IN ('company_directorships','other_companies')) AS n_companies,
           (SELECT COUNT(*) FROM interest_declarations i WHERE i.person_id = p.id AND i.category_code IN ('gifts','overseas_travel')) AS n_gifts_travel,
           (SELECT COUNT(*) FROM meetings m WHERE m.minister_person_id = p.id) AS n_meetings,
           (SELECT COALESCE(SUM(d.amount),0) FROM donations d WHERE d.candidate_person_id = p.id) AS donations_total
    FROM parliament_memberships pm
    JOIN people p ON p.id = pm.person_id
    LEFT JOIN parties pa ON pa.id = pm.party_id
    LEFT JOIN electorates e ON e.id = pm.electorate_id
    WHERE pm.parliament_no = ? AND pm.end_date IS NULL
    ORDER BY p.last_name, p.first_name", [PARLIAMENT_NO]);
  json_response(['parliament' => PARLIAMENT_NO, 'count' => count($rows), 'mps' => $rows]);
}

/** GET /influence/person?id= */
function influence_person(): void {
  $id = int_param('id');
  $person = q_one("SELECT id, first_name, last_name, also_known_as, wikipedia_title FROM people WHERE id = ?", [$id]);
  if (!$person) json_response(['error' => 'person not found'], 404);

  $memberships = q_all("
    SELECT pm.parliament_no, pa.name AS party, e.name AS electorate, pm.is_list, pm.start_date, pm.end_date
    FROM parliament_memberships pm LEFT JOIN parties pa ON pa.id = pm.party_id
    LEFT JOIN electorates e ON e.id = pm.electorate_id WHERE pm.person_id = ? ORDER BY pm.parliament_no DESC", [$id]);
  $roles = q_all("SELECT portfolio, role_title, rank_group, start_date, end_date, source_document_id
                  FROM ministerial_roles WHERE person_id = ? ORDER BY rank_group, portfolio", [$id]);
  $interests = q_all("
    SELECT i.id, i.register_year, i.category_code, i.category_label, i.raw_text, i.counterparty_name, i.activity,
           i.organization_id, o.name AS organization_name, i.source_document_id, i.source_page, i.review_status
    FROM interest_declarations i LEFT JOIN organizations o ON o.id = i.organization_id
    WHERE i.person_id = ? ORDER BY i.register_year DESC, i.category_code, i.id", [$id]);
  $meetings = q_all("
    SELECT m.id, m.date, m.start_time, m.type, m.title, m.location, m.with_text, m.portfolio,
           m.source_document_id, m.source_page,
           (SELECT GROUP_CONCAT(DISTINCT o.name SEPARATOR '; ') FROM meeting_participants mp
              JOIN organizations o ON o.id = mp.organization_id WHERE mp.meeting_id = m.id) AS organizations
    FROM meetings m WHERE m.minister_person_id = ? ORDER BY m.date DESC, m.start_time DESC LIMIT 2000", [$id]);
  $donations = q_all("
    SELECT d.year, d.date, d.amount, d.donor_id,
           COALESCE(NULLIF(dn.org_name,''), TRIM(CONCAT(COALESCE(dn.first_name,''),' ',COALESCE(dn.last_name,'')))) AS donor_name,
           dn.organization_id, d.source_document_id
    FROM donations d JOIN donors dn ON dn.id = d.donor_id
    WHERE d.candidate_person_id = ? ORDER BY d.year DESC, d.amount DESC", [$id]);
  $company_roles = q_all("
    SELECT cr.role, cr.organization_id, o.name AS organization_name, cr.share_pct, cr.appointed_date, cr.ceased_date,
           cr.review_status, cr.source_document_id
    FROM company_roles cr JOIN organizations o ON o.id = cr.organization_id WHERE cr.person_id = ?", [$id]);
  $holdings = q_all("
    SELECT hd.disclosure_type, s.exchange, s.ticker, s.name AS security_name, hd.transaction_date,
           hd.transaction_kind, hd.units_after, hd.consideration_nzd, hd.review_status, hd.source_document_id
    FROM holding_disclosures hd JOIN securities s ON s.id = hd.security_id
    WHERE hd.person_id = ? ORDER BY hd.transaction_date DESC", [$id]);
  // Organisations tied to this person in more than one KIND of way (declared interest, diary meeting,
  // donation, company office) — the overlaps worth a look. Several interest categories alone don't count.
  $overlaps = q_all("
    SELECT o.id, o.name,
      SUM(t.kind = 'interest') AS interest_links, GROUP_CONCAT(DISTINCT t.yr ORDER BY t.yr) AS years,
      SUM(t.kind = 'meeting') AS meetings, SUM(t.kind = 'donation') AS donations,
      SUM(t.kind = 'company') AS company_roles, SUM(CASE WHEN t.kind = 'donation' THEN t.amount ELSE 0 END) AS donated
    FROM (
      SELECT 'interest' AS kind, organization_id AS org_id, register_year AS yr, NULL AS amount
        FROM interest_declarations WHERE person_id = ? AND organization_id IS NOT NULL
      UNION ALL SELECT 'meeting', mp.organization_id, YEAR(m.date), NULL
        FROM meetings m JOIN meeting_participants mp ON mp.meeting_id = m.id
       WHERE m.minister_person_id = ? AND mp.organization_id IS NOT NULL
      UNION ALL SELECT 'donation', dn.organization_id, CAST(d.year AS UNSIGNED), d.amount
        FROM donations d JOIN donors dn ON dn.id = d.donor_id
       WHERE d.candidate_person_id = ? AND dn.organization_id IS NOT NULL
      UNION ALL SELECT 'company', cr.organization_id, YEAR(cr.appointed_date), NULL
        FROM company_roles cr WHERE cr.person_id = ?
    ) t JOIN organizations o ON o.id = t.org_id
    GROUP BY o.id HAVING COUNT(DISTINCT t.kind) > 1
    ORDER BY donated DESC, meetings DESC, interest_links DESC", [$id, $id, $id, $id]);

  json_response(compact('person', 'memberships', 'roles', 'interests', 'meetings', 'donations',
                        'company_roles', 'holdings', 'overlaps'));
}

/** GET /influence/organization?id= */
function influence_organization(): void {
  $id = int_param('id');
  $org = q_one("SELECT id, name, nzbn, company_number, entity_type, anzsic_code, status, website FROM organizations WHERE id = ?", [$id]);
  if (!$org) json_response(['error' => 'organization not found'], 404);
  $aliases = q_all("SELECT alias FROM organization_aliases WHERE organization_id = ?", [$id]);
  $declared_by = q_all("
    SELECT i.person_id, p.first_name, p.last_name, i.register_year, i.category_code, i.raw_text, i.review_status, i.source_document_id
    FROM interest_declarations i JOIN people p ON p.id = i.person_id
    WHERE i.organization_id = ? ORDER BY i.register_year DESC", [$id]);
  $meetings = q_all("
    SELECT m.id, m.date, m.title, m.portfolio, m.minister_person_id, p.first_name, p.last_name, mp.raw_name,
           mp.review_status, m.source_document_id
    FROM meeting_participants mp JOIN meetings m ON m.id = mp.meeting_id JOIN people p ON p.id = m.minister_person_id
    WHERE mp.organization_id = ? ORDER BY m.date DESC", [$id]);
  $donations = q_all("
    SELECT d.year, d.amount, d.candidate_person_id, p.first_name, p.last_name
    FROM donors dn JOIN donations d ON d.donor_id = dn.id JOIN people p ON p.id = d.candidate_person_id
    WHERE dn.organization_id = ? ORDER BY d.year DESC", [$id]);
  $party_donations = q_all("
    SELECT pd.year, pd.amount, pd.kind, pa.name AS party
    FROM donors dn JOIN party_donations pd ON pd.donor_id = dn.id JOIN parties pa ON pa.id = pd.party_id
    WHERE dn.organization_id = ? ORDER BY pd.year DESC", [$id]);
  $officers = q_all("
    SELECT cr.role, cr.holder_raw_name, cr.person_id, cr.share_pct, cr.appointed_date, cr.ceased_date, cr.review_status
    FROM company_roles cr WHERE cr.organization_id = ? ORDER BY cr.role, cr.holder_raw_name", [$id]);
  $securities = q_all("SELECT id, exchange, ticker, name FROM securities WHERE organization_id = ?", [$id]);
  json_response(compact('org', 'aliases', 'declared_by', 'meetings', 'donations', 'party_donations', 'officers', 'securities'));
}

/**
 * GET /influence/graph?person_id=&hops=1|2&min_year=
 * hop 1: the person's direct edges. hop 2: other people tied to the same
 * organisations (e.g. a minister who met a company an MP is a director of).
 */
function influence_graph(): void {
  $pid = int_param('person_id');
  $hops = min(2, max(1, (int)($_GET['hops'] ?? 1)));
  $minYear = (int)($_GET['min_year'] ?? 2020);

  $edges = q_all("
    SELECT edge_type, src_type, src_id, dst_type, dst_id, SUM(COALESCE(amount,0)) AS amount, COUNT(*) AS n,
           MIN(review_status) AS review_status, MAX(year) AS last_year
    FROM v_influence_edges
    WHERE src_type = 'person' AND src_id = ? AND (year IS NULL OR year >= ?)
    GROUP BY edge_type, src_type, src_id, dst_type, dst_id", [$pid, $minYear]);
  // Donations point donor → person; fold them in as person ← donor(org) edges.
  $donorEdges = q_all("
    SELECT 'candidate_donation' AS edge_type, 'organization' AS src_type, dn.organization_id AS src_id,
           'person' AS dst_type, d.candidate_person_id AS dst_id, SUM(d.amount) AS amount, COUNT(*) AS n,
           'confirmed' AS review_status, MAX(d.year) AS last_year
    FROM donations d JOIN donors dn ON dn.id = d.donor_id
    WHERE d.candidate_person_id = ? AND dn.organization_id IS NOT NULL
    GROUP BY dn.organization_id", [$pid]);
  $edges = array_merge($edges, $donorEdges);

  $orgIds = [];
  foreach ($edges as $e) {
    if ($e['dst_type'] === 'organization') $orgIds[(int)$e['dst_id']] = true;
    if ($e['src_type'] === 'organization') $orgIds[(int)$e['src_id']] = true;
  }
  if ($hops === 2 && $orgIds) {
    $in = implode(',', array_map('intval', array_keys($orgIds)));
    $second = q_all("
      SELECT edge_type, src_type, src_id, dst_type, dst_id, SUM(COALESCE(amount,0)) AS amount, COUNT(*) AS n,
             MIN(review_status) AS review_status, MAX(year) AS last_year
      FROM v_influence_edges
      WHERE src_type = 'person' AND src_id <> ? AND dst_type = 'organization' AND dst_id IN ($in)
        AND (year IS NULL OR year >= ?)
        -- KiwiSaver providers, mortgage lenders and fund managers tie half the House together; not a signal
        AND edge_type NOT IN ('interest:retirement_schemes','interest:debts_owed_by_member','interest:investment_schemes',
                              'interest:real_property')
      GROUP BY edge_type, src_type, src_id, dst_type, dst_id LIMIT 600", [$pid, $minYear]);
    $edges = array_merge($edges, $second);
  }

  $people = [$pid => true];
  foreach ($edges as $e) {
    foreach (['src', 'dst'] as $s) {
      if ($e["{$s}_type"] === 'person') $people[(int)$e["{$s}_id"]] = true;
      if ($e["{$s}_type"] === 'organization') $orgIds[(int)$e["{$s}_id"]] = true;
    }
  }
  $nodes = [];
  if ($people) {
    $in = implode(',', array_map('intval', array_keys($people)));
    foreach (q_all("
        SELECT p.id, p.first_name, p.last_name, pa.name AS party,
               EXISTS(SELECT 1 FROM ministerial_roles mr WHERE mr.person_id = p.id AND mr.end_date IS NULL) AS is_minister,
               EXISTS(SELECT 1 FROM parliament_memberships pm WHERE pm.person_id = p.id AND pm.parliament_no = " . PARLIAMENT_NO . ") AS is_mp
        FROM people p
        LEFT JOIN parliament_memberships pm ON pm.person_id = p.id AND pm.parliament_no = " . PARLIAMENT_NO . "
        LEFT JOIN parties pa ON pa.id = pm.party_id
        WHERE p.id IN ($in)") as $r) {
      $nodes[] = ['id' => "person:{$r['id']}", 'type' => 'person', 'label' => trim("{$r['first_name']} {$r['last_name']}"),
                  'party' => $r['party'], 'is_minister' => (bool)$r['is_minister'], 'is_mp' => (bool)$r['is_mp'],
                  'focus' => (int)$r['id'] === $pid];
    }
  }
  if ($orgIds) {
    $in = implode(',', array_map('intval', array_keys($orgIds)));
    foreach (q_all("SELECT id, name, entity_type FROM organizations WHERE id IN ($in)") as $r) {
      $nodes[] = ['id' => "organization:{$r['id']}", 'type' => 'organization', 'label' => $r['name'],
                  'entity_type' => $r['entity_type']];
    }
  }
  $links = array_map(fn($e) => [
    'source' => "{$e['src_type']}:{$e['src_id']}", 'target' => "{$e['dst_type']}:{$e['dst_id']}",
    'type' => $e['edge_type'], 'amount' => (float)$e['amount'], 'count' => (int)$e['n'],
    'review_status' => $e['review_status'], 'last_year' => $e['last_year'],
  ], $edges);
  json_response(['nodes' => $nodes, 'links' => $links]);
}

/** GET /influence/search?q= */
function influence_search(): void {
  $q = trim((string)($_GET['q'] ?? ''));
  if (mb_strlen($q) < 2) json_response(['people' => [], 'organizations' => []]);
  $like = '%' . str_replace(['%', '_'], ['\\%', '\\_'], $q) . '%';
  $people = q_all("
    SELECT p.id, p.first_name, p.last_name,
           EXISTS(SELECT 1 FROM parliament_memberships pm WHERE pm.person_id = p.id AND pm.parliament_no = " . PARLIAMENT_NO . ") AS is_mp
    FROM people p WHERE CONCAT(p.first_name, ' ', p.last_name) LIKE ? OR p.also_known_as LIKE ?
    ORDER BY is_mp DESC, p.last_name LIMIT 25", [$like, $like]);
  $orgs = q_all("
    SELECT o.id, o.name, o.entity_type,
           (SELECT COUNT(*) FROM interest_declarations i WHERE i.organization_id = o.id) AS n_interests,
           (SELECT COUNT(*) FROM meeting_participants mp WHERE mp.organization_id = o.id) AS n_meetings
    FROM organizations o WHERE o.name LIKE ?
       OR o.id IN (SELECT organization_id FROM organization_aliases WHERE alias LIKE ?)
    ORDER BY n_interests + n_meetings DESC LIMIT 25", [$like, $like]);
  json_response(['people' => $people, 'organizations' => $orgs]);
}

/** GET /influence/source?id= */
function influence_source(): void {
  $id = int_param('id');
  $doc = q_one("SELECT id, source_id, url, title, sha256, content_type, bytes, published_date, period_start,
                       period_end, fetched_at, parse_status FROM source_documents WHERE id = ?", [$id]);
  if (!$doc) json_response(['error' => 'source not found'], 404);
  json_response(['source' => $doc]);
}

/** GET /influence/review */
function influence_review_list(): void {
  $status = $_GET['status'] ?? 'open';
  $type = $_GET['type'] ?? '';
  $args = [$status];
  $sql = "SELECT id, task_type, subject_table, subject_id, title, payload, suggestion, status, priority, created_at
          FROM review_tasks WHERE status = ?";
  if ($type !== '') { $sql .= " AND task_type = ?"; $args[] = $type; }
  $sql .= " ORDER BY priority, id LIMIT 200";
  $rows = q_all($sql, $args);
  foreach ($rows as &$r) {
    $r['payload'] = json_decode($r['payload'] ?? 'null', true);
    $r['suggestion'] = json_decode($r['suggestion'] ?? 'null', true);
  }
  $counts = q_all("SELECT task_type, status, COUNT(*) n FROM review_tasks GROUP BY task_type, status");
  json_response(['tasks' => $rows, 'counts' => $counts]);
}

/**
 * Re-point every reference from one person to another, then delete the
 * duplicate only if nothing still refers to it (unique keys can block a move,
 * e.g. both rows having a 2023 candidate_overview — those need a human).
 */
function influence_merge_people(int $keep, int $dupe): array {
  $refs = [
    ['donations', 'candidate_person_id'], ['candidate_overview', 'people_id'], ['meetings', 'minister_person_id'],
    ['events', 'host_person_id'], ['interest_declarations', 'person_id'], ['interest_declarations', 'counterparty_person_id'],
    ['parliament_memberships', 'person_id'], ['ministerial_roles', 'person_id'], ['company_roles', 'person_id'],
    ['meeting_participants', 'person_id'], ['holding_disclosures', 'person_id'], ['policy_items', 'responsible_person_id'],
    ['policy_votes', 'person_id'], ['alignment_scores', 'person_id'],
  ];
  $pdo = pdo();
  $left = [];
  foreach ($refs as [$t, $c]) {
    if (!table_exists($t)) continue;
    $pdo->prepare("UPDATE IGNORE `$t` SET `$c` = ? WHERE `$c` = ?")->execute([$keep, $dupe]);
    $st = $pdo->prepare("SELECT COUNT(*) FROM `$t` WHERE `$c` = ?");
    $st->execute([$dupe]);
    if ((int)$st->fetchColumn() > 0) $left[] = "$t.$c";
  }
  $d = q_one("SELECT first_name, last_name, also_known_as FROM people WHERE id = ?", [$dupe]);
  if ($d) {
    $alias = trim("{$d['first_name']} {$d['last_name']}");
    $pdo->prepare("UPDATE people SET also_known_as = TRIM(BOTH ',' FROM CONCAT_WS(',', also_known_as, ?)) WHERE id = ?")
        ->execute([$alias, $keep]);
  }
  if (!$left) $pdo->prepare("DELETE FROM people WHERE id = ?")->execute([$dupe]);
  return ['merged' => $dupe, 'into' => $keep, 'blocked_by' => $left];
}

/** POST /influence/review/resolve  {id, action, resolution} */
function influence_review_resolve(): void {
  $user = auth_require_role('editor');
  $body = json_decode(file_get_contents('php://input') ?: '', true) ?: $_POST;
  $id = (int)($body['id'] ?? 0);
  $action = (string)($body['action'] ?? '');
  $resolution = $body['resolution'] ?? null;
  $task = q_one("SELECT * FROM review_tasks WHERE id = ?", [$id]);
  if (!$task) json_response(['error' => 'task not found'], 404);
  if (!in_array($action, ['accept', 'reject', 'skip', 'edit'], true)) json_response(['error' => 'bad action'], 400);

  $suggestion = json_decode($task['suggestion'] ?? 'null', true) ?: [];
  $effect = null;
  $pdo = pdo();
  $pdo->beginTransaction();
  try {
    $apply = $action === 'accept' ? $suggestion : ($action === 'edit' ? (array)$resolution : null);
    if ($apply) {
      switch ($apply['action'] ?? '') {
        case 'merge':
          $effect = [];
          foreach ((array)($apply['merge'] ?? []) as $dupe) {
            $effect[] = influence_merge_people((int)$apply['keep'], (int)$dupe);
          }
          break;
        case 'merge_or_keep':
          if (!empty($apply['keep']) && !empty($apply['new_id'])) {
            $effect = influence_merge_people((int)$apply['keep'], (int)$apply['new_id']);
          }
          break;
        case 'confirm_alias':
          $pdo->prepare("INSERT IGNORE INTO organization_aliases (organization_id, alias, normalized_alias, source)
                         VALUES (?, ?, LOWER(?), 'review')")
              ->execute([(int)$apply['organization_id'], $apply['alias'], $apply['alias']]);
          break;
        case 'set_minister':
        case 'confirm_minister':
          if (!empty($apply['person_id']) && $task['subject_table'] === 'source_documents') {
            $pdo->prepare("UPDATE meetings SET minister_person_id = ? WHERE source_document_id = ?")
                ->execute([(int)$apply['person_id'], (int)$task['subject_id']]);
          }
          break;
      }
    }
    $status = ['accept' => 'accepted', 'reject' => 'rejected', 'skip' => 'skipped', 'edit' => 'edited'][$action];
    $pdo->prepare("UPDATE review_tasks SET status = ?, resolved_by = ?, resolved_at = NOW(), resolution = ? WHERE id = ?")
        ->execute([$status, $user['email'] ?? 'unknown', json_encode(['action' => $action, 'applied' => $apply, 'effect' => $effect]), $id]);
    $pdo->commit();
  } catch (Throwable $e) {
    $pdo->rollBack();
    json_response(['error' => $e->getMessage()], 500);
  }
  json_response(['ok' => true, 'status' => $status, 'effect' => $effect]);
}
