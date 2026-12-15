# People & Front-Line Face Recognition

## Overview & Security-Only Boundary
The **People** page (`/faces`, under **Operations > People**) manages Sentinel 3.0's compliance-gated Front-Line Face Recognition pipeline (`YuNet` face detection + `SFace` 128-dimensional embedding running exclusively on ONNX Runtime NVIDIA CUDA).

> **Strict purpose boundary:** Face recognition in Sentinel is for **site security only** — never for employee productivity tracking, time-and-attendance logging, or behavior scoring. Face recognition is also strictly isolated from Early Warning physical-event detection (`pattern:*` alerts and clips never carry face data and cannot be searched for faces).

### Role Visibility Matrix
| Capability | Viewer | Admin | Owner |
|---|---|---|---|
| View readiness banner on **People** | Yes | Yes | Yes |
| Edit Site Jurisdiction & acknowledge Biometric Policy | No | View only | **Yes** |
| Second/approve privacy-expanding camera or auto-enroll requests | No | Face requests only (on 1-owner sites) | **Yes** (2nd owner, or 24h solo re-confirm) |
| Manage Signed Release Roster & Identities (link, rename, merge, erase) | No | **Yes** (audited) | **Yes** (audited) |
| View live names in Live View **Analyst** mode | No (`Known` / `New` only) | **Yes** | **Yes** (with daily sighting count) |
| View **Sightings** timeline (where and when someone was seen) | No | No | **Owner only** (every read audited) |

---

## 1. Fail-Closed Compliance Onboarding

Sentinel produces **zero head crops** on every camera until all four compliance conditions pass (and upgrades from Sentinel 2.x start paused in `awaiting_confirmation`):

1. **Site Location & Jurisdiction (`1. Site location`)** — A tenant **Owner** enters the site name, 2-letter ISO country code (for example `US`), state or region code (for example `IL`, `TX`, `NY`), optional city, and **Site type** (`Retail`, `Office`, `K-12 school`, `Residential`, `Venue`, or `Other`). Jurisdiction rules determine whether biometric capture or consented auto-enrollment is legally permitted.
2. **Biometric Policy Acknowledgement (`2. Biometric policy`)** — The Owner reviews the versioned biometric governance policy and clicks **I acknowledge**, recording an audited SHA-256 policy digest and timestamp.
3. **Per-Camera Audience Classification (`3. Cameras`)** — Classify **Who it sees** for each camera:
   - `Public-facing (customers, visitors)` — **Blocked by design.** Public-facing cameras never extract head crops or run biometric matching.
   - `Employees only` — Permitted where jurisdiction rules allow; widening to this audience requires dual-control approval.
   - `Consented people only` — Restricted to areas entered solely by people under biometric notice/consent; required for US consented auto-enrollment; widening requires dual-control approval.
   - `Private residence` — Residential scope where permitted by jurisdiction.
4. **Per-Camera Toggle & Dual-Control Approval** — Turning face recognition **Off** or narrowing a camera's audience takes effect **immediately**. Turning face recognition **On** or widening an audience to `Employees only` or `Consented people only` creates a pending change request requiring a second approval:
   - **2 or more Owners:** A **different active Owner** must click **Approve**.
   - **Single Owner:** Either an active **Admin** clicks **Approve**, or the Owner clicks **Re-confirm** after a **24-hour cooling-off period**.

---

## 2. Signed Release Roster & Manual Verification with Written Release

Sentinel 3.0 enforces a strict rule: **no person can carry a stored name or permanent gallery entry without a current, unrevoked written release on the Release Roster.**

### Adding a Signed Release (Zero Document Upload)
Under **Release roster > Add a signed release** (Owners and Admins):
1. Enter the **Signer name**, **Signed on** date, and **Release ends on** date.
2. Select the **Signed release document** file from your computer. **The file itself is never uploaded to Sentinel** — your browser computes its **SHA-256 fingerprint** locally via Web Crypto, and Sentinel stores only that 64-character hex digest (`release_doc_sha256`) so you can prove which physical/electronic document authorized the record. Retain the original signed release in your own compliance archive.
3. Check **What this release covers**:
   - `Automatic enrollment and recognition` — Allows linking and naming the person's enrolled face samples.
   - `Keeping a do-not-re-enroll template after erasure` — Authorizes storing a nameless suppression vector if the person is later erased.
   - `The signer is a minor` — Requires checking **`A parent or guardian signed a verified release`** before Sentinel will accept the roster entry.
4. Click **Add release**.

