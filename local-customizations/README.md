# Local CLI customizations

The primary source is `romil-bijarnia/codex`, branch `main`. Its exact upstream
release base is recorded in `distribution/manifest.json`. The native customizations
and helpers are ordinary tracked source files. The local checkout is `$HOME/Work/codex`.

Use [UPDATE.md](UPDATE.md) for the one-command `codex update` workflow: get the
newest official alpha release, replay the retained custom patches with custom
priority, build, check and select the complete package. `--channel stable`
selects stable releases; `--channel latest` considers both channels.
The protected behaviours and required checks are recorded in
[distribution/retained-changes.json](distribution/retained-changes.json); the
initial set keeps all current custom changes, including Guardian and permissions.
Exact patches and their hashes are retained with each update candidate.
Custom changes win overlapping hunks by default, while unrelated upstream changes
remain. Structural custom-side resolutions are recorded. `--conflicts stop`
retains overlaps for explicit resolution. Native build and behaviour checks remain
mandatory before installation, including when custom priority resolves a merge.
The manifest is the current baseline, not a permanent update ceiling.
See [WORKFLOW.md](WORKFLOW.md) for the original pinned-source build workflow.
The build in `distribution/` verifies the exact release tag,
commit, source workspace version and official resource checksum. The native
version follows the pinned release; complete package provenance includes the custom source SHA.
The original 0.166.0 `SNAPSHOT.json` and macOS recipes below are historical,
not current installation instructions or evidence about the selected Linux build.

Included:
- The permission-status footer source patch, its snapshot, and the release lockfile correction.
- The launcher and immediate idle-chat unloading.
- Native Linux EL2 selection without automatic review, saved startup choice, input scrolling and Daybreak behavior.
- Cyber model selection preserves the current permission profile and reviewer.
- Use the upstream `[tools.experimental_request_user_input]` setting with `enabled = false` for ordinary chat questions.
- The native Linux allocator repair and current doctor source fixes.
- The global AGENTS.md migration and repository-preservation rule.
- The terminal `codex visualize` command and its tests.
- The optional setup-reminder helper, including its existing package/resource safeguards.
- The exact-version native build, staging and terminal-colour test helpers.

The old custom `/terminate` integration is retired. Standard `/exit` and `/quit`
are used instead. Immediate release uses the upstream `thread_unload_delay_secs = 0`
setting; it is not a replacement lock implementation. A chat still open in
another client, or still doing work, is not forcibly unlocked.

No custom system prompt is bundled or installed by this fork. The personal
harness retains its existing instruction configuration; global AGENTS.md is
separate personal context. Account data and memory settings are not replaced.
The remaining [instruction helpers](prompts/README.md) do not install a model base.

There is one normal command: `codex`. Its verified personal-harness package uses
the fork's existing saved settings and launch behaviour. The implementation in
`distribution/bin/codex+1` is retained as an internal migration helper, not a
second package source. The recognised old command is retired only after the
unified package is verified and selected. Settings and active sessions survive.

On Linux the personal launcher marks the native process as the owner harness. Its
permission picker lists **EL2 Control** and any user-defined profiles returned by the server. EL2 Control applies Full Access with
`approval_policy = "never"` and `approvals_reviewer = "user"` before enabling
the additional kernel and CPU interfaces. The harness does not install the
local Guardian approval reviewer. Its MCP elicitation handler accepts empty
approval forms directly without reviewer inference, and it does not locally
lock the composer after a hosted precaution stop. Hosted-service decisions are
still reported. Conversation writer locks remain because they protect saved
history from concurrent writes; they are not permission or review controls.

The original macOS launcher recipe below remains available. Current Linux
behavior and recovery are documented in [the Linux notes](linux/README.md).

## User-defined permission profiles on Linux

Run `codex permissions add` in your shell. Choose a name, a base, network
access and any path rules. Check the preview before saving. Start a new
Codex session and open `/permissions` to see your level beside EL2 Control.
Use `/permissions docs` to select a level called `docs` for just this chat.

