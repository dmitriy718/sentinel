import { COMPANY } from '@/lib/utils';

export function Cookies() {
  return (
    <section className="pt-32 pb-20 bg-surface">
      <div className="max-w-3xl mx-auto px-5">
        <h1 className="font-display text-4xl text-content mb-2">Cookie Policy</h1>
        <p className="text-sm text-content-muted mb-10">Last updated: March 17, 2026</p>

        <div className="space-y-8 text-content-body leading-relaxed text-[15px]">
          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">1. What Are Cookies</h2>
            <p>
              Cookies are small text files that are stored on your device (computer, tablet, or mobile phone)
              when you visit a website. They are widely used to make websites work efficiently, provide analytics,
              and remember your preferences.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">2. Our Approach to Cookies</h2>
            <p>
              As a privacy-first company, we minimize cookie usage. We do not use cookies for behavioral advertising,
              cross-site tracking, or profiling. Our cookie usage is limited to what is necessary for the website to
              function and, with your consent, basic analytics to improve our service.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">3. Types of Cookies We Use</h2>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">3.1 Essential Cookies (Always Active)</h3>
            <p>
              These cookies are necessary for the website to function and cannot be disabled. They include:
            </p>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-sm border-collapse">
                <thead>
                  <tr className="border-b border-border">
                    <th className="text-left py-2 pr-4 font-heading text-xs uppercase text-content-muted">Cookie</th>
                    <th className="text-left py-2 pr-4 font-heading text-xs uppercase text-content-muted">Purpose</th>
                    <th className="text-left py-2 font-heading text-xs uppercase text-content-muted">Duration</th>
                  </tr>
                </thead>
                <tbody>
                  <tr className="border-b border-border">
                    <td className="py-2 pr-4 font-mono text-xs">sentinel-cookie-consent</td>
                    <td className="py-2 pr-4">Stores your cookie preferences so we don't ask again</td>
                    <td className="py-2">1 year</td>
                  </tr>
                  <tr className="border-b border-border">
                    <td className="py-2 pr-4 font-mono text-xs">sentinel-token</td>
                    <td className="py-2 pr-4">Authentication token for logged-in users</td>
                    <td className="py-2">Session</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <h3 className="font-heading text-base font-medium text-content mt-6 mb-2">3.2 Analytics Cookies (Opt-In)</h3>
            <p>
              These cookies help us understand how visitors interact with our website by collecting information
              anonymously. They are only set if you consent through our cookie banner.
            </p>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-sm border-collapse">
                <thead>
                  <tr className="border-b border-border">
                    <th className="text-left py-2 pr-4 font-heading text-xs uppercase text-content-muted">Cookie</th>
                    <th className="text-left py-2 pr-4 font-heading text-xs uppercase text-content-muted">Purpose</th>
                    <th className="text-left py-2 font-heading text-xs uppercase text-content-muted">Duration</th>
                  </tr>
                </thead>
                <tbody>
                  <tr className="border-b border-border">
                    <td className="py-2 pr-4 font-mono text-xs">_sa_page_views</td>
                    <td className="py-2 pr-4">Tracks page views for internal analytics</td>
                    <td className="py-2">90 days</td>
                  </tr>
                  <tr className="border-b border-border">
                    <td className="py-2 pr-4 font-mono text-xs">_sa_session</td>
                    <td className="py-2 pr-4">Groups page views into sessions</td>
                    <td className="py-2">30 minutes</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <h3 className="font-heading text-base font-medium text-content mt-6 mb-2">3.3 Marketing Cookies (Opt-In)</h3>
            <p>
              We currently do not use marketing cookies. If we introduce them in the future, they will
              always require explicit opt-in consent and this policy will be updated accordingly.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">4. Third-Party Cookies</h2>
            <p>
              Our website uses the following third-party services that may set their own cookies:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Stripe:</strong> Payment processing. Stripe may set cookies for fraud prevention and payment security. See <a href="https://stripe.com/privacy" target="_blank" rel="noopener noreferrer" className="text-accent-blue no-underline hover:underline">Stripe's Privacy Policy</a>.</li>
              <li><strong>Google Fonts:</strong> Font delivery. Google may collect IP addresses for font loading. No tracking cookies are set. See <a href="https://policies.google.com/privacy" target="_blank" rel="noopener noreferrer" className="text-accent-blue no-underline hover:underline">Google's Privacy Policy</a>.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">5. Managing Your Cookie Preferences</h2>
            <p>You can manage your cookie preferences in the following ways:</p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Cookie banner:</strong> When you first visit our website, you can accept all cookies, accept only essential cookies, or customize your preferences.</li>
              <li><strong>Cookie settings link:</strong> You can revisit your cookie preferences at any time by clicking "Cookie Settings" in the website footer.</li>
              <li><strong>Browser settings:</strong> Most browsers allow you to refuse or delete cookies through their settings. Note that disabling essential cookies may impact website functionality.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">6. Do Not Track</h2>
            <p>
              Our website respects the Do Not Track (DNT) browser signal. When DNT is enabled,
              we do not set analytics cookies regardless of your cookie consent preferences.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">7. Updates to This Policy</h2>
            <p>
              We may update this Cookie Policy to reflect changes in our practices or for legal, operational,
              or regulatory reasons. The "Last updated" date at the top of this page indicates when the policy
              was last revised.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">8. Contact</h2>
            <p>
              For questions about our cookie practices, contact us at{' '}
              <a href={`mailto:${COMPANY.email}`} className="text-accent-blue no-underline hover:underline">{COMPANY.email}</a>{' '}
              or call {COMPANY.phone}.
            </p>
          </div>
        </div>
      </div>
    </section>
  );
}
