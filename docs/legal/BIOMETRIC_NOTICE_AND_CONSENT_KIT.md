# Biometric & Video Analytics Notice and Consent Kit (Templates)

> **IMPORTANT LEGAL NOTICE — TEMPLATES REQUIRING REVIEW BY QUALIFIED LEGAL COUNSEL**
>
> Every sign, policy, notice, and written release in this kit is an **adaptable operational template**, **not legal advice**. Biometric privacy statutes (including Illinois BIPA, Texas CUBI, Washington RCW 19.375 & MHMDA, Colorado HB24-1130, NYC Admin. Code § 22-1202 / 6 RCNY § 6-61, California CCPA/CPRA), state employee-monitoring statutes (CT, NY, DE), and EU/EEA/UK data protection and AI laws (GDPR, UK DPA 2018, EU AI Act Art. 50) impose jurisdiction-specific wording, physical signage dimensions, font/color rules, standalone-document rules, and labor-consultation duties.
>
> **Do not post or rely on these templates without first having qualified legal counsel review, customize, and approve all bracketed (`[ ... ]`) fields for each site's exact jurisdiction, industry, and workforce.**

---

## Mapping Templates to Sentinel Compliance Keys

`sentinel/compliance/jurisdictions.py` and `sentinel/patterns/policy.py` surface required notice identifiers per site. Use the mapping below to select the templates required for your deployment:

| Sentinel Requirement Key | Where Required by Sentinel | Corresponding Template in This Kit |
|---|---|---|
| `entrance_sign` | All US & UK sites running Face Recognition | **Template 1** (or **Template 2** at NYC commercial establishments) |
| `nyc_dcwp_sign` | New York City (`US-NY-NYC`) sites running Face Recognition | **Template 2** (NYC DCWP Biometric Identifier Information Sign) |
| `public_biometric_policy` | All US & UK sites running Face Recognition | **Template 3** (Public Biometric Retention & Privacy Policy) |
| `co_biometric_policy_wording` | Colorado (`US-CO`) sites | **Template 3 — Section 4.B** (Colorado 24-month / 45-day clause) |
| `ccpa_limit_spi_contact` | California (`US-CA`) sites | **Template 3 — Section 6** (CCPA Notice at Collection & Limit SPI) |
| `employee_monitoring_notice` | Sites with employee coverage (Face Recognition or Early Warning `CT, NY, DE, CA`) | **Template 4** (Employee Video & Electronic Monitoring Notice) |
| `written_release` | `US-IL`, `US-TX`, `US-WA`, `US-CO`, `GB`, all `consented_population` / auto-enroll cameras, & minors | **Template 5** (Standalone Written Biometric Consent & Release) |
| `uk_privacy_information` & `EU_NOTICE_TEXT` | All EU/EEA/UK Early Warning sites & UK Consented Face Recognition sites | **Template 6** (EU/EEA/UK Privacy Information & EU AI Act Art. 50 Notice) |

---

## Template 1: Physical Entrance Notice Sign (`entrance_sign`)

*Post clearly and conspicuously in high-contrast lettering at eye level at every monitored entrance, prior to the point where an individual enters the camera's field of view.*

```text
================================================================================
                        SECURITY CAMERA & BIOMETRIC NOTICE
================================================================================

This facility ([FACILITY / ORGANIZATION LEGAL NAME]) uses on-premises security
cameras equipped with local video analytics and facial recognition technology
at designated entrances for site security and safety purposes.

  • ON-DEVICE PROCESSING ONLY: Biometric templates are encrypted locally on
    on-premises equipment and are NEVER sold, leased, traded, or streamed to
    external cloud databases.
  • HUMAN VERIFICATION REQUIRED: Alerts indicate a possible match or observable
    physical safety event for trained staff review. No automated adverse action
    or automated decision is taken without human verification.
  • RETENTION & RIGHTS: Sighting logs are retained for at most [30] days unless
    preserved for an active security incident. Review our complete Biometric
    Retention Schedule, Privacy Policy, and how to exercise your privacy rights
    or contest an enrollment at:

        [HTTPS://EXAMPLE.COM/BIOMETRIC-POLICY]   [INSERT HIGH-CONTRAST QR CODE]

Operator / Privacy Contact: [PRIVACY@EXAMPLE.COM | +1 (___) ___-____]
Policy Version: [2026-12-14]
================================================================================
```

