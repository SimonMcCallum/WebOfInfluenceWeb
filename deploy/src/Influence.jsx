import React, { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { influenceApi, CATEGORY_NAMES, money, nm } from './influenceApi';
import InfluenceGraph from './InfluenceGraph.jsx';
import './Influence.css';

/**
 * Follow the money: every current MP, and for each one the companies they hold
 * interests in, the gifts and travel others paid for, the donations they took,
 * and (for ministers) who they met. Overlaps — an organisation that shows up in
 * more than one of those — are listed first, because that is where to look.
 */

const SORTS = {
  name: { label: 'Name', fn: (a, b) => a.last_name.localeCompare(b.last_name) },
  companies: { label: 'Company interests', fn: (a, b) => b.n_companies - a.n_companies },
  gifts: { label: 'Gifts & travel', fn: (a, b) => b.n_gifts_travel - a.n_gifts_travel },
  meetings: { label: 'Diary meetings', fn: (a, b) => b.n_meetings - a.n_meetings },
  donations: { label: 'Donations received', fn: (a, b) => b.donations_total - a.donations_total },
};

function ReviewBadge({ status }) {
  if (!status || status === 'confirmed') return null;
  return <span className={`badge badge-${status}`} title="Machine-extracted; not yet checked by a person">{status}</span>;
}

function SourceLink({ id, page }) {
  if (!id) return null;
  return (
    <a className="source-link" href={`#/influence/source/${id}`} title="Where this came from">
      src{page ? ` p.${page}` : ''}
    </a>
  );
}

function MpList({ mps, selected, onSelect }) {
  const [q, setQ] = useState('');
  const [party, setParty] = useState('');
  const [ministersOnly, setMinistersOnly] = useState(false);
  const [sort, setSort] = useState('companies');
  const parties = useMemo(() => [...new Set(mps.map((m) => m.party).filter(Boolean))].sort(), [mps]);
  const shown = mps
    .filter((m) => !q || `${m.first_name} ${m.last_name}`.toLowerCase().includes(q.toLowerCase()))
    .filter((m) => !party || m.party === party)
    .filter((m) => !ministersOnly || m.minister_rank)
    .sort(SORTS[sort].fn);
  return (
    <aside className="mp-list">
      <input className="inf-input" placeholder="Filter MPs…" value={q} onChange={(e) => setQ(e.target.value)} />
      <div className="mp-filters">
        <select className="inf-input" value={party} onChange={(e) => setParty(e.target.value)}>
          <option value="">All parties</option>
          {parties.map((p) => <option key={p}>{p}</option>)}
        </select>
        <select className="inf-input" value={sort} onChange={(e) => setSort(e.target.value)}>
          {Object.entries(SORTS).map(([k, s]) => <option key={k} value={k}>Sort: {s.label}</option>)}
        </select>
      </div>
      <label className="check"><input type="checkbox" checked={ministersOnly} onChange={(e) => setMinistersOnly(e.target.checked)} /> Ministers only</label>
      <div className="mp-count">{shown.length} of {mps.length} MPs</div>
      <ul>
        {shown.map((m) => (
          <li key={m.id}>
            <button className={`mp-row ${selected === m.id ? 'active' : ''}`} onClick={() => onSelect(m.id)}>
              <span className="mp-name">{nm(m)}</span>
              <span className="mp-meta">
                {m.party}{m.minister_rank ? ' · Minister' : ''}
              </span>
              <span className="mp-stats">
                <span title="Companies & business entities declared">{m.n_companies} cos</span>
                <span title="Gifts & sponsored travel (all years)">{m.n_gifts_travel} gifts/travel</span>
                {m.n_meetings > 0 && <span title="Diary meetings loaded">{m.n_meetings} meetings</span>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </aside>
  );
}

function Interests({ interests }) {
  const years = [...new Set(interests.map((i) => i.register_year))].sort((a, b) => b - a);
  const [year, setYear] = useState(years[0]);
  useEffect(() => setYear(years[0]), [interests]); // eslint-disable-line react-hooks/exhaustive-deps
  const rows = interests.filter((i) => i.register_year === year);
  const byCat = rows.reduce((acc, i) => ((acc[i.category_code] ||= []).push(i), acc), {});
  return (
    <section>
      <div className="section-head">
        <h3>Register of Pecuniary Interests</h3>
        <div className="year-tabs">
          {years.map((y) => (
            <button key={y} className={y === year ? 'active' : ''} onClick={() => setYear(y)}>{y}</button>
          ))}
        </div>
      </div>
      {rows.length === 0 && <p className="muted">No interests loaded for this person.</p>}
      {Object.entries(byCat).map(([cat, items]) => (
        <div key={cat} className="cat-block">
          <h4>{CATEGORY_NAMES[cat] || cat}</h4>
          <ul>
            {items.map((i) => (
              <li key={i.id}>
                {i.organization_id ? (
                  <Link to={`/influence?org=${i.organization_id}`} className="org-link">{i.counterparty_name}</Link>
                ) : (
                  <span>{i.counterparty_name || ''}</span>
                )}
                <span className="muted"> {i.raw_text.replace(i.counterparty_name || '\u0000', '').replace(/^\s*–\s*/, '— ')}</span>
                <ReviewBadge status={i.review_status} /> <SourceLink id={i.source_document_id} page={i.source_page} />
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

function Meetings({ meetings }) {
  const [q, setQ] = useState('');
  const shown = meetings.filter((m) => !q || `${m.title} ${m.with_text} ${m.organizations}`.toLowerCase().includes(q.toLowerCase()));
  if (!meetings.length) return null;
  return (
    <section>
      <div className="section-head">
        <h3>Ministerial diary ({meetings.length} entries)</h3>
        <input className="inf-input narrow" placeholder="Search meetings…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <div className="table-wrap">
        <table className="inf-table">
          <thead><tr><th>Date</th><th>Meeting</th><th>With</th><th>Portfolio</th><th></th></tr></thead>
          <tbody>
            {shown.slice(0, 400).map((m) => (
              <tr key={m.id}>
                <td className="nowrap">{m.date}</td>
                <td>{m.type ? <span className="type-tag">{m.type}</span> : null} {m.title}</td>
                <td>{m.with_text}{m.organizations ? <div className="orgs">{m.organizations}</div> : null}</td>
                <td>{m.portfolio}</td>
                <td><SourceLink id={m.source_document_id} page={m.source_page} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Money({ donations }) {
  if (!donations.length) return null;
  const total = donations.reduce((s, d) => s + Number(d.amount), 0);
  return (
    <section>
      <h3>Candidate donations received ({money(total)})</h3>
      <div className="table-wrap">
        <table className="inf-table">
          <thead><tr><th>Year</th><th>Donor</th><th className="num">Amount</th></tr></thead>
          <tbody>
            {donations.map((d, i) => (
              <tr key={i}>
                <td>{d.year}</td>
                <td>{d.organization_id ? <Link to={`/influence?org=${d.organization_id}`}>{d.donor_name}</Link> : d.donor_name}</td>
                <td className="num">{money(d.amount)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function PersonPanel({ id }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const [hops, setHops] = useState(1);
  useEffect(() => {
    setData(null);
    setErr('');
    influenceApi('/influence/person', { id }).then(setData).catch((e) => setErr(e.message));
  }, [id]);
  if (err) return <div className="error">{err}</div>;
  if (!data) return <div className="muted pad">Loading…</div>;
  const { person, memberships, roles, overlaps } = data;
  const m = memberships[0];
  return (
    <div className="person-panel">
      <header className="person-head">
        <h2>{nm(person)}</h2>
        {m && <div className="muted">{m.party} · {m.electorate || 'List MP'} · {m.parliament_no}th Parliament</div>}
        {roles.length > 0 && (
          <div className="roles">
            {roles.map((r, i) => <span key={i} className="role-chip">{r.role_title} {r.portfolio !== r.role_title ? r.portfolio : ''}</span>)}
          </div>
        )}
      </header>

      {overlaps.length > 0 && (
        <section className="overlaps">
          <h3>Where the threads cross</h3>
          <p className="muted">Organisations tied to this person in more than one way — declared interest, diary meeting, donation, company office.</p>
          <ul>
            {overlaps.map((o) => (
              <li key={o.id}>
                <Link to={`/influence?org=${o.id}`}>{o.name}</Link>{' '}
                <span className="muted">
                  {[o.interest_links > 0 && `declared interest (${o.years})`,
                    o.meetings > 0 && `met ×${o.meetings}`,
                    o.donations > 0 && `donated ${money(o.donated)}`,
                    o.company_roles > 0 && 'director/shareholder'].filter(Boolean).join(' · ')}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section>
        <div className="section-head">
          <h3>Network</h3>
          <div className="year-tabs">
            <button className={hops === 1 ? 'active' : ''} onClick={() => setHops(1)}>Direct ties</button>
            <button className={hops === 2 ? 'active' : ''} onClick={() => setHops(2)}>+ others tied to the same organisations</button>
          </div>
        </div>
        <InfluenceGraph personId={id} hops={hops} />
      </section>

      <Interests interests={data.interests} />
      <Meetings meetings={data.meetings} />
      <Money donations={data.donations} />
    </div>
  );
}

function OrgPanel({ id }) {
  const [d, setD] = useState(null);
  useEffect(() => { influenceApi('/influence/organization', { id }).then(setD).catch(() => setD(false)); }, [id]);
  if (d === false) return <div className="error">Organisation not found</div>;
  if (!d) return <div className="muted pad">Loading…</div>;
  return (
    <div className="person-panel">
      <header className="person-head">
        <h2>{d.org.name}</h2>
        <div className="muted">{[d.org.entity_type, d.org.nzbn && `NZBN ${d.org.nzbn}`].filter(Boolean).join(' · ')}</div>
        {d.securities.map((s) => <span key={s.id} className="role-chip">{s.exchange}:{s.ticker}</span>)}
      </header>
      {d.declared_by.length > 0 && (
        <section><h3>MPs declaring an interest</h3><ul>
          {d.declared_by.map((r, i) => (
            <li key={i}><Link to={`/influence?person=${r.person_id}`}>{nm(r)}</Link>{' '}
              <span className="muted">{r.register_year} · {CATEGORY_NAMES[r.category_code] || r.category_code} — {r.raw_text}</span> <ReviewBadge status={r.review_status} /></li>
          ))}</ul></section>
      )}
      {d.meetings.length > 0 && (
        <section><h3>Ministerial meetings</h3><ul>
          {d.meetings.map((r) => (
            <li key={r.id}>{r.date} · <Link to={`/influence?person=${r.minister_person_id}`}>{nm(r)}</Link>{' '}
              <span className="muted">{r.title} ({r.portfolio})</span> <ReviewBadge status={r.review_status} /></li>
          ))}</ul></section>
      )}
      {(d.donations.length > 0 || d.party_donations.length > 0) && (
        <section><h3>Political donations</h3><ul>
          {d.donations.map((r, i) => <li key={i}>{r.year} · {money(r.amount)} → <Link to={`/influence?person=${r.candidate_person_id}`}>{nm(r)}</Link></li>)}
          {d.party_donations.map((r, i) => <li key={`p${i}`}>{r.year} · {money(r.amount)} → {r.party} ({r.kind})</li>)}
        </ul></section>
      )}
      {d.officers.length > 0 && (
        <section><h3>Directors & shareholders</h3><ul>
          {d.officers.map((r, i) => (
            <li key={i}>{r.person_id ? <Link to={`/influence?person=${r.person_id}`}>{r.holder_raw_name}</Link> : r.holder_raw_name}{' '}
              <span className="muted">{r.role}{r.share_pct ? ` ${r.share_pct}%` : ''}</span> <ReviewBadge status={r.review_status} /></li>
          ))}</ul></section>
      )}
    </div>
  );
}

export default function Influence() {
  const [params, setParams] = useSearchParams();
  const [mps, setMps] = useState([]);
  const [search, setSearch] = useState('');
  const [hits, setHits] = useState(null);
  const personId = params.get('person') ? Number(params.get('person')) : null;
  const orgId = params.get('org') ? Number(params.get('org')) : null;

  useEffect(() => { influenceApi('/influence/mps').then((d) => setMps(d.mps)).catch(() => setMps([])); }, []);
  useEffect(() => {
    if (search.trim().length < 2) { setHits(null); return; }
    const t = setTimeout(() => influenceApi('/influence/search', { q: search }).then(setHits).catch(() => {}), 250);
    return () => clearTimeout(t);
  }, [search]);

  return (
    <div className="influence">
      <header className="inf-header">
        <Link to="/research" className="back">← Research home</Link>
        <h1>Follow the money</h1>
        <div className="global-search">
          <input className="inf-input" placeholder="Search any person or organisation…" value={search} onChange={(e) => setSearch(e.target.value)} />
          {hits && (
            <div className="search-hits">
              {hits.people.map((p) => (
                <button key={`p${p.id}`} onClick={() => { setParams({ person: p.id }); setSearch(''); }}>
                  {nm(p)}{p.is_mp ? ' (MP)' : ''}
                </button>
              ))}
              {hits.organizations.map((o) => (
                <button key={`o${o.id}`} onClick={() => { setParams({ org: o.id }); setSearch(''); }}>
                  {o.name} <span className="muted">{o.n_interests} interests · {o.n_meetings} meetings</span>
                </button>
              ))}
              {!hits.people.length && !hits.organizations.length && <div className="muted pad">No matches</div>}
            </div>
          )}
        </div>
      </header>
      <p className="caveat">
        Ties shown here are disclosures and records, not evidence of wrongdoing. Machine-extracted links are marked
        <span className="badge badge-unreviewed">unreviewed</span> until a person checks them; every item links to its source document.
      </p>
      <div className="inf-body">
        <MpList mps={mps} selected={personId} onSelect={(id) => setParams({ person: id })} />
        <main className="inf-main">
          {orgId ? <OrgPanel id={orgId} /> : personId ? <PersonPanel id={personId} /> : (
            <div className="empty">
              <h2>Pick an MP</h2>
              <p className="muted">Sort the list by company interests, gifts and travel, or diary meetings to see who has the most ties.</p>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
