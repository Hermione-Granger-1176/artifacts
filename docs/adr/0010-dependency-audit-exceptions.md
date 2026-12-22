# ADR 0010: Review dependency audit exceptions and limit their lifetime

- Status: Proposed
- Date: 2026-12-22

## Context

[ADR 0001](0001-root-publishing-platform.md) requires CI to stop when a security check fails. An advisory can block a deployment before a maintainer publishes a fix. A suggested upgrade can also be unusable. In [PR #217](https://github.com/Hermione-Granger-1176/artifacts/pull/217), npm suggested a major downgrade of Stylelint for a finding in braces.

## Decision

1. Prefer a compatible fixed version. Check both direct and transitive dependencies. If the affected operation is reachable from untrusted input, remove or isolate that path before considering an exception.
2. For an unresolved finding, trace the installed version, callers, inputs and deployment scope. Record the evidence and advisory link in the PR. Keep the audit blocked if the evidence does not establish limited exposure.
3. Add one entry per package and advisory in the appropriate section of `config/security_audit.json`. Use the reason to record the reviewed version, exposure, remaining risk and changes that require reassessment. The audit matches the package and advisory or alias. It does not enforce the version in the reason.
4. Set `ignore_only_without_fix` explicitly to `true` so a reported fix reopens the finding. Use `false` only when the reported remedy is unsuitable. Document why and how to check for a compatible release.
5. Choose a near-term `review_by` date based on exposure and the upstream release schedule. Review sooner if inputs, use or versions change. At the deadline, repeat the assessment before any renewal. The audit rejects an entry after its review date.
6. When a compatible fix ships, upgrade and remove the exception together. Remove unused entries as well. Run `make security` and `make ci` to verify the change.

## Rejected alternatives

- Skipping a failing audit hides unrelated advisories.
- Keeping open-ended exceptions lets old assumptions survive changes in the code or its inputs.

## Consequences

A passing audit can include reported exceptions. The underlying vulnerability remains until the affected dependency is fixed or removed. Reviewers assess exposure and the suitability of a remedy. The [dependency audits](../checks.md#dependency-audits) enforce matching, expiry and the configured fix checks.
