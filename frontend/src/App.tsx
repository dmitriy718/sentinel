import { lazy, Suspense } from 'react';
import { BrowserRouter, Link, Navigate, Routes, Route } from 'react-router-dom';
import ErrorBoundary from './components/ErrorBoundary';
import { ToastProvider } from './components/Toast';
import Layout from './components/Layout';
import CapabilityRoute from './components/CapabilityRoute';

// --- Code-split all page components ---
const Login = lazy(() => import('./pages/Login'));
const Dashboard = lazy(() => import('./pages/Dashboard'));
const LiveView = lazy(() => import('./pages/LiveView'));
const Alerts = lazy(() => import('./pages/Alerts'));
const Search = lazy(() => import('./pages/Search'));
const Parking = lazy(() => import('./pages/Parking'));
const Analytics = lazy(() => import('./pages/Analytics'));
const Settings = lazy(() => import('./pages/Settings'));
const SetupWizard = lazy(() => import('./pages/SetupWizard'));
const ROI = lazy(() => import('./pages/ROI'));
const Schedules = lazy(() => import('./pages/Schedules'));
const Digest = lazy(() => import('./pages/Digest'));
const Heatmap = lazy(() => import('./pages/Heatmap'));
const Incidents = lazy(() => import('./pages/Incidents'));
const ALPR = lazy(() => import('./pages/ALPR'));
const NLSearch = lazy(() => import('./pages/NLSearch'));
const People = lazy(() => import('./pages/People'));
const EarlyWarning = lazy(() => import('./pages/EarlyWarning'));
const Hotkeys = lazy(() => import('./pages/Hotkeys'));
const CameraSetup = lazy(() => import('./pages/CameraSetup'));
const ProfileManager = lazy(() => import('./pages/ProfileManager'));
const ZoneEditor = lazy(() => import('./pages/ZoneEditor'));
const KnowledgeBase = lazy(() => import('./pages/KnowledgeBase'));
const ForcePasswordChange = lazy(() => import('./pages/ForcePasswordChange'));

function LoadingSpinner() {
  return (
    <div className="flex items-center justify-center h-64">
      <div className="flex flex-col items-center gap-3">
        <div
          className="w-8 h-8 rounded-full border-2 border-t-transparent animate-spin"
          style={{ borderColor: 'rgba(245, 158, 11, 0.3)', borderTopColor: '#f59e0b' }}
        />
        <span className="text-sm text-slate-500">Loading...</span>
      </div>
    </div>
  );
}

function NotFoundPage() {
  return (
    <div className="flex flex-col items-center justify-center py-20 text-center space-y-4">
      <p className="text-xs font-mono uppercase tracking-widest text-horizon-400">404 Not Found</p>
      <h1 className="text-2xl font-display font-bold text-white">Page not found</h1>
      <p className="text-sm text-slate-400 max-w-md">
        The dashboard route you requested does not exist or may have moved.
      </p>
      <Link to="/" className="btn-primary text-xs">
        Return to Dashboard
      </Link>
    </div>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <ToastProvider>
        <BrowserRouter>
          <Suspense fallback={<LoadingSpinner />}>
            <Routes>
              <Route path="/login" element={<Login />} />
              <Route path="/change-password" element={<ForcePasswordChange />} />
              <Route element={<Layout />}>
                <Route path="/" element={<Dashboard />} />
                <Route path="/live" element={<LiveView />} />
                <Route path="/early-warning" element={<EarlyWarning />} />
                <Route path="/alerts" element={<Alerts />} />
                <Route path="/search" element={<Search />} />
                <Route path="/ai-search" element={<CapabilityRoute capability="nl_search"><NLSearch /></CapabilityRoute>} />
                <Route path="/parking" element={<CapabilityRoute capability="parking"><Parking /></CapabilityRoute>} />
                <Route path="/analytics" element={<CapabilityRoute capability="analytics"><Analytics /></CapabilityRoute>} />
                <Route path="/heatmap" element={<CapabilityRoute capability="heatmap"><Heatmap /></CapabilityRoute>} />
                <Route path="/digest" element={<Digest />} />
                <Route path="/incidents" element={<Incidents />} />
                <Route path="/schedules" element={<Schedules />} />
                <Route path="/alpr" element={<CapabilityRoute capability="alpr"><ALPR /></CapabilityRoute>} />
                <Route path="/people" element={<People />} />
                <Route path="/faces" element={<Navigate to="/people" replace />} />
                <Route path="/hotkeys" element={<Hotkeys />} />
                <Route path="/settings" element={<Settings />} />
                <Route path="/setup" element={<SetupWizard />} />
                <Route path="/knowledge-base" element={<KnowledgeBase />} />
                <Route path="/roi" element={<ROI />} />
                <Route path="/cameras/:id/setup" element={<CameraSetup />} />
                <Route path="/cameras/:id/profiles" element={<ProfileManager />} />
                <Route path="/cameras/:id/profiles/:profileId/edit" element={<ZoneEditor />} />
                <Route path="*" element={<NotFoundPage />} />
              </Route>
            </Routes>
          </Suspense>
        </BrowserRouter>
      </ToastProvider>
    </ErrorBoundary>
  );
}
