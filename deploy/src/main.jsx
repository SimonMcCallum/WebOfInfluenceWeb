import React from 'react';
import { createRoot } from 'react-dom/client';
import { HashRouter as Router, Routes, Route, Navigate } from 'react-router-dom';

// pages
import LandingPage from './LandingPage.jsx';
import HomePage from './Hompage.jsx';
import DonationsOverview from './DonationsOverview.jsx';
import MeetingsSearch from './MeetingsSearch.jsx';
import PersonProfile from './PersonProfile.jsx';
import EventsSearch from './EventsSearch.jsx';
import LoginPage from './Loginpage.jsx';
import SettingsNav from './SettingsNav.jsx';
import AccSettings from './AccSettings.jsx';
import Influence from './Influence.jsx';
import ReviewQueue, { SourcePage } from './ReviewQueue.jsx';

// auth
import AuthProvider from './auth/AuthProvider';
import ProtectedRoute from './auth/ProtectedRoute';

// Dashboard redirect component
const DashboardRedirect = () => {
  React.useEffect(() => {
    window.location.href = '/src/dashboard.html';
  }, []);
  return null;
};

createRoot(document.getElementById('root')).render(
  <AuthProvider>
    <Router>
      <Routes>
        {/* Public routes — anyone can read */}
        <Route path="/" element={<LandingPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/research" element={<HomePage />} />
        <Route path="/home" element={<Navigate to="/research" replace />} />
        <Route path="/donations-overview" element={<DonationsOverview />} />
        <Route path="/meetings" element={<MeetingsSearch />} />
        <Route path="/events" element={<EventsSearch />} />
        <Route path="/person-profile" element={<PersonProfile />} />
        <Route path="/influence" element={<Influence />} />
        <Route path="/influence/source/:id" element={<SourcePage />} />

        {/* Authenticated routes — signed-in users only */}
        <Route element={<ProtectedRoute minRole="viewer" />}>
          <Route path="/settings" element={<SettingsNav />} />
          <Route path="/account-settings" element={<AccSettings />} />
        </Route>

        {/* Editors verify machine-extracted links */}
        <Route element={<ProtectedRoute minRole="editor" />}>
          <Route path="/review" element={<ReviewQueue />} />
        </Route>

        {/* Admin-only routes */}
        <Route element={<ProtectedRoute minRole="admin" />}>
          <Route path="/admin-dashboard" element={<DashboardRedirect />} />
        </Route>

        {/* Fallback to landing */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Router>
  </AuthProvider>
);
