# Update the custom harness

```sh
codex update
```

The plain command uses the alpha channel and gives every committed fork change
priority in overlapping hunks. Run `codex update --check` to see the release,
retained behaviours and required checks. No model call is needed.

The updater also handles compatibility repairs in its private checkout. The
`compatibility_commits` list in `retained-changes.json` names reviewed Git commits.
It can reuse a fix when the merged file matches the original input exactly and the
personal branch still has the exact reviewed result. A newer personal edit wins.
For a new Rust error it accepts only unambiguous `MachineApplicable` suggestions
in retained Rust files, records each repair in Git and replans the build with the
new source hash. It allows two compiler repair rounds per candidate. Warnings,
ambiguous fixes and test failures cannot authorize an installation.

An incompatible API can still require a new port. On failure the existing CLI
stays selected. The private candidate's `result.json` records automatic edits.
Use `--conflicts stop` to disable automatic repairs and inspect conflicts yourself.


This one command gets the newest official alpha release, reapplies the retained
custom changes with custom priority, builds and checks the complete package,
publishes the verified source and selects the new CLI. These steps make no model
requests. Native source patches require compilation; they cannot be applied to a
downloaded executable. Use `--channel stable` for stable releases or
`--channel latest` for the newest release across both channels.

The current personal fork is the authoritative source for the retained changes.
[distribution/retained-changes.json](distribution/retained-changes.json) names the
protected behaviours and their required checks. The initial set preserves all
existing committed custom changes, including Guardian, permissions and EL2;
related execution, network and MCP changes are kept with them.

For each update, the updater saves `native.patch` and `helpers.patch` with their
hashes and exact source/base revisions in the candidate's `patches/series.json`.
It replays these patches against the recorded upstream base and verifies that
the reconstructed tree matches the retained source. It then integrates that tree
with the new release using Git's three-way merge. The explicit recorded base
preserves upstream renames and releases published from different branches.

By default, retained custom changes win overlapping text hunks while unrelated
new upstream changes remain. Structural conflicts, such as a custom deletion
against an upstream edit, select the custom side and record those paths in the
receipt. This does not freeze entire files. Use `--conflicts stop` to retain
conflicts for explicit resolution instead. The updater does not combine another
launcher's independent custom branch. The recognised old `codex+1` command is
retired only after the unified custom package has passed verification.

Generated Cargo workspace version stamps are normalized separately. Actual custom
dependency pins and dependency-edge changes are still three-way merged; they are
not discarded with the generated metadata. Cargo refreshes only workspace entries
against the new source manifests before the candidate is committed.

Integration happens in a private checkout under
`$CODEX_HOME/state/codex-customizations/updates/`. The default
`--conflicts custom` policy resolves overlaps in favour of the retained changes.
With `--conflicts stop`, overlaps leave a staged merge in a retained checkout
with `result.json` and `integration.log`. Applying the custom side does not prove
code compatibility: a failed native build or behaviour check may still require
adapting custom code. An incomplete or failed candidate is not installed.

Use the checkout path printed by the updater to inspect the conflicts. Resolve
the files there, stage the resolved paths, and leave the candidate uncommitted.
Run `codex update --continue` to finish integration and run the normal
verification, build and installation steps. If there is more than one candidate
for this source revision, specify its release tag after `--continue`. A resumed
candidate uses the original upstream tag and digest rather than jumping to a
release published while the conflicts were being resolved. To finish preparing
without building or installing, use `codex update --prepare-only --continue`.

Clean candidates must pass updater tests, the native build and the existing
synthetic package checks. The retained-change contract requires owner permission
defaults, owner MCP/Guardian handling, MCP approvals, Daybreak, steering,
fork-window and native voice checks before installation. Receipts retain the
patch-set identity, protected behaviours, exact tag, source revision and resource
hashes. These checks use disposable profiles and synthetic responses; they do
not establish every possible runtime behaviour or kernel activation.

The verified source is pushed normally to the personal repository before
installation; a failed patch, build, check or push leaves the selected package
unchanged. A newer installed upstream version is never silently downgraded.

The final selection is atomic. Settings, account data, sessions and active chats
are not rewritten or restarted. Running clients retain their loaded executable;
the existing backend handover waits for observed idle time.

Useful checks:

```sh
codex update --check
codex update --prepare-only
codex custom-status
```

`--check` queries release/provenance metadata but does not attempt integration.
`--prepare-only` writes a private candidate and exercises real patch replay and
integration without building or installing the CLI. It may install the required
Rust toolchain to reconcile the workspace lockfile, so it is not read-only.
Alpha is the default channel and must resolve to a published alpha release;
`--channel latest` considers both alpha and stable releases. Custom changes win
overlaps by default; `--conflicts stop` requests explicit conflict resolution.
The updater uses committed fork source. It stops at a dirty source checkout
rather than overwriting it or publishing unreviewed files.

Install or restore the command dispatcher without changing the selected binary:

```sh
python3 local-customizations/distribution/manage.py install-launcher
```

The manifest records the current source baseline, not a permanent update ceiling.
The lower-level `manage.py update --revision ...` command remains available for
installing an explicitly pinned, already-maintained source revision; it is not
the default terminal update path.
