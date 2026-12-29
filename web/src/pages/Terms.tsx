import { SEO } from '@/components/SEO';
import { COMPANY } from '@/lib/utils';

export function Terms() {
  return (
    <>
      <SEO
        title="Terms of Service"
        description="Terms of Service governing Sentinel AI edge camera operations software, hardware deployments, trials, open-source components, and support from Horizon Services."
        path="/terms"
      />
      <section className="pt-32 pb-20 bg-surface">
      <div className="max-w-3xl mx-auto px-5">
        <h1 className="font-display text-4xl text-content mb-2">Terms of Service</h1>
        <p className="text-sm text-content-muted mb-10">Last updated: July 19, 2026</p>

        <div className="space-y-8 text-content-body leading-relaxed text-[15px]">
          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">1. Acceptance of Terms</h2>
            <p>
              These Terms of Service ("Terms") govern your access to and use of the Sentinel AI surveillance platform,
              hardware, software, and related services (collectively, the "Service") provided by {COMPANY.name} ("Company,"
              "we," "us"). By accessing or using the Service, you agree to be bound by these Terms. If you do not agree,
              do not use the Service.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">2. Description of Service</h2>
            <p>
              Sentinel AI is edge-first camera operations software that runs on supported locally installed
              ARM64 Jetson or x86 CUDA hardware. The exact Service is defined by the applicable written proposal
              or order and may include:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>Hardware: A supported edge appliance, storage, and compatible cameras specified for the installation.</li>
              <li>Software: Licensed Sentinel software and the capabilities identified for that installation.</li>
              <li>Subscription: Ongoing software updates, feature releases, and customer support.</li>
              <li>Installation: Professional on-site installation and configuration by our team.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">3. Account Registration</h2>
            <p>
              To access the installed Sentinel dashboard, an administrator provisions an appliance account. You
              are responsible for maintaining the confidentiality of your account credentials and for all activities
              that occur under your account.
            </p>
            <p className="mt-3">
              Administrators must replace temporary bootstrap credentials, use a unique strong password that
              satisfies the policy displayed by the installed release, and promptly revoke access that is no
              longer required.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">4. Subscription and Payment</h2>
            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.1 Pricing</h3>
            <p>
              Indicative plans may be described on our pricing page. The applicable written proposal or order
              controls scope, prices, taxes, term, support, and renewal.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.2 Setup Fee</h3>
            <p>
              Any setup fee and the equipment or services it covers are stated in the applicable written proposal
              or order, including cancellation and refund terms.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.3 Billing</h3>
            <p>
              Billing method, timing, payment authorization, late-payment treatment, and any grace period are
              stated in the applicable written proposal or order.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.4 Free Trial</h3>
            <p>
              Our 7-day on-site trial (with Standard-tier capabilities and zero obligation to purchase if returned
              undamaged at trial end) is scheduled following site qualification and confirmed in a written trial
              authorization specifying the equipment, enabled capabilities, duration, site access, and removal terms.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.5 Cancellation</h3>
            <p>
              Cancellation and post-cancellation rights are governed by the applicable written proposal, order,
              license, and law. Unless those documents state otherwise:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>Subscription services, software updates, and support continue through the paid or agreed termination date.</li>
              <li>Under a standard purchase deployment where the setup fee has been paid in full, you retain ownership of the purchased hardware and may continue operating local features licensed on the installed software release without future updates or support.</li>
              <li>Unpaid 7-day trial hardware and leased hardware remain subject to return or purchase under the applicable trial or lease agreement.</li>
              <li>Software updates, managed relays, and customer support stop when the support or subscription term ends.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">5. Hardware Ownership</h2>
            <p>
              Under a standard paid-setup purchase order, title to purchased appliance and camera hardware transfers
              to you once the setup fee is paid in full, while trial or leased equipment is governed by the applicable
              written trial or lease agreement. You are responsible for physical security, suitable power, environment,
              network, and storage of hardware placed at your site unless a written agreement says otherwise.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">6. Data Ownership and Privacy</h2>
            <p>
              As between you and {COMPANY.name}, you retain rights in camera footage and operational data generated
              for your installation, subject to applicable law and third-party rights. Core capture, inference, and
              storage run locally. If you enable email, messaging, remote access, backup, or other integrations,
              configured data may be transmitted to those providers under their terms.
            </p>
            <p className="mt-3">
              You are responsible for compliance with all applicable privacy laws, regulations, and notice requirements
              regarding the operation of surveillance cameras at your premises, including but not limited to providing
              notice to individuals that video surveillance is in operation.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">7. Acceptable Use</h2>
            <p>You agree not to use the Service to:</p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>Violate any applicable law, regulation, or third-party rights.</li>
              <li>Conduct surveillance in areas where individuals have a reasonable expectation of privacy (restrooms, changing rooms, private offices without notice).</li>
              <li>Use detection capabilities for discriminatory profiling based on race, ethnicity, gender, religion, or other protected characteristics.</li>
              <li>Reverse-engineer, decompile, or disassemble proprietary portions of the Service, except to the extent permitted by applicable law or by the open-source licenses governing included components.</li>
              <li>Remove or alter any proprietary notices or labels on the hardware or software.</li>
              <li>Share access credentials with unauthorized individuals.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">8. Service Availability</h2>
            <p>
              Local availability depends on cameras, power, hardware, storage, software, configuration, and the
              local network. Internet-based notifications, remote access, updates, and third-party integrations
              additionally depend on external networks and providers. No availability commitment applies unless
              it is stated in a signed service-level agreement.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">9. Intellectual Property and Open-Source Components</h2>
            <p>
              {COMPANY.name}&apos;s trademarks, branding, site-specific deployment materials, documentation, and original
              managed-service deliverables are owned by {COMPANY.name} and protected by applicable intellectual property
              laws. Subject to these Terms and any applicable written order, {COMPANY.name} grants you a non-exclusive
              license to use our proprietary materials and configuration deliverables on your authorized installation.
            </p>
            <p className="mt-3">
              <strong>Open-Source and Third-Party Notice Carve-Out:</strong> Sentinel incorporates open-source software
              and third-party machine learning runtimes and model artifacts (including components licensed under
              AGPL-3.0-or-later, Apache-2.0, MIT, BSD, PSF-2.0, and NVIDIA SDK/Container terms) as documented in{' '}
              <code>THIRD_PARTY_NOTICES.md</code> distributed with the software. Each third-party or open-source
              component remains the property of its respective copyright holders and is licensed directly under its
              applicable license terms. Nothing in these Terms restricts your rights under, or supersedes the terms of,
              any applicable open-source software license.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">10. Limitation of Liability</h2>
            <p>
              To the maximum extent permitted by applicable law, {COMPANY.name} shall not be liable for any indirect,
              incidental, special, consequential, or punitive damages, including but not limited to loss of profits,
              data, or business opportunities, arising out of or related to the Service.
            </p>
            <p className="mt-3">
              The Sentinel system is a supplementary security tool and does not replace professional security
              services, law enforcement, or emergency response systems. We do not guarantee the detection of all
              security threats and are not liable for losses resulting from undetected events.
            </p>
            <p className="mt-3">
              Our total liability for any claims arising under these Terms shall not exceed the amount you paid
              for the Service during the twelve (12) months preceding the claim.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">11. Indemnification</h2>
            <p>
              You agree to indemnify and hold harmless {COMPANY.name}, its officers, employees, and agents from any
              claims, damages, losses, or expenses (including reasonable attorneys' fees) arising from your use of the
              Service, your violation of these Terms, or your violation of any third-party rights.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">12. Dispute Resolution</h2>
            <p>
              Any disputes arising from these Terms or the Service shall be resolved through binding arbitration
              conducted in the State of South Carolina under the rules of the American Arbitration Association. Either party
              may seek injunctive relief in state or federal courts located in Greenville County, South Carolina for violations
              of intellectual property rights or confidentiality obligations.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">13. Governing Law</h2>
            <p>
              These Terms are governed by and construed in accordance with the laws of the State of South Carolina,
              without regard to conflict of law principles.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">14. Changes to Terms</h2>
            <p>
              We may modify these Terms by posting an updated version and, when required, providing additional
              notice to affected customers. A signed agreement controls if it conflicts with these website Terms.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">15. SMS Terms of Service</h2>
            <p>
              If you provide your mobile phone number and consent to receive text messages from {COMPANY.name}, you
              agree that we may send you SMS messages related to your account, installations, support requests,
              billing, appointments, and service alerts. Message frequency varies based on your activity, system
              events, and support needs.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">15.1 Consent to Receive Messages</h3>
            <p>
              By opting in to SMS communications, you represent that you are the authorized user of the mobile number
              provided and that you consent to receive autodialed or non-autodialed text messages from us at that
              number. Consent to receive SMS messages is not, by itself, a condition of purchasing our Services except
              where SMS is required to deliver a requested alerting or support workflow.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">15.2 Message Charges and Frequency</h3>
            <p>
              Message and data rates may apply. Your wireless carrier may charge fees for SMS messages according to
              your mobile plan. Message frequency may vary.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">15.3 Opt-Out Instructions</h3>
            <p>
              You may opt out of SMS messages at any time by replying <strong>STOP</strong> to any message. You may
              also reply <strong>END</strong>, <strong>CANCEL</strong>, <strong>UNSUBSCRIBE</strong>, <strong>QUIT</strong>,
              <strong>OPTOUT</strong>, or <strong>REVOKE</strong> when supported by your carrier and messaging route.
              After we process your opt-out request, you may receive one final confirmation message. If you opt out,
              we may be unable to send you account, service, or alert notifications by text.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">15.4 Help Instructions</h3>
            <p>
              For help, reply <strong>HELP</strong> to any SMS message from us or contact us at{' '}
              <a href={`mailto:${COMPANY.email}`} className="text-accent-blue no-underline hover:underline">{COMPANY.email}</a>{' '}
              or {COMPANY.phone}.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">15.5 Supported Use and Carriers</h3>
            <p>
              SMS is intended for conversational, transactional, and service-related communications connected to your
              relationship with {COMPANY.name}. Carriers are not liable for delayed or undelivered messages. Delivery
              is subject to effective transmission by your wireless carrier and third-party service providers.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">15.6 Privacy</h3>
            <p>
              Information collected in connection with SMS communications is handled in accordance with our Privacy
              Policy. Do not send sensitive personal information by text message unless we specifically request it
              through a secure process.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">16. EdgeLab CI Beta Terms &amp; Acceptable Use Policy</h2>
            <p>
              EdgeLab CI dedicated hardware runner slots are provided by {COMPANY.name} on an <strong>AS-IS,
              AS-AVAILABLE beta basis with no uptime SLA</strong>. Aggregate liability for any EdgeLab CI beta
              claim is capped at fees actually paid by you in the preceding three months.
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li><strong>Single-tenant private repositories only:</strong> Founding slots (3-month prepay plus a $250 setup fee) forbid anonymous public-fork execution. Because bare-metal Pi 5 (SPI EEPROM) and Orin (QSPI NOR flash) firmware can be modified by root jobs, do not treat these nodes as hostile multi-tenant enclaves.</li>
              <li><strong>Acceptable Use Policy (AUP):</strong> Cryptocurrency mining, network scanning, port probing, DDoS, malware hosting/distribution, unauthorized scraping, or any unlawful traffic is strictly prohibited and triggers immediate termination without refund.</li>
              <li><strong>Best-effort lab isolation &amp; wipe limits:</strong> Nodes run behind an upstream default-deny IPv4+IPv6 firewall and lab VLAN; churn performs full <code>luksFormat</code> (new DEK) plus verified <code>unmap</code>/TRIM where supported. SSD wear-leveling and SPI/QSPI flash are not cryptographically erased unless reflashed.</li>
              <li><strong>No live cameras:</strong> Optional RTSP replay loops synthetic, stock, or customer-uploaded <code>.mp4</code> clips only. Ownership disclosure: the founder operates both Node &amp; Bench and Horizon Services (Sentinel &amp; EdgeLab).</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">17. Contact</h2>
            <div className="p-4 rounded-xl bg-surface-alt border border-border">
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
