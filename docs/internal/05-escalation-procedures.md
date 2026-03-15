# Escalation Procedures

When to escalate, who handles what, and how to communicate with the customer during an incident.

## Severity Levels

| Level | Name | Description | Examples |
|-------|------|-------------|----------|
| **S1** | Critical | System completely down. Customer has zero functionality. | API won't start and cannot be recovered, database corruption, hardware failure, Jetson won't boot |
| **S2** | High | Major feature broken. Customer can use the system partially. | Camera not detected after troubleshooting, notifications completely stopped, inference pipeline crash loop, persistent thermal shutdowns |
| **S3** | Medium | Minor feature degraded. Workaround available. | Slow dashboard, occasional false positives, single notification channel failing, disk space warnings |
| **S4** | Low | Cosmetic or informational. No impact on core functionality. | UI styling issue, feature request, documentation question, "how do I" questions |

## SLA Targets

| Severity | First Response | Resolution Target | Update Frequency |
|----------|---------------|-------------------|------------------|
| **S1 — Critical** | 30 minutes | 4 hours | Every 1 hour |
| **S2 — High** | 2 hours | 24 hours | Every 4 hours |
| **S3 — Medium** | 8 hours (business) | 72 hours | Daily |
| **S4 — Low** | 24 hours (business) | Best effort | As needed |

"Business hours" = Monday-Friday 8:00 AM - 6:00 PM, customer's local time zone.

Premium-tier customers receive after-hours support for S1 and S2 issues.

## Contact Chain

### Level 1 — Frontline Support

**Who:** Any support staff member.

**Handles:**
- Password resets
- Basic troubleshooting (restart services, check connectivity)
- Configuration changes (confidence threshold, retention, notification setup)
- Customer questions about features and usage
- S3 and S4 issues
- Initial triage of all incoming tickets

**Tools available:** SSH access to customer Jetsons, this manual, knowledge base.

**Escalate to L2 when:**
- Issue persists after following the troubleshooting steps in [02-common-issues.md](02-common-issues.md)
- Issue requires code changes
- Database corruption suspected
- Hardware failure suspected
- Customer is on Premium tier and requests escalation

### Level 2 — Senior Support / DevOps

**Who:** Senior support engineer or on-call DevOps.

**Handles:**
- S2 issues that L1 could not resolve
- Code-level debugging (reading Python tracebacks, inspecting service behavior)
- Database repairs and migrations
- Deployment of hotfixes
- TensorRT engine rebuilds
- Network and infrastructure issues
- Performance optimization

**Tools available:** All L1 tools plus access to code repository, staging environment, CI/CD pipeline.

**Escalate to L3 when:**
- Bug confirmed in application code that requires a developer to fix
- Model accuracy issues (false positives/negatives that config changes cannot resolve)
- Hardware failure confirmed (Jetson board, GPU, storage device)
- Security incident (unauthorized access, data breach)
- S1 issue that cannot be resolved within 2 hours

### Level 3 — Engineering

**Who:** Development team lead or assigned developer.

**Handles:**
- S1 issues that L2 could not resolve
- Code bugs requiring patches
- Model retraining and accuracy improvements
- Architecture-level issues
- Security incidents
- Data recovery from corrupted databases
- Hardware RMA coordination

**Contact:**
- Engineering Slack channel: `#sentinel-engineering`
- Engineering lead email: eng-lead@horizonsvc.com
- For S1 after hours: engineering on-call rotation (check PagerDuty)

## Escalation Process

### Step 1: Triage

When a ticket comes in:

1. Determine severity based on the table above
2. Check if the customer is Basic, Standard, or Premium tier (affects SLA and available support channels)
3. Log the ticket with: customer name, device ID, severity, symptoms, timestamp

### Step 2: Attempt Resolution

Follow the relevant troubleshooting guide in [02-common-issues.md](02-common-issues.md). Document every step you take:

- Commands run and their output
- Config changes made
- Services restarted
- Whether the issue was reproduced

### Step 3: Escalate (If Needed)

