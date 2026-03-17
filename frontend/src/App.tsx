import { lazy, Suspense } from 'react';
import { BrowserRouter, Routes, Route } from 'react-router-dom';
import Layout from './components/Layout';
import Login from './pages/Login';
import Dashboard from './pages/Dashboard';
import LiveView from './pages/LiveView';
import Alerts from './pages/Alerts';
import Search from './pages/Search';
import Parking from './pages/Parking';
import Analytics from './pages/Analytics';
import Settings from './pages/Settings';
import ROI from './pages/ROI';
import Schedules from './pages/Schedules';
import Digest from './pages/Digest';
import Heatmap from './pages/Heatmap';
import Incidents from './pages/Incidents';
import ALPR from './pages/ALPR';
import NLSearch from './pages/NLSearch';
import FaceRecognition from './pages/FaceRecognition';
import Hotkeys from './pages/Hotkeys';

const CameraSetup = lazy(() => import('./pages/CameraSetup'));
const ProfileManager = lazy(() => import('./pages/ProfileManager'));
const ZoneEditor = lazy(() => import('./pages/ZoneEditor'));

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<Layout />}>
          <Route path="/" element={<Dashboard />} />
          <Route path="/live" element={<LiveView />} />
          <Route path="/alerts" element={<Alerts />} />
          <Route path="/search" element={<Search />} />
          <Route path="/ai-search" element={<NLSearch />} />
          <Route path="/parking" element={<Parking />} />
          <Route path="/analytics" element={<Analytics />} />
          <Route path="/heatmap" element={<Heatmap />} />
          <Route path="/digest" element={<Digest />} />
          <Route path="/incidents" element={<Incidents />} />
          <Route path="/schedules" element={<Schedules />} />
          <Route path="/alpr" element={<ALPR />} />
          <Route path="/faces" element={<FaceRecognition />} />
          <Route path="/hotkeys" element={<Hotkeys />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/roi" element={<ROI />} />
          <Route path="/cameras/:id/setup" element={<Suspense fallback={<div className="p-6">Loading...</div>}><CameraSetup /></Suspense>} />
          <Route path="/cameras/:id/profiles" element={<Suspense fallback={<div className="p-6">Loading...</div>}><ProfileManager /></Suspense>} />
          <Route path="/cameras/:id/profiles/:profileId/edit" element={<Suspense fallback={<div className="p-6">Loading...</div>}><ZoneEditor /></Suspense>} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
