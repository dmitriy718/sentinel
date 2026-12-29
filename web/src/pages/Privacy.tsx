import { SEO } from '@/components/SEO';
import { COMPANY } from '@/lib/utils';

export function Privacy() {
  return (
    <>
      <SEO
        title="Privacy Policy"
        description="How Horizon Services collects, uses, and protects personal information on horizonsvc.com and how Sentinel edge appliances handle local camera data."
        path="/privacy"
      />
      <section className="pt-32 pb-20 bg-surface">
      <div className="max-w-3xl mx-auto px-5">
        <h1 className="font-display text-4xl text-content mb-2">Privacy Policy</h1>
        <p className="text-sm text-content-muted mb-10">Last updated: July 19, 2026</p>

        <div className="space-y-8 text-content-body leading-relaxed text-[15px]">
          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">1. Introduction</h2>
            <p>
              {COMPANY.name} ("Company," "we," "us," or "our") operates the Sentinel AI edge surveillance platform
              and this website (horizonsvc.com). This Privacy Policy describes how we collect, use, disclose, and
              protect your personal information when you visit our website, use our services, or interact with us.
            </p>
            <p className="mt-3">
              Sentinel's core camera capture, inference, and event storage run on installed edge hardware.
              Operators may separately enable notification providers that receive the alert metadata or evidence
              they configure. This Privacy Policy covers our website and business operations; the operator of a
              Sentinel installation is responsible for the camera data processed at that site.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">2. Information We Collect</h2>
            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">2.1 Information You Provide</h3>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Contact information:</strong> Name, email address, phone number, and business name when you request a demo or contact us.</li>
              <li><strong>Appliance account credentials:</strong> Sentinel dashboard credentials are stored by the installed appliance and are not created through this marketing website.</li>
              <li><strong>Commercial information:</strong> Proposal, installation, support, and billing information provided during a direct customer relationship.</li>
              <li><strong>Communications:</strong> Content of messages you send us via contact forms, email, or phone.</li>
            </ul>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">2.2 Information Collected Automatically</h3>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Usage data:</strong> Only when an analytics or marketing provider is configured by the site operator, you opt in via Cookie Preferences, and neither Do Not Track nor Global Privacy Control is enabled — pages visited, referring URL, campaign parameters, and website interactions.</li>
              <li><strong>Device data:</strong> Browser type, operating system, screen resolution, and language preference.</li>
              <li><strong>IP address:</strong> Used for security, rate limiting, fraud prevention, and approximate geographic location (country/region level only).</li>
            </ul>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">2.3 Information We Do NOT Collect</h3>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Marketing-site video:</strong> This website does not collect camera footage from Sentinel appliances.</li>
              <li><strong>Marketing-site biometric data:</strong> This website does not request facial templates, fingerprints, or other biometric identifiers.</li>
              <li><strong>Unconsented tracking or data-broker sales:</strong> We do not sell or rent your personal information to data brokers, and optional analytics or marketing tags (see our Cookie Policy) remain disabled unless you explicitly opt in and have not enabled Do Not Track or Global Privacy Control.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">3. How We Use Your Information</h2>
            <p>We use collected information for the following purposes:</p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>To respond to demo requests and customer inquiries</li>
              <li>To provide, maintain, and improve our services</li>
              <li>To prepare proposals, coordinate installations, provide support, and administer customer relationships</li>
              <li>To send service-related communications (system updates, security notices, billing)</li>
              <li>To detect and prevent fraud, abuse, and security incidents</li>
              <li>To measure campaign performance on this website only if you explicitly opt in to optional analytics or marketing cookies</li>
              <li>To comply with legal obligations</li>
            </ul>
            <p className="mt-3">
              Unless you explicitly opt in to optional marketing cookies on this website (and have not enabled Do Not Track
              or Global Privacy Control), we do not share website interaction data with advertising or marketing platforms.
              We never use personal information for automated decision-making that produces legal or similarly significant effects.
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
              <li><strong>Service providers:</strong> Website hosting, form delivery, email, analytics enabled with consent, and business administration providers used for the stated purposes.</li>
              <li><strong>Legal requirements:</strong> When required by law, subpoena, court order, or government request.</li>
              <li><strong>Business transfers:</strong> In connection with a merger, acquisition, or sale of assets, with notice to affected users.</li>
              <li><strong>With your consent:</strong> When you explicitly authorize sharing.</li>
            </ul>
            <p className="mt-3">We do not sell personal information. We have not sold personal information in the preceding 12 months.</p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">6. Data Retention</h2>
            <p>
              We retain personal information only as long as reasonably necessary for the purposes described
              in this policy, the applicable customer relationship, security, dispute resolution, and legal
              obligations. Retention may vary by record type and jurisdiction:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Contact and proposal records:</strong> Retained while an inquiry or customer relationship is active and for a reasonable follow-up period.</li>
              <li><strong>Commercial records:</strong> Retained as required for accounting, tax, warranty, support, and legal obligations.</li>
              <li><strong>Website analytics:</strong> Subject to consent and the configured provider's retention settings.</li>
              <li><strong>EdgeLab CI waitlist submissions:</strong> Stored in an access-restricted (mode <code>0600</code>) JSONL intake log on our host solely to reply about beta slot availability. Records are reviewed and purged within 12 months of last contact; email <a href={`mailto:${COMPANY.email}`} className="text-accent-blue no-underline hover:underline">{COMPANY.email}</a> to request immediate deletion.</li>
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
              <li>Right to opt out of the sale or sharing of personal information. We do not sell personal information. Optional marketing cookies (which, if configured and opted into, could constitute cross-context behavioral advertising "sharing" under CPRA) are off by default, can be revoked via Cookie Settings, and automatically honor Global Privacy Control and Do Not Track signals.</li>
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
              <li>Core capture and inference occur on the supported ARM64 Jetson or x86 CUDA hardware assigned to the installation.</li>
              <li>Camera streams and event evidence are stored locally by default and are not required to pass through {COMPANY.name} infrastructure.</li>
              <li>Configured alert providers may receive metadata or evidence directly from the appliance; their privacy and security terms also apply.</li>
              <li>The current runtime does not require product-usage telemetry for local operation.</li>
              <li>Software and model updates are explicit operator or administrator actions and should be obtained through documented channels.</li>
            </ul>
            <p className="mt-3">
              Administrators should review enabled integrations, remote-access configuration, backups, and
              network controls to verify the actual data path for their installation.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">10. Security</h2>
            <p>
              We implement appropriate technical and organizational measures to protect personal information,
              including transport encryption, protected credentials, access controls, bounded sessions, and
              software security review. However, no system or method of transmission is completely secure.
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
              we will provide additional notice when appropriate for affected customers.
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
    </>
  );
}
