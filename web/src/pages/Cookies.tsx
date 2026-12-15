import { SEO } from '@/components/SEO';
import { COMPANY } from '@/lib/utils';

export function Cookies() {
  return (
    <>
      <SEO
        title="Cookie Policy"
        description="Browser storage, Do Not Track and Global Privacy Control handling, and consent-gated analytics on horizonsvc.com."
        path="/cookies"
      />
      <section className="pt-32 pb-20 bg-surface">
      <div className="max-w-3xl mx-auto px-5">
        <h1 className="font-display text-4xl text-content mb-2">Cookie and Local Storage Policy</h1>
        <p className="text-sm text-content-muted mb-10">Last updated: July 19, 2026</p>

        <div className="space-y-8 text-content-body leading-relaxed text-[15px]">
          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">1. Scope</h2>
            <p>
              This policy describes browser storage and optional analytics on the horizonsvc.com marketing
              website. The locally installed Sentinel dashboard has separate authentication and operational
              storage described in the product documentation.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">2. Preference Storage</h2>
            <p>
              The website stores <code>sentinel-cookie-consent</code> in browser local storage to remember
              whether you permit analytics or marketing technologies. This preference is not an authentication
              token and contains no account credentials. Campaign parameters may be kept in session storage for
              the current browser session.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">3. Consent-Gated Providers</h2>
            <p>
              No analytics or marketing provider is loaded unless its identifier is configured by the site
              operator and the matching consent category is enabled. Depending on configuration, analytics may
              use Google Analytics or Google Tag Manager and Microsoft Clarity. Marketing may use LinkedIn Insight
              or Meta Pixel. Those providers may set their own browser storage and process device, network, and
              interaction data under their published terms.
            </p>
            <p className="mt-3">
              Do Not Track (<code>navigator.doNotTrack === &apos;1&apos;</code>) and Global Privacy Control
              (<code>navigator.globalPrivacyControl === true</code>) automatically suppress all optional analytics
              and marketing tag loading, even if cookie preferences were previously saved.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">4. Changing Your Choice</h2>
            <p>
              Use “Cookie Settings” in the footer to change your preferences. If tracking scripts have already
              loaded, withdrawing consent reloads the page so the website can continue without them. You can also
              clear browser site data or block storage using browser controls.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">5. Updates and Contact</h2>
            <p>
              We may update this policy when the website configuration or applicable requirements change.
              Questions can be sent to{' '}
              <a href={`mailto:${COMPANY.email}`} className="text-accent-blue no-underline hover:underline">
                {COMPANY.email}
              </a>{' '}
              or discussed by calling {COMPANY.phone}.
            </p>
          </div>
        </div>
      </div>
    </section>
    </>
  );
}
