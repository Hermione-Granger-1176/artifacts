# ADR 0011: Open dependency pull requests on one schedule

- Status: Accepted
- Date: 2027-01-01

## Context

Dependabot and two maintenance workflows opened dependency pull requests at scattered times, and each one needed a person to look at it. A review on January 1, 2027 found four problems:

- Dependabot could not update Pillow, PyYAML, or types-PyYAML. It looks for the lower-case package name, and `pyproject.toml` had capital letters. On October 23, 2026 its security updates for Pillow failed again and again, and the December update for PyYAML failed the same way.
- `make check-overrides` kept every override whenever `npm audit` failed for any reason, so an unrelated advisory hid an override that was no longer needed.
- `refresh-locks.yml` ran every Monday but has opened no pull request since July 6, 2026. `make lock` and `make lock-node` keep a locked version while it satisfies the manifests, so the workflow did not pick up fixes in transitive packages.
- `refresh-action-shas.yml` pinned Actions that a workflow names by tag. The repository settings already reject those, and Dependabot updates the pinned ones.

## Decision

1. Every scheduled Dependabot pull request opens at 09:00 India time, on Monday or on the first day of the month.
2. Minor and patch npm updates stay weekly and apart from majors, so a major that breaks cannot hold back the safe updates. Python, GitHub Actions, and npm majors each get a monthly pull request.
3. Scheduled updates wait 7 days after a release. Most malicious releases are found and removed sooner. Security updates do not wait.
4. The Playwright refresh starts from Dependabot's pull requests on the first day of the month, because GitHub starts cron runs hours late. Only one automatic refresh runs each month, because a second one could reset its branch, reopen a closed pull request, or open another.
5. `pyproject.toml` has lower-case package names, and a test keeps them that way. Pillow 13.0.0 is the exception. `dependency-review` counts a renamed package as a new one and rejects it, because Pillow 13.0.0 has the advisory that [ADR 0010](0010-dependency-audit-exceptions.md) covers. Rename it to `pillow` in the pull request that updates it to a fixed version.
6. The override check lists the npm advisories with and without each override, starting from `package-lock.json`. An override stays when removing it adds an advisory or an affected copy, which is an install path with its version and source. Reviewed exceptions play no part.
7. `make lock-check` in the quick gates replaces the two workflows that refreshed `uv.lock` on Dependabot branches. They have changed no lock file since July 1, 2026 (#62), because Dependabot now updates `uv.lock`. `refresh-locks.yml` and `refresh-action-shas.yml` are removed.

The linkedin-analyzer repository made the same change first, and its [ADR-018](https://github.com/Hermione-Granger-1176/linkedin-analyzer/blob/main/docs/adr/018-dependency-pull-request-schedule.md) has the replay of the override check on past pull requests.

## Rejected alternatives

- One pull request for everything. One broken update would hold back all the others.
- Weekly GitHub Actions updates, as before. Each one runs the full pipeline and needs a review.

## Consequences

- GitHub sends no security alerts for Actions that are pinned to a commit SHA, so a fixed Action can wait up to a month.
- When removing an override moves a vulnerable copy or changes its version, the check keeps the override although it may no longer be needed.
- The check compares copies, not the packages that use them. When the same vulnerable version stays elsewhere in the tree, it can call an override that protects one dependent unneeded.
- The Playwright refresh takes new releases without a wait.
- Nothing repairs a stale `uv.lock` automatically. Run `make lock` and commit the result.

## Validation

The fixed check ran against the November 23, 2026 state of pull request #272, with npm limited to the versions and the `minimatch` advisories of that day. It calls the `minimatch` override still needed on `main` and no longer needed with the ESLint update in #272. That matches what the pull request did. The current advisory database also lists other packages as vulnerable in that state, and they do not change the result.
