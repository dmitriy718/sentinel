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
          <Route path="/parking" element={<Parking />} />
          <Route path="/analytics" element={<Analytics />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/roi" element={<ROI />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