`codex permissions list` prints the active configuration path and default.
`codex permissions show docs` prints the saved rules. The profiles are
native Codex settings and survive package upgrades. To switch the default
for new chats, run `codex permissions default docs`. On a host already set up
for EL2, use `codex permissions default el2` to restore that selection. The
command respects the existing EL2 marker and does not activate the helper.

### Create levels with flags

```sh
codex permissions create inspect --description "Read files offline"
codex permissions create docs --base inspect --write "$PWD/docs"
codex permissions create dev --base workspace --deny "$HOME/.ssh"
```

The base defaults to read-only. The workspace base inherits Codex's workspace
and temporary-directory rules. Use `--read`, `--write` and `--deny` repeatedly
to add literal paths. The launcher resolves relative paths when creating the
level. Command network access defaults to off with `create` and `add`.
Use `--network on` to enable it. External tools have their own access.

### Install a set of rules

Save the following as `team.toml`. Both levels appear in the picker.
The second inherits the first level's network rule.

```toml
[permissions.audit]
extends = ":read-only"
description = "Review files offline"

[permissions.audit.network]
enabled = false

[permissions.edit]
extends = "audit"
description = "Edit workspace files offline"

[permissions.edit.filesystem]
":workspace_roots" = "write"
```

```sh
codex permissions install team.toml --check
codex permissions install team.toml
codex permissions export edit > shared.toml
```

A program can supply the same TOML through standard input with
`codex permissions install -`. This imports its output once. No executable
is registered or run by the picker. A file may contain only named permission
tables with an optional description, a base and filesystem or network rules.
Use absolute paths or native roots such as `:workspace_roots` for portable
rules. Inspect paths before sharing. Export includes the parent levels.

Installation checks the entire set before writing. Existing names require
`--replace`. Add `--default edit` to choose a default explicitly. With no
existing permission default, set one on the first install. Remove the example
levels with `codex permissions remove edit audit` after choosing another
default. The launcher leaves manually reformatted tables for you to edit in
the printed config file. EL2 remains a built-in host capability.

## Restore the launcher

This installation layout targets the existing Apple-silicon macOS/Homebrew CLI.
It does not upload or restore account credentials, personal instructions, chats,
databases, browser profiles, runtime manifests or generated binaries.

```sh
python3 local-customizations/install.py
```

The installer backs up replaced runtime files, retains unrelated configuration,
disables the retired lifecycle extension, and links `~/.local/bin/codex` to the
launcher. It leaves running sessions alone. Relaunch existing CLI sessions after
installing. The shared backend must also load the zero-delay setting; restart it
only when it has no active turns, goals or background terminals.

## Native footer build

The native footer changes are already applied to this fork's `codex-rs` tree.
The helpers require the matching official npm package and the isolated Rust
toolchain configured in `permission-colors/build.py`. The voice release identity
stays pinned to the matching upstream release rather than the fork commit.

```sh
python3 local-customizations/permission-colors/build.py
python3 local-customizations/permission-colors/stage.py
python3 local-customizations/install.py --with-staged-footer
```

The installer never substitutes an old native package for a newer upstream
version. Footer package selection remains guarded by the installed original
executable's fingerprint. The upstream executable is not overwritten.

## Checks

```sh
node --check local-customizations/security-setup-reminder/codex-launcher.cjs
python3 -m unittest discover -s local-customizations/visualize-cli -p 'test_*.py' -v
python3 -m unittest discover -s local-customizations/tests -p 'test_*.py' -v
```

Lifecycle checks were run offline with disposable homes against the stock
0.166.0 server. They exercise real `/exit` and `/quit`, immediate ownership
release, history preservation, and reopening from another server. Normal
resume bookkeeping may append a `thread_settings_applied` event; existing
conversation records must remain byte-for-byte intact.
