import React from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from './auth/AuthProvider';
import './LandingPage.css';

const externalLinks = [
  {
    href: 'https://democracyproject.nz',
    title: 'The Democracy Project',
    blurb: 'Bryce Edwards’ ongoing research and commentary on integrity, transparency and power in New Zealand politics.',
  },
  {
    href: 'https://www.transparency.org.nz',
    title: 'Transparency International New Zealand',
    blurb: 'The NZ chapter of Transparency International — reporting, indices and advocacy on corruption and public-sector integrity.',
  },
  {
    href: 'https://elections.nz/democracy-in-nz/historical-events/political-party-donations-and-loans/',
    title: 'NZ Electoral Commission — Donations & Loans',
    blurb: 'Official disclosures of donations and loans to political parties and candidates, published by the Electoral Commission.',
  },
];

export default function LandingPage() {
  const { user, logout } = useAuth();

  return (
    <div className="landing-page">
      <header className="landing-header">
        <div className="landing-header-inner">
          <div className="landing-brand">
            <span className="landing-logo" aria-hidden="true">WoI</span>
            <span className="landing-brand-text">Web of Influence</span>
          </div>
          <nav className="landing-nav">
            <Link to="/research" className="landing-nav-link">Explore the data</Link>
            {user ? (
              <>
                <Link to="/settings" className="landing-nav-link">Settings</Link>
                <button onClick={logout} className="landing-nav-button">Sign out</button>
              </>
            ) : (
              <Link to="/login" className="landing-nav-button">Sign in</Link>
            )}
          </nav>
        </div>
      </header>

      <section className="landing-hero">
        <div className="landing-hero-inner">
          <h1>Tracing money, meetings and influence in New Zealand politics.</h1>
          <p className="landing-lede">
            Web of Influence brings together publicly-disclosed political donations,
            ministerial diary entries and candidate records so you can follow who funds whom,
            who meets whom, and how influence moves through the system.
          </p>
          <div className="landing-cta-row">
            <Link to="/research" className="landing-cta primary">Explore the data →</Link>
            <a href="#about" className="landing-cta secondary">What is this?</a>
          </div>
        </div>
      </section>

      <section id="about" className="landing-section">
        <h2>About this site</h2>
        <p>
          The data behind Web of Influence comes from public sources: the
          New Zealand Electoral Commission’s annual donation and loan returns,
          ministerial diary releases, and party registration records.
          The site stitches these together so the same person, party or organisation
          can be followed across many disclosures.
        </p>
        <p>
          Browsing is open to everyone. Editing the underlying database is restricted
          to researchers with an account — contact the maintainer if you would like access.
        </p>
      </section>

      <section className="landing-section">
        <h2>Related projects and sources</h2>
        <div className="landing-link-grid">
          {externalLinks.map((l) => (
            <a key={l.href} className="landing-link-card" href={l.href} target="_blank" rel="noopener noreferrer">
              <h3>{l.title}</h3>
              <p>{l.blurb}</p>
              <span className="landing-link-arrow">Open ↗</span>
            </a>
          ))}
        </div>
      </section>

      <footer className="landing-footer">
        <p>
          Web of Influence is a research project. Data is reproduced from public sources;
          please report errors or omissions to the maintainer.
        </p>
      </footer>
    </div>
  );
}
