import React, { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from './auth/AuthProvider';
import './Hompage.css';


const HomePage = () => {
  const navigate = useNavigate();
  const { user, logout } = useAuth();

  const handleLogout = async () => {
    try {
      await logout();
      navigate('/', { replace: true });
    } catch (e) {
      console.error(e);
      alert('Failed to log out, please try again.');
    }
  };

  return (
    <div className="container">
      {/* Header with Navigation */}
      <header className="header">
        <div className="header-content">
          <h1 className="title">Web of Influence Research</h1>
          <nav className="header-nav">
            <Link to="/" className="nav-button settings-button">
              <span className="button-icon">🏠</span>
              Home
            </Link>
            {user ? (
              <>
                <a href="/#/settings" className="nav-button settings-button" target="_blank" rel="noopener noreferrer">
                  <span className="button-icon">⚙️</span>
                  Settings
                </a>
                <button onClick={handleLogout} className="nav-button logout-button">
                  <span className="button-icon">🚪</span>
                  Logout
                </button>
              </>
            ) : (
              <Link to="/login" className="nav-button logout-button">
                <span className="button-icon">🔑</span>
                Sign in to edit
              </Link>
            )}
          </nav>
        </div>
      </header>

      {/* Main Navigation Cards */}
      <div className="main-navigation">
        <h2 className="navigation-title">Explore the Data</h2>
        <div className="navigation-cards">
          <Link to="/influence" className="nav-card profile-card">
            <div className="card-icon">🕸️</div>
            <div className="card-content">
              <h3 className="card-title">Follow the Money</h3>
              <p className="card-description">
                Every current MP's declared company interests, gifts and sponsored travel, donations and ministerial
                meetings — with the organisations where those threads cross.
              </p>
              <div className="card-features">
                <span className="feature-tag">Pecuniary Register 2023–2026</span>
                <span className="feature-tag">Network Graph</span>
                <span className="feature-tag">Source-linked</span>
              </div>
            </div>
            <div className="card-arrow">→</div>
          </Link>
          <Link to="/donations-overview" className="nav-card donations-card">
            <div className="card-icon">💰</div>
            <div className="card-content">
              <h3 className="card-title">Donations Overview</h3>
              <p className="card-description">
                Analyze political donation patterns across multiple election cycles. 
                Search by candidate, donor, or amount with interactive visualizations.
              </p>
              <div className="card-features">
                <span className="feature-tag">2011-2023 Data</span>
                <span className="feature-tag">Interactive Charts</span>
                <span className="feature-tag">Advanced Search</span>
              </div>
            </div>
            <div className="card-arrow">→</div>
          </Link>

          <Link to="/meetings" className="nav-card meetings-card">
            <div className="card-icon">📅</div>
            <div className="card-content">
              <h3 className="card-title">Ministerial Meetings</h3>
              <p className="card-description">
                Access comprehensive ministerial diary records and meeting logs. 
                Track government interactions and decision-making processes.
              </p>
              <div className="card-features">
                <span className="feature-tag">Meeting Records</span>
                <span className="feature-tag">Diary Entries</span>
                <span className="feature-tag">Search & Filter</span>
              </div>
            </div>
            <div className="card-arrow">→</div>
          </Link>

          <Link to="/person-profile" className="nav-card profile-card">
            <div className="card-icon">👤</div>
            <div className="card-content">
              <h3 className="card-title">Person Profile</h3>
              <p className="card-description">
                Explore connections between people, parties, and donors with an interactive force-directed graph.
              </p>
              <div className="card-features">
                <span className="feature-tag">D3 Force Graph</span>
                <span className="feature-tag">Donations & Meetings</span>
                <span className="feature-tag">Party Links</span>
              </div>
            </div>
            <div className="card-arrow">→</div>
          </Link>

          <Link to="/events" className="nav-card events-card">
            <div className="card-icon">🎟️</div>
            <div className="card-content">
              <h3 className="card-title">Event Search</h3>
              <p className="card-description">
                Search for events from ministerial diaries and open an event form to view and curate attendees.
              </p>
              <div className="card-features">
                <span className="feature-tag">On-demand Event Creation</span>
                <span className="feature-tag">Attendee Curation</span>
                <span className="feature-tag">Diary Links</span>
              </div>
            </div>
            <div className="card-arrow">→</div>
          </Link>
        </div>
      </div>

      {/* About section */}
      <div className="about-section">
        <h2 className="about-title">About Web of Influence</h2>
        
        <div className="about-content">
          <div className="about-intro">
            <p className="about-description">
              The Web of Influence is a comprehensive research platform designed to promote transparency and accountability in New Zealand politics by providing public access to political donation data and ministerial meeting records.
            </p>
          </div>

          <div className="about-features">
            <h3 className="feature-title">Key Features</h3>
            <div className="features-grid">
              <div className="feature-item">
                <h4 className="feature-name">Political Donations Analysis</h4>
                <p className="feature-description">
                  Explore detailed donation records from multiple election cycles (2011, 2014, 2017, 2020, 2023) with interactive visualizations and comprehensive search capabilities.
                </p>
              </div>
              <div className="feature-item">
                <h4 className="feature-name">Ministerial Meetings Database</h4>
                <p className="feature-description">
                  Access detailed records of ministerial diaries and meeting logs, providing insights into government interactions and decision-making processes.
                </p>
              </div>
              <div className="feature-item">
                <h4 className="feature-name">Person Profile</h4>
                <p className="feature-description">
                  Explore connections between people, parties, and donors with an interactive force-directed graph showing relationships and influence networks.
                </p>
              </div>
              <div className="feature-item">
                <h4 className="feature-name">Event Search</h4>
                <p className="feature-description">
                  Search for events from ministerial diaries and open an event form to view and curate attendees with comprehensive event management tools.
                </p>
              </div>
            </div>
          </div>

          <div className="about-mission">
            <h3 className="feature-title">Our Goal</h3>
            <p className="about-description">
              We believe that transparency in political processes is fundamental to a healthy democracy. By making this information easily accessible and searchable, we aim to empower citizens, researchers, and journalists to better understand the relationships and influences that shape New Zealand's political landscape.
            </p>
          </div>

          <div className="about-usage">
            <h3 className="feature-title">Getting Started</h3>
            <p className="about-description">
              Use the navigation options above to explore donation data or ministerial meetings. Each section provides powerful search and filtering tools to help you find specific information or identify patterns in the data.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};

export default HomePage;
