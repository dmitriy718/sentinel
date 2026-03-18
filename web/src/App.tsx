import { Routes, Route } from 'react-router-dom';
import { Layout } from '@/components/layout/Layout';
import { Home } from '@/pages/Home';
import { Platform } from '@/pages/Platform';
import { Solutions } from '@/pages/Solutions';
import { Pricing } from '@/pages/Pricing';
import { Demo } from '@/pages/Demo';
import { About } from '@/pages/About';
import { Compare } from '@/pages/Compare';
import { Resources } from '@/pages/Resources';
import { Contact } from '@/pages/Contact';
import { Privacy } from '@/pages/Privacy';
import { Terms } from '@/pages/Terms';
import { Cookies } from '@/pages/Cookies';
import { NotFound } from '@/pages/NotFound';
import { Signup } from '@/pages/account/Signup';
import { Login } from '@/pages/account/Login';
import { ABTesting } from '@/pages/admin/ABTesting';

export function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Home />} />
        <Route path="platform" element={<Platform />} />
        <Route path="solutions" element={<Solutions />} />
        <Route path="pricing" element={<Pricing />} />
        <Route path="demo" element={<Demo />} />
        <Route path="about" element={<About />} />
        <Route path="compare" element={<Compare />} />
        <Route path="resources" element={<Resources />} />
        <Route path="contact" element={<Contact />} />
        <Route path="privacy" element={<Privacy />} />
        <Route path="terms" element={<Terms />} />
        <Route path="cookies" element={<Cookies />} />
        {/* Catch-all 404 within layout */}
        <Route path="*" element={<NotFound />} />
      </Route>
      {/* Account pages without main layout */}
      <Route path="account/signup" element={<Signup />} />
      <Route path="account/login" element={<Login />} />
      {/* Admin pages — no main layout, not indexed */}
      <Route path="admin/ab-testing" element={<ABTesting />} />
    </Routes>
  );
}
