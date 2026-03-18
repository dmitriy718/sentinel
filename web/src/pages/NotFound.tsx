import { Link } from 'react-router-dom';
import { SEO } from '@/components/SEO';

export function NotFound() {
  return (
    <>
      <SEO title="Page Not Found" description="The page you're looking for doesn't exist." noIndex />
      <section className="pt-32 pb-20 min-h-[60vh] flex items-center">
        <div className="max-w-xl mx-auto px-5 text-center">
          <p className="text-6xl font-heading font-bold text-slate-200 mb-4">404</p>
          <h1 className="font-heading text-2xl font-semibold text-slate-900 mb-3">
            Page not found
          </h1>
          <p className="text-slate-600 mb-8">
            The page you're looking for doesn't exist or has been moved.
          </p>
          <Link
            to="/"
            className="inline-flex items-center gap-2 px-6 py-3 bg-slate-900 text-white text-sm font-medium rounded-xl hover:bg-slate-800 transition-colors no-underline"
          >
            &larr; Back to home
          </Link>
        </div>
      </section>
    </>
  );
}
