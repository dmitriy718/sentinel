# Sentinel 3.0 by Horizon — Product One-Pager

## 100% on-premises GPU camera intelligence—zero cloud video fees, zero video leaks

Sentinel 3.0 turns existing IP, ONVIF, CSI, and USB cameras (including multi-room USB setups via the Sentinel Camera Bridge) into an authenticated, on-premises operations, welfare, and security review platform. Every neural model executes locally on dedicated NVIDIA CUDA GPUs—from compact ARM64 Jetson Orin edge appliances to rackmount GPU servers—so raw video never leaves your building for cloud inference and core monitoring continues throughout an internet outage.

---

## Five pillars of Sentinel 3.0

### 1. 100% On-Premises GPU Sovereignty
- Object detection, trajectory tracking, facial matching, and body-pose kinematics run exclusively on local NVIDIA CUDA hardware.
- Eliminates recurring per-camera cloud video-streaming charges and third-party cloud video exposure.
- Footage and analytics remain strictly inside your site storage and role-scoped tenant boundaries unless an owner explicitly configures an outbound notification or archive integration.

### 2. Smooth AI Vision Live HUD & Live Model Trace
- Source-rate live streaming is decoupled from detector load, delivering fluid live video synchronized with a client-side canvas HUD (`Guard`, `Analyst`, and `Cinematic` operator views).
- Side-by-side **Live Model Trace** streams real-time, metadata-only detector, tracker, zone, face, and physical-event reasoning steps with linked hover highlighting—making AI assistance transparent during live review.

### 3. Tamper-Proof Dual-Owner Footage Integrity
- Finalized evidence clips are locked read-only on disk and sealed into an append-only, per-tenant cryptographic Merkle audit chain, while the web API mounts evidence storage read-only.
- **Two-owner dual control** requires two active tenant owners to approve footage deletion, retention reductions (enforced 7-day minimum floor plus a mandatory 7-day post-approval waiting period), camera coverage reductions, or owner account changes.

### 4. Front-Line Consent-Gated Facial Recognition & People Directory
- **Fail-closed compliance gate**: Facial detection stays off by default and runs only after site jurisdiction and biometric policy acknowledgements are completed on permitted camera audiences—public-facing and closed-gate cameras generate zero face crops.
- **Encrypted People Directory**: Biometric templates and thumbnails are encrypted at rest with purpose-bound keys. Supports watchlists with mandatory human verification, qualitative match bands (`Strong`, `Possible`, `Weak`), a Signed Release Roster, and 7-day automatic expiry for unlinked provisional visitors at consented US sites.

### 5. Early Warning Physical-Event Assistance & Welfare Checks
- **Observable physical kinematics**: Combines multi-person trajectory continuity and 17-keypoint body-pose kinematics to surface observable physical events—including **person-down welfare checks**, close-proximity rapid approaches, sudden contact impulses, multi-person rapid movement, knife-like objects near hands, crowd convergence or dispersal, and owner-zone extended dwell.
- **Operator-first governance**: Paired with site-customizable Standard Operating Procedure (SOP) playbooks, exclusion zones for gyms or rest areas, non-disruptive shadow-mode commissioning, and owner-approved site calibration.
- **Strict identity separation**: Physical-event scoring evaluates scene kinematics only—it never infers emotions or internal motives, never joins to facial identity, and always displays the site policy footer: *"No action is taken against an individual on this alert alone."*

---

## Honest deployment fit & commissioning

Camera compatibility, detection behavior, frame throughput, storage retention, and optional capabilities are validated on your actual cameras, lighting, and target GPU hardware during site commissioning—never hidden behind universal hardware promises or unmeasured accuracy claims. Optional biometric, physical-event, license-plate, and outbound notification workflows require explicit site configuration and policy review.

Pricing, hardware sizing, warranty, support response, and service scope are defined exclusively in your current written Horizon proposal.

## Book a live on-premises demonstration

Schedule a site-specific demonstration with Horizon. We will connect a representative camera (direct IP, local USB, or Camera Bridge), inspect the live GPU runtime and Live Model Trace together, walk through dual-owner evidence controls, and provide a measured sizing summary based on what we observe on your feeds.