---

## Template 2: New York City DCWP Biometric Identifier Information Sign (`nyc_dcwp_sign`)

*Required under **N.Y.C. Admin. Code §§ 22-1201–22-1205** and **6 RCNY § 6-61** at every customer entrance of a commercial establishment in New York City (Manhattan, Brooklyn, Queens, The Bronx, Staten Island) that collects, retains, converts, stores, or shares biometric identifier information. Counsel must verify compliance with the official NYC Department of Consumer and Worker Protection (DCWP) model sign layout, minimum physical dimensions, font size, and contrasting color specifications under 6 RCNY § 6-61.*

```text
================================================================================
              ATTENTION CUSTOMERS: BIOMETRIC IDENTIFIER INFORMATION
================================================================================

[LEGAL NAME OF COMMERCIAL ESTABLISHMENT] collects, retains, converts, and
stores biometric identifier information (facial geometry templates generated
by on-premises security cameras) for site security and loss-prevention
purposes.

  • Biometric identifier information is encrypted and stored locally on-site
    in accordance with our written retention schedule ([URL / QR CODE]).
  • [LEGAL NAME OF COMMERCIAL ESTABLISHMENT] DOES NOT sell, lease, trade, use
    for commercial profit, or otherwise share your biometric identifier
    information in exchange for anything of value.

Questions or Privacy Requests: [CONTACT EMAIL / PHONE / PHYSICAL ADDRESS]
================================================================================
```

---

## Template 3: Public Biometric Retention & Privacy Policy (`public_biometric_policy`)

*Publish at a publicly accessible URL (linked from entrance signage QR codes) and keep a printed copy available on-site. Covers **Illinois BIPA (740 ILCS 14/15(a))**, **Texas CUBI (Tex. Bus. & Com. Code § 503.001)**, **Colorado HB24-1130 (C.R.S. § 6-1-1314 `co_biometric_policy_wording`)**, and **California CCPA/CPRA (`ccpa_limit_spi_contact`)**.*

