import React, { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { influenceApi, nm } from './influenceApi';
import './Influence.css';

/**
 * Human verification queue. The pipeline never silently merges people or
 * trusts a fuzzy match: each guess lands here with its evidence and a
 * suggested resolution, and an editor accepts, rejects or skips it.
 */
export default function ReviewQueue() {
  const [type, setType] = useState('');
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(null);

  const load = () => influenceApi('/influence/review', type ? { type } : {}).then(setData).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, [type]); // eslint-disable-line react-hooks/exhaustive-deps

  const resolve = async (task, action, resolution) => {
    setBusy(task.id);
    try {
      await influenceApi('/influence/review/resolve', {}, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: task.id, action, resolution }),
      });
      setData((d) => ({ ...d, tasks: d.tasks.filter((t) => t.id !== task.id) }));
    } catch (e) {
      alert(e.message);
    } finally {
      setBusy(null);
    }
  };

  if (err) return <div className="influence pad"><p className="error">{err}</p><Link to="/login">Sign in as an editor</Link></div>;
  if (!data) return <div className="influence pad muted">Loading…</div>;
  const open = data.counts.filter((c) => c.status === 'open');
  return (
    <div className="influence">
      <header className="inf-header">
        <Link to="/influence" className="back">← Follow the money</Link>
        <h1>Review queue</h1>
        <select className="inf-input narrow" value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">All open ({open.reduce((s, c) => s + Number(c.n), 0)})</option>
          {open.map((c) => <option key={c.task_type} value={c.task_type}>{c.task_type} ({c.n})</option>)}
        </select>
      </header>
      <p className="caveat">Accepting a <b>merge</b> moves every record from the duplicate person onto the kept one and deletes the duplicate (blocked if two records would collide). Rejected matches are remembered.</p>
      <ul className="review-list">
        {data.tasks.map((t) => (
          <li key={t.id} className="review-item">
            <div className="review-title"><span className="type-tag">{t.task_type}</span> {t.title}</div>
            <ReviewContext task={t} />
            <div className="review-actions">
              <button disabled={busy === t.id} className="btn-accept" onClick={() => resolve(t, 'accept')}>Accept {describe(t.suggestion)}</button>
              <button disabled={busy === t.id} onClick={() => resolve(t, 'reject')}>Reject</button>
              <button disabled={busy === t.id} onClick={() => resolve(t, 'skip')}>Skip</button>
              {t.suggestion?.action === 'set_minister' && <SetMinister onSet={(pid) => resolve(t, 'edit', { action: 'set_minister', person_id: pid })} />}
            </div>
          </li>
        ))}
        {data.tasks.length === 0 && <li className="muted pad">Nothing waiting. 🎉</li>}
      </ul>
    </div>
  );
}

function describe(s) {
  if (!s) return '';
  if (s.action === 'merge') return `(keep #${s.keep}, merge ${s.merge.join(', ')})`;
  if (s.action === 'confirm_alias') return `("${s.alias}" is org #${s.organization_id})`;
  if (s.action === 'confirm_minister') return `(person #${s.person_id})`;
  if (s.action === 'confirm') return `(person #${s.person_id})`;
  return '';
}

function ReviewContext({ task }) {
  const p = task.payload || {};
  const ids = p.candidate_ids || [];
  return (
    <div className="review-context">
      {p.context && <div className="muted">Seen in: {p.context}</div>}
      {p.file && <div className="muted">File: {p.url ? <a href={p.url} target="_blank" rel="noreferrer">{p.file}</a> : p.file}</div>}
      {p.portfolios && <div className="muted">Portfolios: {p.portfolios.map(([k, n]) => `${k} (${n})`).join(', ')}</div>}
      {p.score && <div className="muted">Similarity score: {p.score}</div>}
      {ids.length > 0 && (
        <div>Compare: {ids.map((id) => <Link key={id} to={`/influence?person=${id}`} target="_blank" className="cmp">#{id}</Link>)}</div>
      )}
    </div>
  );
}

function SetMinister({ onSet }) {
  const [q, setQ] = useState('');
  const [hits, setHits] = useState([]);
  useEffect(() => {
    if (q.length < 2) return setHits([]);
    influenceApi('/influence/search', { q }).then((d) => setHits(d.people.filter((p) => p.is_mp)));
  }, [q]);
  return (
    <span className="set-minister">
      <input className="inf-input narrow" placeholder="…or type the minister" value={q} onChange={(e) => setQ(e.target.value)} />
      {hits.map((h) => <button key={h.id} onClick={() => onSet(h.id)}>{nm(h)}</button>)}
    </span>
  );
}

export function SourcePage() {
  const { id } = useParams();
  const [doc, setDoc] = useState(null);
  useEffect(() => { influenceApi('/influence/source', { id }).then((d) => setDoc(d.source)).catch(() => setDoc(false)); }, [id]);
  if (doc === false) return <div className="influence pad error">Source not found</div>;
  if (!doc) return <div className="influence pad muted">Loading…</div>;
  return (
    <div className="influence pad">
      <Link to="/influence" className="back">← Follow the money</Link>
      <h1>Source document #{doc.id}</h1>
      <table className="inf-table">
        <tbody>
          {[['Title', doc.title], ['Source', doc.source_id], ['Covers', [doc.period_start, doc.period_end].filter(Boolean).join(' → ')],
            ['Retrieved', doc.fetched_at], ['SHA-256', <code key="s">{doc.sha256}</code>], ['Parse status', doc.parse_status]]
            .map(([k, v]) => <tr key={k}><th>{k}</th><td>{v}</td></tr>)}
          <tr><th>Original</th><td>{doc.url ? <a href={doc.url} target="_blank" rel="noreferrer">{doc.url}</a> : '—'}</td></tr>
        </tbody>
      </table>
      <p className="muted">The SHA-256 identifies the exact file the data was read from; a copy is kept in the project archive.</p>
    </div>
  );
}
