import { COMPANY } from '@/lib/utils';

export function Privacy() {
  return (
    <section className="pt-32 pb-20 bg-surface">
      <div className="max-w-3xl mx-auto px-5">
        <h1 className="font-display text-4xl text-content mb-2">Privacy Policy</h1>
        <p className="text-sm text-content-muted mb-10">Last updated: March 17, 2026</p>

        <div className="space-y-8 text-content-body leading-relaxed text-[15px]">
          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">1. Introduction</h2>
            <p>
              {COMPANY.name} ("Company," "we," "us," or "our") operates the Sentinel AI edge surveillance platform
              and this website (horizonsvc.com). This Privacy Policy describes how we collect, use, disclose, and
              protect your personal information when you visit our website, use our services, or interact with us.
            </p>
            <p className="mt-3">
              We are fundamentally a privacy-first company. Our core product processes all video surveillance data
              locally on customer-owned hardware — no footage is transmitted to our servers or any third-party cloud
              infrastructure. This Privacy Policy covers our website and business operations, not the data processed
              by the Sentinel device on your premises (which never leaves your building).
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">2. Information We Collect</h2>
            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">2.1 Information You Provide</h3>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Contact information:</strong> Name, email address, phone number, and business name when you request a demo, contact us, or create an account.</li>
              <li><strong>Account credentials:</strong> Email address and encrypted password when you create a customer account.</li>
              <li><strong>Payment information:</strong> Billing details processed securely through Stripe. We do not store credit card numbers on our servers.</li>
              <li><strong>Communications:</strong> Content of messages you send us via contact forms, email, or phone.</li>
            </ul>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">2.2 Information Collected Automatically</h3>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Usage data:</strong> Pages visited, time spent, referring URL, and interaction patterns on our website.</li>
              <li><strong>Device data:</strong> Browser type, operating system, screen resolution, and language preference.</li>
              <li><strong>IP address:</strong> Used for security, fraud prevention, and approximate geographic location (country/region level only).</li>
            </ul>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">2.3 Information We Do NOT Collect</h3>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Video footage:</strong> Sentinel processes all video data locally on customer hardware. We never receive, access, store, or transmit any surveillance footage.</li>
              <li><strong>Biometric data:</strong> We do not collect facial recognition data, fingerprints, or other biometric identifiers through our website or services.</li>
              <li><strong>Third-party tracking:</strong> We do not sell, rent, or share your personal information with data brokers, advertisers, or marketing platforms.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">3. How We Use Your Information</h2>
            <p>We use collected information for the following purposes:</p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>To respond to demo requests and customer inquiries</li>
              <li>To provide, maintain, and improve our services</li>
              <li>To process payments and manage subscriptions</li>
              <li>To send service-related communications (system updates, security notices, billing)</li>
              <li>To detect and prevent fraud, abuse, and security incidents</li>
              <li>To comply with legal obligations</li>
            </ul>
            <p className="mt-3">
              We do not use your information for behavioral advertising, profiling, or automated decision-making
              that produces legal or similarly significant effects.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">4. Legal Basis for Processing (GDPR)</h2>
            <p>If you are located in the European Economic Area (EEA), United Kingdom, or Switzerland, our legal bases for processing are:</p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Contract performance:</strong> Processing necessary to provide our services to you (Article 6(1)(b) GDPR).</li>
              <li><strong>Legitimate interests:</strong> Processing necessary for our legitimate business interests, such as fraud prevention and service improvement (Article 6(1)(f) GDPR).</li>
              <li><strong>Consent:</strong> Where you have given consent for analytics or marketing cookies (Article 6(1)(a) GDPR).</li>
              <li><strong>Legal obligation:</strong> Processing required to comply with applicable law (Article 6(1)(c) GDPR).</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">5. Data Sharing and Disclosure</h2>
            <p>We share personal information only in the following circumstances:</p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Service providers:</strong> Stripe (payment processing), email delivery services for transactional communications. These providers are contractually required to protect your data.</li>
              <li><strong>Legal requirements:</strong> When required by law, subpoena, court order, or government request.</li>
              <li><strong>Business transfers:</strong> In connection with a merger, acquisition, or sale of assets, with notice to affected users.</li>
              <li><strong>With your consent:</strong> When you explicitly authorize sharing.</li>
            </ul>
            <p className="mt-3">We do not sell personal information. We have not sold personal information in the preceding 12 months.</p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">6. Data Retention</h2>
            <p>
              We retain personal information only as long as necessary for the purposes described in this policy:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Account data:</strong> Retained while your account is active, plus 30 days after deletion request.</li>
              <li><strong>Contact form submissions:</strong> Retained for 12 months, then deleted.</li>
              <li><strong>Payment records:</strong> Retained for 7 years as required by tax and accounting regulations.</li>
              <li><strong>Website analytics:</strong> Aggregated and anonymized after 90 days.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">7. Your Rights</h2>
            <p>Depending on your location, you may have the following rights:</p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Access:</strong> Request a copy of the personal information we hold about you.</li>
              <li><strong>Correction:</strong> Request correction of inaccurate or incomplete information.</li>
              <li><strong>Deletion:</strong> Request deletion of your personal information, subject to legal retention requirements.</li>
              <li><strong>Portability:</strong> Request your data in a structured, machine-readable format.</li>
              <li><strong>Restriction:</strong> Request restriction of processing in certain circumstances.</li>
              <li><strong>Objection:</strong> Object to processing based on legitimate interests.</li>
              <li><strong>Withdraw consent:</strong> Withdraw previously given consent at any time.</li>
            </ul>
            <p className="mt-3">
              To exercise these rights, contact us at{' '}
              <a href={`mailto:${COMPANY.email}`} className="text-accent-blue no-underline hover:underline">{COMPANY.email}</a>{' '}
              or call {COMPANY.phone}.
              We will respond within 30 days (GDPR) or 45 days (CCPA).
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">8. California Privacy Rights (CCPA/CPRA)</h2>
            <p>
              If you are a California resident, you have additional rights under the California Consumer Privacy Act
              (CCPA) and the California Privacy Rights Act (CPRA):
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>Right to know what personal information is collected, used, shared, or sold.</li>
              <li>Right to delete personal information held by us and our service providers.</li>
              <li>Right to opt out of the sale or sharing of personal information. Note: we do not sell personal information.</li>
              <li>Right to non-discrimination for exercising your privacy rights.</li>
              <li>Right to correct inaccurate personal information.</li>
              <li>Right to limit use and disclosure of sensitive personal information.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">9. Sentinel Device Data Architecture</h2>
            <p>
              For transparency, we want to clearly explain how the Sentinel product handles surveillance data:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>All video processing occurs on the NVIDIA Jetson device located on your premises.</li>
              <li>No video footage, detection images, or AI inference results are transmitted to {COMPANY.name} servers.</li>
              <li>Alert notifications (Telegram, email, SMS) contain metadata and short clips but are sent directly from the device — they do not pass through our infrastructure.</li>
              <li>The device does not phone home, send telemetry, or transmit usage analytics to us.</li>
              <li>Software updates are downloaded by the device; no data is uploaded during updates.</li>
            </ul>
            <p className="mt-3">
              In short: your footage stays on your hardware. We have no technical ability to access it.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">10. Security</h2>
            <p>
              We implement appropriate technical and organizational measures to protect personal information,
              including encryption in transit (TLS 1.3), encryption at rest, access controls, and regular
              security assessments. However, no method of transmission over the Internet is 100% secure.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">11. Children's Privacy</h2>
            <p>
              Our services are not directed to individuals under 18 years of age. We do not knowingly collect
              personal information from children. If we learn that we have collected personal information from
              a child under 18, we will promptly delete that information.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">12. Changes to This Policy</h2>
            <p>
              We may update this Privacy Policy from time to time. We will notify you of material changes by
              posting the updated policy on this page with a revised "Last updated" date. For significant changes,
              we will provide notice via email to registered users.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">13. Contact Us</h2>
            <p>
              For privacy-related inquiries, data subject access requests, or complaints:
            </p>
            <div className="mt-3 p-4 rounded-xl bg-surface-alt border border-border">
              <p className="font-heading font-semibold text-content">{COMPANY.name}</p>
              <p>Email: <a href={`mailto:${COMPANY.email}`} className="text-accent-blue no-underline hover:underline">{COMPANY.email}</a></p>
              <p>Phone: {COMPANY.phone}</p>
              <p>Location: {COMPANY.address}</p>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