### Manual Identity Linking & Naming
Legacy plaintext face photo upload routes were removed in Sentinel 3.0 so raw unverified photos cannot bypass live quality and consent gates. Instead, enroll and verify an individual with a written release as follows:
1. Record the individual's signed release on the **Release roster** first.
2. Have the individual appear briefly in front of an approved camera (`IOD >= 40 px`, frontal pose `|yaw| <= 15°`) so Sentinel captures encrypted `SFace` samples as a provisional card, **or** locate their existing card under **Identities** (filter: `Auto-enrolled, unverified`).
3. Click **Link** on the card, select their active **Signed release**, confirm or customize **Name to show** (defaults to the signer's name), and click **Link identity**.
4. Once linked, the `auto-enrolled · unverified` badge changes to **`linked to a signed release`**, the **Rename** button unlocks, and retention is bounded by the earliest of: the release's **term end**, **consent revocation**, **90 days unseen**, or **3 years**.

---

## 3. Consented Auto-Enrollment & 7-Day Provisional Visitors

At **US sites** on cameras classified as **`Consented people only`**, an Owner can request **Automatic enrollment**:
1. Read the site attestation block, check **`I attest that the statement above is true for this site`**, choose a **Daily cap** (`1` to `500` new people per day, default `50`), and click **Request automatic enrollment**.
2. Complete the second approval (second Owner, or Admin / 24-hour Owner **Re-confirm**). Turning automatic enrollment **Off** applies immediately without waiting.
3. When active, novel faces (`cosine < 0.30` against the gallery and not matching any suppression template) are enrolled only after **3 high-quality frontal samples** captured at least **1 second apart** with pairwise consistency (`cosine >= 0.50`). If the daily cap is reached, enrollment pauses automatically until the next day.
4. Each auto-enrolled visitor appears as an unnamed provisional card (**`auto-enrolled · unverified`**):
   - **Cannot be renamed** until linked to a signed release on the roster.
   - Displays a live countdown (`Expires in 6 days 23 h`) and is **automatically and permanently erased after 7 days** if not linked to a signed release.

---

## 4. Merging Duplicate Visitor Cards

Changing lighting, eyewear, or angles can occasionally create two cards for the same person:
1. Under **Identities**, find the primary card you want to keep (prefer the card already **linked to a signed release**, if one exists) and click **Merge**.
2. Select the **Duplicate identity** from the dropdown and click **Merge duplicate**.
3. Sentinel transfers up to **5 total encrypted face samples** to the kept identity (re-binding each sample's AES-256-GCM Additional Authenticated Data to the kept identity ID), moves all historical sighting logs and counts to the kept card, deletes the duplicate's enrollment thumbnail and row, and appends a pseudonymous `faces.identities_merged` block (`HMAC-SHA256` subject references, zero PII) to the Merkle audit chain.

---

## 5. Subject Erasure, Release Revocation & the Suppression List

### Erasing an Identity & Keeping a Do-Not-Re-Enroll Template
When a person requests erasure or leaves the site:
1. Locate their card under **Identities** and click **Erase** (or click **Revoke** on their **Release roster** row to withdraw consent and immediately erase **every** identity and suppression template linked to that release).
2. **Suppression list (`Keep a do-not-re-enroll template`)** — If automatic enrollment is active and the person has a current written release covering `Keeping a do-not-re-enroll template after erasure`, check **Keep a do-not-re-enroll template** and choose that release before clicking **Erase identity**.
   - Sentinel computes one L2-normalized average embedding, encrypts it under a dedicated key (`FaceSuppressionTemplate`), and stores **no name, no thumbnail, and no sighting history**.
   - Future auto-enrollment checks skip anyone matching that suppression vector. The template is deleted automatically when the covering release ends or is revoked (capped at 3 years).
3. **What erasure deletes immediately:**
   - The `KnownFace` identity row, all `KnownFaceSample` encrypted embeddings, and all encrypted `enroll:` thumbnails under `/mnt/sentinel-data/faces`.
   - All non-held sighting rows and `log:` crops. Any sighting row explicitly marked `legal_hold = True` retains its evidentiary crop for the active investigation while **pseudonymizing** the row (`known_face_id = NULL`).
   - Verified data-subject erasure requests execute within the 7-day statutory window unless an Owner records a documented legal-hold exception.
4. **30-Day Re-Appearance Warning:** If an identity is erased *without* a release-backed suppression template while auto-enrollment remains on, **People** displays an amber reminder for 30 days warning that the person may reappear as a new unnamed 7-day provisional visitor if they enter a consented camera view again — revoke their physical site access or turn off auto-enrollment on that camera if needed.

---

## 6. Matching Bands & Owner-Only Sightings

- **Qualitative bands, never percentages:** Recognition requires cosine similarity `>= 0.42` (`>= 0.50` for watchlist alerts), a top-1 vs. top-2 identity margin `>= 0.05`, and **2-of-3** quality-passing frame agreement. Results are always shown as **`Strong match`**, **`Possible match`**, or **`Weak match`** — never as a `%` probability.
- **Owner-only Sightings timeline:** The **Sightings** card at the bottom of **People** is visible **exclusively to active tenant Owners** (Admins see a notice that sightings are owner-only). Sightings are de-duplicated into 10-minute visits, retained for **30 days**, filterable by person, and every timeline load or crop view writes an immutable audit entry (`faces.sightings_viewed`, `faces.sighting_thumbnail_viewed`).