```markdown
# Public Biometric Information Privacy & Retention Policy

**Effective Date:** `[YYYY-MM-DD]` · **Policy Version:** `[2026-12-14]`
**Controller / Operator:** `[Organization Legal Name, Address, Email, Phone]`

## 1. Scope & Purpose of Biometric Processing
`[Organization Name]` operates on-premises Sentinel security appliances at designated
facilities. Where permitted by local law and enabled for a facility, Sentinel extracts
128-dimensional mathematical face templates and associated verification thumbnails
solely for **physical site security**:
1. Recognising individuals who have executed a valid consent or release (or authorized
   employees where permitted by law) at designated entrances; and
2. Flagging enrolled incident-linked watchlist subjects (where permitted by law;
   disabled in Illinois, Texas, Colorado, and the EU/EEA) for **human verification**.

Biometric data is **never** used for employee productivity tracking, behaviour scoring,
marketing, profiling, or automated decision-making. Every match is treated as a
"possible match" requiring human verification before any action is taken.

## 2. Prohibition on Sale, Lease, Trade, or Cloud Disclosure
`[Organization Name]` never sells, leases, trades, or otherwise profits from biometric
identifiers or biometric information. Biometric templates never leave the on-premises
appliance and are not disclosed to third parties except where required by a valid
warrant, subpoena, or court order, or as strictly necessary to complete a documented
legal-hold investigation.

## 3. On-Premises Security, Encryption & Backup Controls
- **Encryption at rest and in transit:** Face templates (`AES-256-GCM`, purpose-bound
  HKDF key `face-embedding-v1` with row-bound Additional Authenticated Data) and face
  thumbnails/crops (`face-media-v1`) are encrypted on the appliance using a reasonable
  standard of care at least as protective as the manner in which `[Organization Name]`
  protects its other confidential and sensitive information.
- **Database backups:** Routine encrypted database backups retain ciphertext records on
  a rolling schedule of at most `[7 / ___]` backup generations (maximum backup age:
  `[___]` days). `[Operator custody note: local on-appliance recovery sets in
  /mnt/sentinel-data/backups/ include secrets/encryption.key for atomic disaster
  recovery; exclude secrets/encryption.key (or store it under separate offline custody)
  when exporting routine off-appliance database archives so expired or erased templates
  cannot be decrypted from routine off-appliance backup archives.]`

## 4. Retention & Permanent Destruction Schedule

### A. General Destruction Rules
Biometric identifiers and templates are permanently destroyed upon the **earliest** of:
1. The initial purpose for collecting or obtaining such biometric data has been
   satisfied (for example, end of employment, expiration of a visitor pass, or
   revocation/withdrawal of consent);
2. **Sighting logs & match crops:** Automatically purged **`30` days** after capture
   (unless an individual clip/crop is placed under documented incident legal hold, in
   which case identity links are severed upon erasure and the crop is destroyed once
   the hold ends);
3. **Automatic enrollment at consented US sites (if enabled):** Unlinked provisional
   visitor templates are permanently erased **`7` days** after initial capture. Once
   linked to a signed release, templates are erased at the earliest of: (a) the signed
   release expiration date, (b) withdrawal of consent, (c) **`90` days** without a
   sighting, or (d) **`3` years** after linking;
4. **Do-not-re-enroll suppression templates (optional, consented only):** Where an
   individual signs a specific release asking not to be automatically re-enrolled,
   only a nameless encrypted vector (no photo, no name) is kept until the release end
   date or at most **`3` years**, then permanently destroyed;
5. **Illinois facilities (740 ILCS 14/15(a)):** Never later than **`3` years** after the
   individual's last interaction with `[Organization Name]`;
6. **Texas facilities (Tex. Bus. & Com. Code § 503.001(c)(3)):** Never later than
   **`1` year** after the date the purpose for collecting the identifier expires.

### B. Colorado Biometric Policy Clause (C.R.S. § 6-1-1314(2)(a))
For Colorado facilities and residents, biometric identifiers and biometric data are
permanently deleted at the **earliest** of:
- The date upon which the initial purpose for collecting the biometric identifier or
  data has been satisfied;
- **`24` months** after the individual last interacted with `[Organization Name]`; or
- **`45` days** after `[Organization Name]` determines that storage is no longer
  necessary, adequate, or relevant to the express processing purpose identified at
  collection.
In the event of a data security incident affecting biometric identifiers, notification
will be provided in accordance with C.R.S. § 6-1-716 and CPA regulations.

### C. Non-Biometric Compliance Receipt After Erasure
Following biometric erasure, `[Organization Name]` retains only the non-biometric
signed consent/release document hash and consent/withdrawal timestamps—keyed to an
irreversible pseudonymous audit reference (`subject_ref`) containing **no photograph
and no biometric template**—for **`5` years** solely to demonstrate statutory compliance.

## 5. Access, Erasure, Withdrawal & Contest / Appeal Channel
Any individual may withdraw consent, request confirmation/export of their records,
request permanent erasure, or contest a mistaken match or watchlist enrollment by
contacting:
- **Email / Web Intake:** `[privacy@example.com / https://example.com/privacy-request]`
- **Telephone / Mail:** `[+1 (___) ___-____ · Postal Address]`
Verified requests are acknowledged within `[5]` business days and fulfilled within
statutory deadlines (and within `[7–30]` days for verified erasure requests).

## 6. California Notice at Collection & Right to Limit Use of Sensitive Personal Information (CCPA/CPRA)
For California residents (Cal. Civ. Code §§ 1798.100, 1798.121, 1798.140(ae)):
- **Category collected:** Sensitive Personal Information — biometric information
  (128-d encrypted facial templates and verification crops) and on-premises security
  video footage.
- **Purpose:** Solely to ensure physical security and safety of premises (a permitted
  security purpose under CCPA Regs. § 7027(m)). We do **not** sell or "share" (for
  cross-context behavioral advertising) biometric or other personal information.
- **Retention:** As specified in Section 4 above.
- **Right to Limit Use of My Sensitive Personal Information (`ccpa_limit_spi_contact`)
  & CCPA Rights (Know, Delete, Correct, Non-Discrimination):** Submit requests at
  `[https://example.com/limit-spi]` or email `[ccpa-privacy@example.com]` / call
  `[Toll-Free Number]`.
```

---

## Template 4: Employee Video & Electronic Monitoring Notice (`employee_monitoring_notice`)

*Provide in writing (and post conspicuously in employee areas) **prior** to activating cameras viewing employee areas. Designed to address **Sentinel Early Warning (`NOTICE_VERSION = "2026-12-15"`)** and **Face Recognition** across **Connecticut (Conn. Gen. Stat. § 31-48d — electronic monitoring including video)**, **New York (N.Y. Civ. Rights Law § 52-c — electronic monitoring prior written notice & acknowledgement)**, **Delaware (Del. Code tit. 19, § 705 — electronic monitoring prior notice & acknowledgement)**, and **California (CCPA Workforce Notice at Collection)** — **each statutory scope must be verified with employment counsel**.*

```markdown
# Written Notice of Workplace Security Video & Safety Analytics Monitoring

**Employer:** `[Employer Legal Name]` · **Facility:** `[Site Name & Address]`
**Notice Version:** `[2026-12-15]` · **Effective Date:** `[YYYY-MM-DD]`

## 1. Notice of Monitoring & Covered Areas
Please be advised that `[Employer Legal Name]` operates on-premises security cameras
in designated areas of `[Site Name]` (`[list covered entrances, corridors, loading
docks, or common work areas; note that restrooms, locker rooms, changing areas, and
designated private break rooms are NEVER monitored]`).

Depending on facility configuration, cameras use on-premises Sentinel software for:
- `[ ]` **Physical Safety & Early Warning Video Analysis:** Automated analysis of body
  movement geometry on camera video to flag observable physical safety events—such as
  a person falling (`person_down` welfare check), rapid physical contact, or a
  knife-like object near a hand—for live human review. **This feature does not
  identify individuals, does not recognize faces, does not record audio, and does not
  infer emotions.**
- `[ ]` **Entrance Face Recognition (only where separately authorized and consented
  per law):** On-premises matching against enrolled templates as described in our
  Public Biometric Policy (`[URL]`). *(Note: Enrollment in consent-required states
  requires a separate standalone Written Biometric Release — Template 5).*

## 2. Strict Purpose Limitation & Non-Interference Rights
1. **No Productivity or Performance Scoring:** Video analytics are used **exclusively**
   for physical workplace safety, medical welfare assistance, and site security. They
   are **never** used to measure work speed, break frequency, attendance productivity,
   or routine job performance.
2. **Human Review Required:** Every alert is reviewed by authorized personnel on the
   live feed. **No disciplinary or adverse employment action is ever taken against an
   individual based on an automated alert alone.**
3. **Protected Concerted Activity (NLRA):** Nothing in this monitoring program is
   intended to monitor, chill, or interfere with employees' rights to engage in
   protected concerted activity under Section 7 of the National Labor Relations Act or
   applicable state labor laws.
4. **Retention & Privacy Contact:** Standard security clips are retained for `[__]`
   days (`>= 7` days; shadow/diagnostic clips `<= 30` days) unless preserved for a
   documented safety or security incident. Direct questions or privacy requests to
   `[HR / Privacy Contact Name, Email, Phone]`.

---

### Employee Receipt & Acknowledgement (Required for NY § 52-c / DE § 705 Records)
*I acknowledge that I have received and read this Written Notice of Workplace Security
Video & Safety Analytics Monitoring prior to its implementation (Note: signing below
acknowledges receipt of notice only and **does not** constitute biometric consent; any
biometric enrollment requires a separate voluntary Written Biometric Release).*

Employee Printed Name: ___________________________   Employee ID: ______________
Employee Signature:    ___________________________   Date:        ____/____/20__
```

---

## Template 5: Standalone Written Biometric Consent & Release (`written_release`)

*Use as a **standalone document** (never buried inside an employment handbook, general terms of service, or general admission ticket) for **Illinois BIPA (740 ILCS 14/15(b))**, **Texas CUBI (§ 503.001)**, **Washington (RCW 19.375 & MHMDA RCW 19.373)**, **Colorado (C.R.S. § 6-1-1314)**, **UK consented-population enrollments**, and **all `consented_population` / automatic-enrollment sites**.*

```markdown
# Standalone Informed Written Biometric Consent & Release

**Organization ("Operator"):** `[Organization Legal Name, Physical Address]`
**Facility Covered:** `[Site Name]` · **Public Biometric Policy URL:** `[URL]`

> **Read Carefully Before Signing:** This is a standalone release authorizing the
> collection, local encryption, storage, and security use of your facial biometric
> data on on-premises Sentinel equipment. Signing is **voluntary** `[counsel: verify
> voluntary alternative access procedure, e.g., physical badge/reception check-in,
> especially under CO C.R.S. § 6-1-1314, WA MHMDA, and employment/GDPR rules]`.

## 1. What Is Collected, How It Works & Purpose
1. **Biometric Data Collected:** Photographs/video crops of your face and 128-dimensional
   mathematical facial geometry templates (`SFace` embeddings) derived from them.
   *(In Washington State, this authorization also serves as your standalone valid
   authorization for biometric processing under RCW 19.375 and RCW 19.373 / MHMDA as
   strictly necessary to provide the requested consented-facility security recognition).*
2. **Specific Purpose:** Exclusively for on-premises physical site security and visitor/
   member/staff recognition at designated `[consented_population / entrance]` cameras
   at `[Site Name]`, with human verification of alerts.
3. **Zero Sale or Cloud Transfer:** Your biometric template is encrypted with AES-256-GCM
   on the local facility appliance, is **never** sold, leased, traded, or shared for
   commercial gain, and is **never** uploaded to external cloud servers.

## 2. Term of Authorization & Permanent Destruction Schedule
- **Authorization Start Date:** `[YYYY-MM-DD]`
- **Authorization Expiration Date (`term_end` — MUST NOT EXCEED 3 YEARS):** `[YYYY-MM-DD]`
- Your biometric template and images will be permanently erased at the **earliest** of:
  (a) the Expiration Date above, (b) your withdrawal of this release, (c) **`90` days**
  without being seen at the facility (for linked auto-enrolled identities), (d) the
  applicable state statutory maximum (**1 year** in Texas; **24 months** inactivity /
  **45 days** post-necessity in Colorado; **3 years** in Illinois), or (e) **`3` years**
  from linking. Sighting logs expire after **`30` days**. A non-biometric hash of this
  signed form (with no photo and no biometric vector) is kept for 5 years to document
  compliance.

## 3. Select Your Voluntary Scope Options (Initial / Check Applicable Boxes)

- `[ ]` **Option A — Standard Enrolled Recognition:** I authorize `[Organization Name]`
  to collect, encrypt, store, and match my facial biometric template from enrollment
  photos I provide.
- `[ ]` **Option B — Automatic Enrollment on Consented-Population Cameras
  (`covers_auto_enrollment`):** I understand and agree that designated interior
  `consented_population` cameras at `[Site Name]` may automatically capture 3 facial
  samples when an unrecognized person enters, holding a temporary provisional record
  for up to **7 days** so facility administrators can link it to this signed release
  (and permanently deleting it after 7 days if unlinked).
- `[ ]` **Option C — "Do-Not-Re-Enroll" Nameless Suppression Template
  (`covers_suppression` — Optional Opt-Out Aid):** Instead of (or upon erasing) my
  named identity, I authorize `[Organization Name]` to retain **only** a nameless
  encrypted suppression vector (no name, no photo, no sighting logs) until the
  Expiration Date above (max 3 years) solely to prevent consented cameras from
  creating a temporary 7-day provisional visitor card when I walk past.

## 4. Right to Withdraw at Any Time
You may revoke this release and trigger immediate permanent erasure of your biometric
records at any time, free of charge and without retaliation, by contacting
`[privacy@example.com | +1 (___) ___-____]` or notifying `[On-Site Administrator]`.

---

### Individual Signature (Adults 18+ / Age of Majority)
Full Legal Name (`signer_name`): _______________________________________________
Signature: _______________________________   Date & Time (`signed_at`): _________

### Mandatory Verified Parental / Legal Guardian Release for Minors (`is_minor = true`)
*Sentinel blocks enrollment of any minor under every label unless verified parental/
legal guardian consent is recorded (`parental_release = true`).*

Minor's Full Name: ___________________________   Minor's Age / DOB: ____________
Parent / Legal Guardian Full Name: _____________________________________________
Relationship to Minor & Verification Method (`[ID / In-Person Verification]`):
_______________________________________________________________________________
Parent / Guardian Signature: _________________________   Date: ____/____/20__
```

### Recording the Executed Release in Sentinel (`/api/faces/releases`)
1. Archive the executed PDF/scan in your secure compliance repository.
2. Compute its 64-character lowercase SHA-256 digest:
   ```bash
   sha256sum signed-release-jane-doe.pdf
   ```
3. Register the release in **People -> Release Roster** (`POST /api/faces/releases`) supplying `signer_name`, `signed_at`, `term_end` (`<= 3 years`), `release_doc_sha256`, `covers_auto_enrollment`, `covers_suppression`, `is_minor`, and `parental_release`. Sentinel anchors `faces.release_added` with `release_doc_sha256` in the tenant's Merkle audit chain.

---

## Template 6: EU / EEA / UK Privacy Information & EU AI Act Art. 50 Notice (`uk_privacy_information` & `EU_NOTICE_TEXT`)

*Use a **two-layer approach** per EDPB Guidelines 3/2019 on Video Devices and **EU AI Act (Regulation (EU) 2024/1689) Article 50**: post the **First-Layer Physical Sign** at every perimeter entrance prior to camera fields of view, linking via QR code and URL to the **Second-Layer Full GDPR Arts. 13/14 Information Sheet**.*

### Layer 1: Physical Entrance Sign (EU / EEA / UK — Early Warning Video Analysis)

```text
================================================================================
                  VIDEO SURVEILLANCE & SAFETY ANALYTICS NOTICE
                   (GDPR Art. 13 · EU AI Act Art. 50 Notice)
================================================================================

This area is covered by video analysis that flags observable physical events
(such as a person falling or an object resembling a knife near a hand) for
review by staff.

  • NO FACE RECOGNITION OR EMOTION INFERENCE: The system does not recognise
    faces or identify people, does not capture audio, and does not infer
    emotions. (Live 1:N facial recognition is disabled across the EU/EEA.)
  • HUMAN REVIEW ONLY: Alerts are reviewed by a trained person; no decision is
    taken about anyone automatically (GDPR Art. 22).

Data Controller:  [CONTROLLER LEGAL NAME & ADDRESS]
DPO / Privacy:    [DPO@EXAMPLE.COM | TELEPHONE]
Lawful Basis:     [GDPR Art. 6(1)(f) Legitimate Interests — Physical Safety /
                   Art. 9(2)(c) Vital Interests for Emergency Fall Assistance]
Retention:        Maximum [__] days (diagnostic clips <= 30 days) unless held
                  for a documented incident.
Your Rights:      Access, erasure, restriction, objection (Art. 21), and right
                  to lodge a complaint with [COMPETENT SUPERVISORY AUTHORITY].

Full Privacy & DPIA Summary: [HTTPS://EXAMPLE.COM/EU-VIDEO-PRIVACY]  [QR CODE]
================================================================================
```

### Layer 2: Full GDPR Arts. 13/14 Information Sheet & UK DPA 2018 Addendum

```markdown
# Video Safety Analytics Privacy Notice (EU/EEA/UK)

1. **Data Controller & DPO:** `[Legal Entity Name, Registered Address, DPO Contact,
   and Art. 27 Representative if applicable]`.
2. **What Processing Occurs (Early Warning: Physical Events):** On-premises Sentinel
   appliances process local CCTV video to detect 2D body-pose movement geometry for
   `[list enabled patterns — e.g., person_down welfare checks, weapon_near_hand]`.
   - At workplace and school sites in the EU/EEA/UK, interpersonal confrontation
     patterns are permanently disabled in software.
   - No video or derived features leave the premises. No face identity, Re-ID profile,
     or natural-language search index is linked to Early Warning clips.
   - `[Include only if sampling_opt_in is enabled:]` Derived movement measurements
     (18 floating-point numbers; no images, no skeletons, no identities) from randomly
     sampled moments are kept for up to 30 days to calibrate alerts for this site, and
     deleted when a calibration is approved. Covered by the uploaded site DPIA.
3. **Lawful Basis:** GDPR Art. 6(1)(f) legitimate interests in site physical safety and
   rapid first-aid assistance `[describe balancing test summary]`; where a `person_down`
   welfare check incidentally depicts a medical emergency, GDPR Art. 9(2)(c) protection
   of vital interests `[or cite applicable national / occupational-safety condition]`.
4. **Recipients & International Transfers:** Zero international data transfers; footage
   is accessed solely by authorized on-site safety/security personnel and disclosed
   externally only when required by law for a verified emergency or police investigation.
5. **Retention Periods:** Standard alert clips: `[__]` days; shadow/timeline-only clips:
   `min(30 days, site retention)`; opt-in scalar calibration samples (if enabled): at
   most `30` days.
6. **Your Data Protection Rights:** Under GDPR / UK GDPR Arts. 15–22, you have the right
   to request access, rectification, erasure, restriction of processing, and to **object
   at any time on grounds relating to your particular situation (Art. 21)** by
   contacting `[DPO Email / Address]`. No automated decision-making (Art. 22) takes
   place. You also have the right to lodge a complaint with `[Supervisory Authority Name
   & URL — e.g., BfDI / State LDA, CNIL, Autoriteit Persoonsgegevens, or UK ICO]`.

---

### UK-Only Addendum: Consented-Population Face Recognition (`GB` Sites Only)
*(Include ONLY at United Kingdom facilities where `consented_population` Face
Recognition has been separately approved via a UK DPIA and Appropriate Policy Document;
delete this addendum for all EU/EEA sites, where 1:N Face Recognition is disabled.)*

- **UK GDPR Art. 6 & Art. 9 / DPA 2018 Basis:** Explicit written consent (`Art. 6(1)(a)`
  & `Art. 9(2)(a)`) via standalone Written Release for every person entering the
  `consented_population` area `[and, ONLY if incident watchlist is enabled, UK GDPR
  Art. 6(1)(f) + DPA 2018 Schedule 1 Part 2 para. 10 preventing/detecting unlawful acts,
  supported by our Schedule 1 Part 4 Appropriate Policy Document ref: ___]`.
- **UK Retention Cap:** Sighting logs are retained for at most **`30` days**; enrolled
  templates are encrypted locally and erased immediately upon consent withdrawal or
  release expiry. Contact `[UK DPO Contact]` or the Information Commissioner's Office
  (`https://ico.org.uk`).
```
