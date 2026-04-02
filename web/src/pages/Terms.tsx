import { COMPANY } from '@/lib/utils';

export function Terms() {
  return (
    <section className="pt-32 pb-20 bg-surface">
      <div className="max-w-3xl mx-auto px-5">
        <h1 className="font-display text-4xl text-content mb-2">Terms of Service</h1>
        <p className="text-sm text-content-muted mb-10">Last updated: April 2, 2026</p>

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
              Sentinel AI is an edge-based artificial intelligence surveillance platform that runs on locally-installed
              hardware (NVIDIA Jetson). The Service includes:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>Hardware: NVIDIA Jetson Orin Nano device and compatible cameras, installed at your premises.</li>
              <li>Software: Sentinel AI software including detection algorithms, dashboard interface, alerting system, and analytics.</li>
              <li>Subscription: Ongoing software updates, feature releases, and customer support.</li>
              <li>Installation: Professional on-site installation and configuration by our team.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">3. Account Registration</h2>
            <p>
              To access certain features of the Service, you must create an account. You agree to provide accurate,
              current, and complete information during registration and to keep your account information updated. You
              are responsible for maintaining the confidentiality of your account credentials and for all activities
              that occur under your account.
            </p>
            <p className="mt-3">
              Password requirements: minimum 12 characters, at least one uppercase letter, one number, and one
              special character.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">4. Subscription and Payment</h2>
            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.1 Pricing</h3>
            <p>
              The Service is offered under monthly subscription plans (Basic, Standard, Premium) as described on our
              pricing page. Prices are in US Dollars and do not include applicable taxes.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.2 Setup Fee</h3>
            <p>
              A one-time setup fee covers hardware, cameras, and professional installation. This fee is non-refundable
              after installation is complete, except during the 7-day trial period.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.3 Billing</h3>
            <p>
              Subscription fees are billed monthly in advance through Stripe. You authorize us to charge your
              designated payment method on each billing date. Failed payments may result in service suspension
              after a 7-day grace period.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.4 Free Trial</h3>
            <p>
              New customers are eligible for a 7-day free trial with Standard tier features. During the trial,
              we install the hardware at your premises at no charge. If you choose not to continue after the trial
              period, we will remove the hardware at no cost. No credit card is required to begin a trial.
            </p>

            <h3 className="font-heading text-base font-medium text-content mt-4 mb-2">4.5 Cancellation</h3>
            <p>
              You may cancel your subscription at any time. Upon cancellation:
            </p>
            <ul className="list-disc pl-5 space-y-1 mt-2">
              <li>Service continues through the end of the current billing period.</li>
              <li>Hardware installed at your premises remains your property.</li>
              <li>Core detection and recording functionality continues to operate.</li>
              <li>Software updates, new features, and customer support are discontinued.</li>
              <li>No refunds are issued for partial billing periods.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">5. Hardware Ownership</h2>
            <p>
              The Sentinel hardware (Jetson device and cameras) becomes your property upon payment of the setup fee.
              You are responsible for the physical security of the hardware after installation. Damage or theft of
              hardware is not covered by the subscription; replacement hardware can be purchased separately.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">6. Data Ownership and Privacy</h2>
            <p>
              You own all data generated by the Sentinel system on your premises, including video footage, detection
              logs, analytics data, and alert records. We do not access, collect, store, or transmit any of this data.
              All processing occurs locally on hardware under your physical control.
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
              <li>Reverse-engineer, decompile, or disassemble the Sentinel software.</li>
              <li>Remove or alter any proprietary notices or labels on the hardware or software.</li>
              <li>Share access credentials with unauthorized individuals.</li>
            </ul>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">8. Service Availability</h2>
            <p>
              Because Sentinel operates on local hardware, service availability is determined by the health of your
              installed hardware and local network — not by our server uptime. We do not guarantee availability of
              remote features (software updates, remote dashboard access) during maintenance periods, which we will
              announce with reasonable notice.
            </p>
          </div>

          <div>
            <h2 className="font-heading text-lg font-semibold text-content mb-3">9. Intellectual Property</h2>
            <p>
              The Sentinel software, AI models, algorithms, user interface, documentation, and all related intellectual
              property are owned by {COMPANY.name} and are protected by copyright, trade secret, and other intellectual
              property laws. Your subscription grants you a non-exclusive, non-transferable, revocable license to use
              the software on the installed hardware for the duration of your subscription.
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
              We reserve the right to modify these Terms at any time. We will provide at least 30 days' notice
              of material changes via email to registered users and by posting updated Terms on this page. Your
              continued use of the Service after the effective date of changes constitutes acceptance.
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
            <h2 className="font-heading text-lg font-semibold text-content mb-3">16. Contact</h2>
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
  );
}