If the issue cannot be resolved at your level:

1. **Document what you tried.** The next level should not repeat your work.
2. **Include diagnostics.** Attach the output of the quick diagnostic checklist from [02-common-issues.md](02-common-issues.md).
3. **Set the escalation severity.** Do not escalate an S4 as S1.
4. **Notify the customer** that the issue is being escalated to a specialist.

**How to escalate:**

| To Level | Method |
|----------|--------|
| L1 to L2 | Reassign ticket in helpdesk + message in `#support-escalations` Slack channel |
| L2 to L3 | Create a GitHub issue in the sentinel repo + message in `#sentinel-engineering` Slack channel. For S1, also page via PagerDuty. |

### Step 4: Track and Update

- Update the ticket with every action taken and every status change
- Provide customer updates at the frequency specified in the SLA table
- When resolved, document the root cause and fix in the ticket

## When to Escalate Immediately (Skip L1)

These situations should go directly to L2 or L3:

| Situation | Escalate To | Why |
|-----------|------------|-----|
| Jetson hardware failure (won't power on, GPU artifacts, storage failure) | L3 | Requires hardware RMA |
| Suspected security breach (unknown user accounts, tampered config) | L3 | Security incident response |
| Data loss (database deleted, clips wiped unexpectedly) | L2 | Data recovery requires expertise |
| Multiple customers affected by the same issue | L2 | Likely a bug in a recent deployment |
| Customer threatening to cancel (Premium tier) | L2 | Retention priority |

## Customer Communication Templates

### Acknowledging a Ticket

> Hi [Customer Name],
>
> Thank you for contacting Horizon Services support. We've received your report about [brief issue description] and have assigned it ticket number [TICKET-ID].
>
> A support engineer will begin investigating within [SLA first response time]. We'll keep you updated on our progress.
>
> Best regards,
> Horizon Services Support

### Escalating to L2

> Hi [Customer Name],
>
> We've been investigating the issue you reported and have determined it requires attention from our senior technical team. Your ticket has been escalated to a specialist who has deeper access to the system internals.
>
> We expect an update within [timeframe based on SLA]. Thank you for your patience.
>
> Best regards,
> Horizon Services Support

### Resolution Notification

> Hi [Customer Name],
>
> The issue you reported ([brief description]) has been resolved.
>
> **Root cause:** [one-sentence explanation]
> **Fix applied:** [what was done]
>
> Please verify that everything is working as expected. If you notice any further issues, reply to this message and we'll reopen the investigation.
>
> Best regards,
> Horizon Services Support

### Scheduled Maintenance Notification

> Hi [Customer Name],
>
> We need to perform a brief maintenance update on your Sentinel AI system. This will involve a service restart and approximately 1-2 minutes of downtime.
>
> **Scheduled time:** [date and time in customer's timezone]
> **Expected downtime:** Less than 2 minutes
> **What's being updated:** [brief description]
>
> Your cameras will continue recording during the update. Alert processing will resume automatically once the update is complete.
>
> If this time does not work for you, please let us know and we'll reschedule.
>
> Best regards,
> Horizon Services Support

## Post-Incident Review

For any S1 or S2 incident that took more than 4 hours to resolve:

1. **Document the timeline** — when the issue started, when it was reported, when each escalation happened, when it was resolved
2. **Identify the root cause** — not just the immediate fix, but why it happened in the first place
3. **Determine preventability** — could monitoring, better defaults, or documentation have prevented this?
4. **Create action items** — file issues for any improvements (monitoring, code fixes, documentation updates)
5. **Share with the team** — post a brief summary in `#support-incidents` for team learning

## On-Call Rotation

After-hours support for S1/S2 issues on Premium-tier customers:

- On-call schedule is managed in PagerDuty
- On-call engineer has SSH access to all customer devices
- On-call engineer has access to the code repository and deployment tools
- Escalation to L3 engineering after hours goes through PagerDuty as well
- On-call handoff happens at 9:00 AM local time on weekdays
