# ─── CI runs @ci ──────────────────────────────────────────────────────────────

.PHONY: ci-runs ci-pages-runs ci-run ci-rerun ci-dispatch ci-caches ci-cache-delete ci-run-log ci-job-log ci-watch ci-failures

# Default run for CI-run targets: the run= value, else the latest run on the
# current branch, resolved through the gh helper (same source as ci-failures).
# Empty when nothing resolves, and the target's guard then fails.
RUN_ID = $(if $(run),$(run),$(strip $(shell $(GH) latest-run-id 2>/dev/null)))

ci-runs: ## List recent CI workflow runs
	gh run list -L "$(if $(limit),$(limit),10)"

ci-pages-runs: ## List recent build-and-deploy runs of update.yml (make ci-pages-runs [limit=N] [branch=name], defaults to main)
	gh run list -L "$(if $(limit),$(limit),20)" --workflow update.yml --branch "$(if $(branch),$(branch),$(MAIN_BRANCH))"

ci-run: ## Show one CI workflow run (make ci-run [run=ID], defaults to this branch's latest)
	@run_id="$(RUN_ID)"; \
	test -n "$$run_id" || { printf 'Usage: make ci-run run=123456 (or run on a branch with a resolvable latest run)\n' >&2; exit 1; }; \
	gh run view "$$run_id"

ci-rerun: ## Re-run one CI workflow run (make ci-rerun [run=ID] [failed=1], defaults to this branch's latest)
	@run_id="$(RUN_ID)"; \
	test -n "$$run_id" || { printf 'Usage: make ci-rerun run=123456 (or run on a branch with a resolvable latest run)\n' >&2; exit 1; }; \
	gh run rerun "$$run_id" $(if $(filter 1,$(failed)),--failed)

# Re-running a run that already uploaded an artifact leaves two artifacts with
# the same name, which the deploy step rejects. Start a fresh run with ci-dispatch
# instead.
ci-dispatch: ## Start a fresh workflow run (make ci-dispatch workflow=update.yml [ref=branch] [inputs="key=value ..."])
	$(call need,workflow,make ci-dispatch workflow=update.yml [ref=branch] [inputs="key=value ..."])
	gh workflow run "$(workflow)" $(if $(ref),--ref "$(ref)") $(foreach kv,$(inputs),-f "$(kv)")

# Sorted by size, largest first.
ci-caches: ## List Actions caches, largest first (make ci-caches [limit=N] [key=prefix])
	gh cache list --limit "$(if $(limit),$(limit),30)" --sort size_in_bytes --order desc $(if $(key),--key "$(key)")

# gh takes an id or a key in the same positional slot, so `cache` holds either.
# A key is unique only per ref. gh resolves it against the current branch unless
# ref= names another.
ci-cache-delete: ## Delete one Actions cache (make ci-cache-delete cache=ID_or_key [ref=refs/heads/BRANCH])
	$(call need,cache,make ci-cache-delete cache=1234 OR cache=my-cache-key [ref=refs/heads/main])
	gh cache delete "$(cache)" $(if $(ref),--ref "$(ref)")

ci-run-log: ## Show failed logs for one CI workflow run (make ci-run-log [run=ID], defaults to this branch's latest)
	@run_id="$(RUN_ID)"; \
	test -n "$$run_id" || { printf 'Usage: make ci-run-log run=123456 (or run on a branch with a resolvable latest run)\n' >&2; exit 1; }; \
	gh run view "$$run_id" --log-failed

ci-job-log: ## Show logs for one CI job (make ci-job-log run=ID job=ID)
	@test -n "$(run)" -a -n "$(job)" || (printf 'Usage: make ci-job-log run=123456 job=789\n' >&2; exit 1)
	gh run view "$(run)" --job "$(job)" --log

ci-watch: ## Watch one CI run until done (make ci-watch [run=ID], defaults to this branch's latest)
	@run_id="$(RUN_ID)"; \
	test -n "$$run_id" || { printf 'Usage: make ci-watch run=123456 (or run on a branch with a resolvable latest run)\n' >&2; exit 1; }; \
	gh run watch "$$run_id" --exit-status

ci-failures: ## Show failed-step logs for this branch's latest run (make ci-failures [run=ID])
	@$(GH) ci-failures $(if $(run),--run $(run))
