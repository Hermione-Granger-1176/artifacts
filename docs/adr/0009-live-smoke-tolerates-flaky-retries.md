# ADR 0009: Let the live-site smoke check pass on retry

- Status: Accepted
- Date: 2026-12-19

## Context

[ADR 0005](0005-ci-scaling-architecture-and-roadmap.md) set the flake policy: a failed browser test reruns once, and CI fails the run when the retry passes. `update.yml` and `live-site-smoke.yml` both set `ARTIFACTS_FAIL_ON_FLAKY_BROWSER_TESTS=1`.

The smoke check loads the published GitHub Pages site, so its requests depend on a host outside the repository. On 2026-12-19, run 50484313083 failed because Pages answered one SVG request with HTTP 503. The retry passed two seconds later, and the run opened an alert issue for a failure in GitHub's service, not in this repository.

## Decision

1. `live-site-smoke.yml` does not set `ARTIFACTS_FAIL_ON_FLAKY_BROWSER_TESTS`. A smoke test that passes on retry emits the flaky warning and job-summary note, and the run passes.
2. `update.yml` keeps the strict policy for the tests it builds and runs.
3. Two consecutive smoke failures still fail the run and open the alert issue.

## Rejected alternatives

- Allow 5xx responses in the smoke monitor. That would hide a site that stays down.
- Keep the strict policy everywhere. It turns each short Pages outage into an alert issue.

## Consequences

- A short Pages outage shows as a flaky warning on the smoke run instead of an alert issue.
- A smoke regression that fails only some of the time can pass unnoticed unless someone reads the warnings.
