# StratoPass reference

[Agent setup](https://github.com/1337isnot1337/stratopass/blob/main/llms.txt) · [Benchmarks](https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/README.md)

## Install

Follow [agent setup](https://github.com/1337isnot1337/stratopass/blob/main/llms.txt) to install without cloning. From a checkout, run the installer for your platform. It verifies the selected archive against the release’s `SHA256SUMS` and checks the executable version. It leaves shell startup files and unrelated executables alone.

| Client | Command | Default executable |
| --- | --- | --- |
| Linux x64 and ARM64 (glibc) | `bash scripts/install.sh` | `$HOME/.local/bin/stratopass` |
| macOS Intel and Apple silicon | `bash scripts/install.sh` | `$HOME/.local/bin/stratopass` |
| Windows x64 and ARM64 | `pwsh -NoProfile -File scripts/install.ps1` | `$env:LOCALAPPDATA\StratoPass\bin\stratopass.exe` |

On Linux and macOS, rerunning the installer fetches a fresh `SHA256SUMS`. If your installation receipt matches the executable digest in the manifest, the installer verifies a private copy of the installed binary and skips the archive download. A changed copy fails verification. Older manifests without executable digests still require the archive.

To install offline, download the matching [archive](https://github.com/1337isnot1337/stratopass/releases) and `SHA256SUMS` to one directory. Pass `--from DIR` on Unix or `-From DIR` on Windows. To change the destination prefix use `--prefix DIR` or `-Prefix DIR`.

Linux releases are built on Ubuntu 22.04. They require the glibc loader and compatible `libc.so.6`, `libgcc_s.so.1`, `libstdc++.so.6`, `libz.so.1` and `libcrypto.so.3` (OpenSSL 3). The installer selects by kernel and CPU architecture. These binaries cannot run on musl alone. There is no static Linux archive.

On minimal Linux systems, provide Bash, coreutils, tar and gzip. Downloads use `curl`. Repeat installs use `cmp` from diffutils.

macOS binaries link OpenSSL statically. The Windows client uses native executables, including OpenSSH, and needs Windows 10 version 1903 or newer for UTF-8 command lines. Use WSL for the Gemini adapter. The client platform and the remote workspace are independent. Remote programs run in a Unix environment.

### Shell completion

Enable tab completion for the current session using your installed copy of StratoPass.

- In Bash 4 or later, run `source <(stratopass completion bash)`.
- In fish, run `stratopass completion fish | source`.

The command prints the matching script offline. It leaves shell startup files alone. The Linux and macOS archives also include both scripts under `share`.

### Build from source

Use a C++20 compiler and CMake 3.20 or later. On Debian or Ubuntu, install `cmake make g++ libssl-dev zlib1g-dev nlohmann-json3-dev python3 git openssh-client coreutils`. On macOS ensure Python 3 and Git are installed, then install `nlohmann-json openssl@3 coreutils` with Homebrew, set `OPENSSL_ROOT_DIR=$(brew --prefix openssl@3)` in the environment and put the coreutils `libexec/gnubin` directory on PATH for the SSH tests.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel 2
ctest --test-dir build --output-on-failure
cmake --install build --prefix "$HOME/.local"
```

On Windows use Visual Studio with C++ tools, CMake, Python 3 and vcpkg. Set `VCPKG_ROOT` to the vcpkg installation directory.

```powershell
& "$env:VCPKG_ROOT\vcpkg.exe" install nlohmann-json:x64-windows-static zlib:x64-windows-static
cmake -S . -B build -A x64 -DVCPKG_TARGET_TRIPLET=x64-windows-static "-DCMAKE_TOOLCHAIN_FILE=$env:VCPKG_ROOT/scripts/buildsystems/vcpkg.cmake"
cmake --build build --config Release --parallel 2
ctest --test-dir build -C Release --output-on-failure
cmake --install build --config Release --prefix "$env:LOCALAPPDATA\StratoPass"
```

The tests use local fixtures for provider CLIs. Run `stratopass doctor` to see which tools you need. For example, if you have the Claude CLI but lack Git, the Claude row lists `git`. In `doctor --json`, `missing` lists the required executables absent from PATH. A provider with `supported: false` cannot run on this platform. Only a real job verifies authorization and connectivity.

## First command

In a Codex cloud task with SSH enabled, select **Set up SSH** in the desktop app. Choose a profile name, create the profile, and verify the connection and host key with the command the app provides. Use the profile name as the workspace. See [OpenAI’s setup instructions](https://learn.chatgpt.com/docs/environments/cloud-environments#preview-an-app-or-connect-over-ssh).

The `sh` examples use a POSIX shell. In PowerShell 7, use `$LASTEXITCODE` to read the program's exit code.

```sh
stratopass run -w my-codex -- pwd
stratopass run -w my-codex -- /bin/sh -c 'printf "hello\n"; exit 7'
echo "$?"
```

The second program prints `hello` and exits with status 7. StratoPass passes each argument literally. Use a shell explicitly for pipelines and redirects.

For `run` and `submit`, put `--dry-run` and `--json` before the program separator (`--`). After the separator they pass through as program arguments. For batches, put these switches after the manifest filename. Use `./--dry-run` for a file or directory named `--dry-run` so the CLI can distinguish the path from a preview request.

## Choose where a program runs

| Provider | Workspace passed with `-w` | How results arrive |
| --- | --- | --- |
| `codex` (default) | Codex SSH profile | Direct SSH. Separate stdout and stderr |
| `ssh` | Existing SSH alias | Same transport for another authorized host |
| `gemini` | Full UUID of an initialized Antigravity remote session or experimental `new` | Experimental remote Bash mode. Checks session and paste before pressing Enter |
| `colab-ssh` | Existing Colab session name | Direct `colab ssh`. Leaves the session running |
| `colab` | Omit | Direct `colab run`. Requests a temporary CPU runtime |
| `dock` | Existing Codex portal | Detached [Dock](https://github.com/ekisu/dock) job. A receipt separates the two streams in the combined log |
| `raft` | Existing `location:box-id` | Direct [CloudSSH](https://github.com/Microck/cloudssh) execution |
| `codex-agent` | Omit | One Codex Cloud request per job, with automatic receipt capture |
| `claude` | Omit | One [Claude Code cloud](https://code.claude.com/docs/en/claude-code-on-the-web) request. Experimental automatic capture on Linux and macOS, with manual recovery |
| `grok` | Omit | One [Grok Build cloud agent](https://docs.grok.com/build/agents-window/cloud-agent/api/endpoints) per job. Experimental automatic receipt capture |
| `local` | Omit | Explicit local test run |

Install and sign into the CLI for each provider you use. Grok uses curl and an API key, as described under [Grok results](#grok-results). SSH needs a verified host key, a noninteractive login, `/bin/sh` and GNU `timeout` on the target. Use `--cwd` to select a checkout. StratoPass suppresses an SSH profile's interactive startup command.

For [Antigravity](https://antigravity.google/docs/remote-agents/?tab=cli), install agy 1.6.4 or later and tmux on your laptop. The remote VM needs Python 3. Pass the full UUID of an initialized remote session with `-w`. StratoPass resumes it without sending another message. The experimental `-w new` requests a fresh remote Bash workspace. It stops before dispatch if the provider requires a first message or trust confirmation. Verify the workspace yourself if agy requests trust. `STRATO_GEMINI_DIR` can point to an existing empty, owner-only directory. The adapter reads the terminal, so UI changes can block it.

Raft jobs default to a 540-second timeout because CloudSSH stops each `raft exec` after 600 seconds. For a longer `--timeout`, raise `operationTimeoutMs` in the Raft location options first.

[Colab](https://github.com/googlecolab/google-colab-cli) uses compute units. StratoPass tries to stop the session when a job is cancelled or interrupted. Check `colab usage` and `colab sessions` before allocation and after interruption. A direct job can still consume plan capacity. StratoPass does not determine entitlements, provision Codex workspaces, pool accounts or switch providers automatically.

## Accounts

An account names a provider, an optional executable and its target. Register only workspaces you are authorized to use. Each provider CLI keeps its own login. StratoPass never signs in, switches to another alias on failure or assumes a subscription is free of usage limits.

```sh
stratopass accounts add build --provider ssh -w my-host
stratopass accounts --brief
stratopass run --account build --dry-run --json -- make test
stratopass run --account build --capture 1024 -- make test
stratopass accounts disable build
stratopass accounts enable build
stratopass accounts remove build
```

Repeating `accounts add` with the same name and settings succeeds without rewriting the registry. You can reorder options or use `--workspace` in place of `-w`. Changing or omitting a saved setting fails. The alias keeps its enabled or disabled state and any identity pin.

When `stratopass accounts --brief` shows `waiting=2`, two jobs are waiting for that alias’s local slot. The count excludes the job holding it. `accounts --json` calls this field `slot_waiters`. Both commands omit the count when they see no waiters. A busy account can still have no queue.

If other agents share an account, add `--wait-slot 30` to `run`, `submit` or a batch row. The job waits up to 30 seconds for that account’s local lock. The default is zero. A busy slot at expiry returns `blocked` and exit 125. The program’s `--timeout` is separate.

Starting with v0.3.14, workers using the same local account registry and alias get the slot in the order they join the queue. A new command with no wait budget returns `blocked` if someone is already waiting. Older clients and other aliases don’t participate in that order. A cancelled, expired or crashed worker loses its place.

On Linux, the first job in line can recheck the lock as soon as the holder closes it. Jobs farther back can also wake when an earlier job leaves the queue. Each job checks its place again before it can run. A timer covers missed notifications. StratoPass checks quota once it holds the lock. It never switches accounts or retries a dispatch.

You can cancel a queued job by ID. Each job waiting on an account lock occupies one batch worker. Use `stratopass batch FILE --one-per-account` to keep rows in the same batch from competing for that lock.

Use `--bin` with an absolute path to select a trusted provider executable. Native Windows requires an .exe or .com file. A Codex agent or Grok account can save `--env ID`. A Gemini account can save `--launcher-dir DIR` for an existing, trusted, private empty directory. Keep aliases short and non-sensitive. Job history records them. Do not put credentials in the registry.

If an account is unavailable, check `stratopass accounts --json`. A `missing` list names tools the account needs. If you see `--bin`, check the configured program’s path and execute permissions. The report omits the path.

For `run`, `submit` and each batch row, `--account NAME` selects the provider and workspace. The two other ways to select a target are `--profile NAME` and `--provider NAME`. Each account has one dispatch slot. Use `batch --jobs 1` for sequential work on one alias. Disabling or removing a name affects future dispatches. It does not cancel work already running.

The registry defaults to `accounts.json` beside the profile configuration. Set `STRATO_ACCOUNTS` to a separate absolute file to override it. Keep it in a private directory. The CLI rejects invalid entries, duplicate keys and symlinked registry files. On Unix the file must be owned by you and writable only by you.

### Optional quota checks

Use `stratopass accounts --ready` to print just the ready rows of `accounts --brief`. No rows means no account is ready. The command keeps quota warnings and never reserves a slot. Dispatch checks the selected account again.

Without an adapter, `accounts --brief` reports local availability and labels quota unchecked. Verify capacity and access separately. A dry run checks configuration offline. A `planned` job skips the quota adapter and reserves no slot. Check `stratopass accounts --brief` before dispatch.

`stratopass accounts quota /absolute/path/to/adapter` enables a trusted executable for the entire registry. Listing accounts and dispatching real jobs run it with the single argument `accounts`. It has five seconds to return a JSON object on stdout. Limit output to 1 MiB. Example response for one alias

```json
{"build":{"state":"ready","age_s":17,"busy":false,"remaining_pct":{"weekly":62,"five_hour":40}}}
```

Only fresh, ready entries with positive capacity can run. At least one recognized percentage must be present. An age over 900 seconds, a missing alias, a busy or reserved account, malformed output or a failed adapter blocks dispatch. Other states are `stale`, `unavailable`, `busy`, `depleted/reserved` and `disabled`.

Add `--pin` to bind each currently registered alias to its adapter-supplied `identity` (64 hexadecimal characters). Use an opaque, stable identifier. Aliases pinned to the same identity share one dispatch slot. This also works across StratoPass registries that share a lock directory. Pinning requires a snapshot age of 0 to 900 seconds even for disabled or busy accounts. It refuses stale entries and changes to existing identities. To replace a pin, verify the new identity before removing and re-adding that alias and pinning again. Add `--lock-dir DIR` to coordinate with another dispatcher using the same private directory and `NAME.lock` files. The adapter runs inside the dispatch lock, so it must not count that lock as another user's activity. Use `accounts quota off` to explicitly remove the adapter, pins and shared lock directory.

## Run and collect

```sh
stratopass run -w my-codex --dry-run --json -- make test
stratopass run --provider colab-ssh -w analysis --script checks.sh -- quick
job=$(stratopass submit -w my-codex --timeout 600 -- make test)
stratopass status "$job" --json
stratopass wait "$job"
stratopass stats --json
stratopass stats --by-account --since 3600 --json
```

To keep build logs out of your agent’s context, use `stratopass run --account build --brief -- make test`. It waits for the job and prints the job ID, state and exit code on one line. The exit code and log capture work as usual. To inspect a failure, use `stratopass result JOB_ID --tail 4096`.

`submit` leaves a local worker running. Keep the machine online. `wait` replays output after the worker finishes. `logs` prints the output saved so far. `result` replays it with the program exit code. Use `cancel` to request cancellation. A provider may keep working after local cancellation.

If the CLI cannot write a job ID or result to stdout after starting `submit` or `run`, check stderr for `stratopass status JOB_ID --json`. If you lost both streams, use `stratopass list --limit 10 --json` to identify the original job. Confirm its identity before using `wait` or `result`. Do not resubmit because output was lost.

Use `status JOB_ID --brief`, `wait JOB_ID --brief` or `result JOB_ID --brief` to skip log replay. Each prints a tab-separated line with the state and exit code (`-` if unavailable). `run --brief` adds the job ID at the start. If capture dropped bytes, all four commands append the omitted byte counts for stdout and stderr. A valid status query returns 0. Wait and result return the program exit, 130 for cancellation or 125 if unconfirmed. For status and replay commands, use `--json`, `--tail` and `--require-complete` separately from `--brief`.

Use `status ID ... --brief` or `wait ID ... --brief` to query 1 to 256 distinct jobs in one invocation. Each job produces the same line as a single lookup, in argument order. `status` returns 0 for a valid query. `wait` waits for all workers and returns the first nonzero job status in argument order, or 0 if all succeeded. An invalid ID, duplicate ID or unreadable record fails the query with exit 125 and no rows.

These queries use the same local recovery as a single-job lookup. A stopped worker with no confirmed result becomes `unknown`. Neither query reruns a job or reads its output logs.

For long builds, `stratopass wait JOB_ID --tail 512` waits for completion, prints the last 512 bytes of each saved stream and returns the program exit code. Use `result JOB_ID --tail 512` to replay a finished job or `logs JOB_ID --tail 512` for a snapshot without waiting. This leaves the files intact. Choose 0 to 1,048,576 bytes. A cut can split a UTF-8 character. Use `--json` separately for metadata. To reduce network traffic, choose `--capture` when starting an SSH job.

To save binary output, choose a new filename in an existing directory. For example, archive the committed source in your Codex SSH workspace. Replace `chatgpt` with your account and `JOB_ID` with the first field from `run --brief`.

```sh
stratopass run --account chatgpt --brief -- git archive --format=zip HEAD src include
stratopass result JOB_ID --save-stdout source.zip
```

The job must have succeeded with no recorded drops from either stream. StratoPass applies the same checks as `--require-complete` and writes only stdout. It creates the destination after the checks pass and never replaces a file or symlink. Use `logs JOB_ID` to inspect diagnostics separately. A failed job, incomplete output or an occupied destination returns 125. Use `--save-stdout` on its own.

Redirect replay to a separate file. If stdout or stderr points to either saved log, even through a hard link, StratoPass refuses replay with status 125. The shell can truncate a log with `>` before StratoPass starts.

If your agent parses a report, use `--require-complete` to keep a partial result out of the parser. For example, to capture up to 64 KiB per stream on an SSH workspace, run

```sh
stratopass run --account chatgpt --capture 65536 --require-complete -- python3 report.py
```

For a submitted job, use `stratopass wait JOB_ID --require-complete`. For a saved job, use `stratopass result JOB_ID --require-complete`. Each checks that the job finished in `done` or `failed`, both logs exist and neither stream lost bytes during capture. If a check fails, the CLI returns 125 without printing either program stream. A drop in stderr also blocks stdout. Check the job ID in the error from `run` with `stratopass status JOB_ID --json`. The recorded exit code stays intact.

With `run`, you can still choose a capture limit with `--capture` on SSH or `--tail` on receipt providers. With `wait` and `result`, `--tail` clips the replay and cannot be combined with `--require-complete`. Use strict output on a single job without `--brief`, `--json` or `--dry-run`.

When the check passes, the CLI returns the program’s exit code. A timeout can still return 124 with all the output captured before the deadline. A program can also return 124 itself.

Starting with v0.3.32, StratoPass saves a SHA-256 checksum when a receipt reports no dropped bytes. `--require-complete` checks both streams before printing either one and returns 125 if the bytes changed. It buffers up to 1 MiB per stream for this check. Older jobs and direct streams without receipts keep the checks above. Anyone who can edit both logs and metadata can replace the checksum.

`run --json` prints metadata and still returns the program status. A nonzero program exit is `failed`. A deadline normally returns 124. The Codex agent adapter allows up to 120 extra seconds for VM startup and receipt delivery, and the Grok adapter allows 180. Status 125 can also indicate a CLI problem. Check the JSON state to distinguish a program that exited 125 from an unconfirmed run. A `blocked` run stopped before dispatch. An `unknown` run may have executed. Check the original workspace before retrying. When Codex explicitly reports a decline, health shows `reason=provider_declined`. The `health --json` field `reason_counts.provider_declined` includes all such jobs in the reporting window, even those outside the ten most recent failures. The job stays `unknown` without a verified result. Honor refusals and do not retry automatically. For Gemini, `reason_counts.remote_precondition_failed` counts remote terminal precondition failures. These jobs also stay `unknown`. Check the original session before deciding what to do next.

### Claude results

Install Git and the Claude CLI. Sign in with a Claude account and enable cloud repository uploads. An API key alone is insufficient. StratoPass submits a temporary Git repository containing only the generated Python runner and its inputs. Claude’s submission reply can identify the session. The program’s output comes from the session receipt.

On Linux and macOS, StratoPass starts `claude --cloud` in a private pseudo-terminal, because the CLI creates sessions only from a terminal. Each job rebuilds its repository in `claude-workspace` inside the state directory (default `~/.local/state/stratopass/claude-workspace`) and empties that directory after submission. Claude asks once whether you trust this directory. Until you answer, jobs are `blocked` and show the command to run. Open Claude there yourself, accept the prompt and exit. StratoPass never answers Claude’s prompts. Because the repository holds only the generated job, StratoPass sets `CLAUDE_CODE_ASK_BEFORE_CLOUD_UPLOAD=0` for the launch unless you set that variable yourself. Submissions from concurrent jobs take turns.

On Linux and macOS, install tmux to enable automatic capture. When the Claude CLI advertises session attachment, StratoPass opens the existing session in a private terminal and reads its output. It sends no keystrokes or follow-up prompt. It checks the job ID, exit status, retained byte limits and digests before accepting a receipt. Account restrictions can still prevent attachment.

On native Windows, StratoPass submits without a terminal, which current versions of the Claude CLI refuse. It checks the CLI’s advertised options and tries one attachment to the confirmed session with standard input closed. It waits up to ten seconds for a clean exit and a single verified JSON receipt on standard output. A CLI that requires an interactive terminal still needs manual collection.

If attachment is disabled, the CLI needs interaction, or a verified receipt is unavailable, the job can return `awaiting_receipt` with status 125.

For `awaiting_receipt` or `unknown`, check `stratopass status JOB_ID` for the session link. If the Claude CLI reports one unambiguous session ID and exits nonzero, StratoPass can save the link while keeping the job `unknown`. Open that session or search existing sessions for the matching job ID if no link appears. Save only the final JSON object, without terminal formatting or surrounding prose, and collect it using the **local** job ID. Do not resubmit the command.

```sh
stratopass run --provider claude --tail 128 -- python3 -c 'print(6*7)'
stratopass list
stratopass collect JOB_ID receipt.json
```

### Grok results

Starting with v0.3.38, `--provider grok` runs jobs on Grok Build cloud VMs. Install curl and create an API key that can run agents at [Grok Dashboard → API Keys](https://grok.com/dashboard/api-keys). Your plan must include Cloud Agents. Set `CURSOR_API_KEY`, or save only the key in `grok-api-key` beside the profile configuration (default `~/.config/stratopass/grok-api-key`). On Unix the file must be owned by you with mode 600. `CURSOR_API_KEY` takes precedence. Every Grok account alias uses the same key. StratoPass sends it only to `api.cursor.com` and keeps it out of process arguments and job records.

Each job starts one cloud agent and asks it to run the generated Python wrapper. The command, script and input travel in the prompt. The VM needs Python 3. Jobs use `composer-2.5` with Fast mode off. Set `STRATO_GROK_MODEL` to another model ID from `GET /v1/models` to change it. StratoPass then uses that model’s default variant with Fast mode off, when one exists. To choose parameters yourself, append them, as in `STRATO_GROK_MODEL=composer-2.5,fast=true`. A third-party model can bill prepaid credit.

Without `--env`, Grok starts an agent with no repository, which must be enabled for your account. Pass `--env https://github.com/OWNER/REPO` to run in a connected repository, or `--env NAME` to use a saved cloud environment. StratoPass tells the agent not to edit, commit or push files and turns off automatic pull requests. The agent still has its usual access to that repository.

```sh
stratopass run --provider grok -- python3 -c 'print(6*7)'
stratopass accounts add grok --provider grok --env https://github.com/OWNER/REPO
```

StratoPass reads the receipt from the agent’s final reply. If that reply has no valid receipt or the run ends in an error, it looks for one in the output of the run’s completed tool calls. When Grok reports token usage, `status JOB_ID --json` shows it under `usage`. `input_tokens` includes cached tokens. `stratopass stats` includes these counts. After the run ends, StratoPass archives the agent to free its concurrency slot. Archived agents stay readable.

StratoPass allows 180 seconds beyond `--timeout` for VM startup and delivery, then cancels the run. `stratopass cancel JOB_ID` also cancels it, and so does Ctrl-C during a foreground `run` on Linux and macOS. StratoPass retries failed status checks until that deadline. If the agent repeats the command, the wrapper returns the first receipt without running the program again. A rejected request, such as a bad key or a full concurrency limit, is `blocked`. If a finished run has no valid receipt, health counts it as `receipt_unconfirmed`. For an `unknown` job, open the link from `stratopass status JOB_ID` and import the receipt with `stratopass collect JOB_ID receipt.json`.

### Gemini session setup

If you already have an authorized, initialized Antigravity session, use the full UUID of the **reopened** conversation as `REMOTE_UUID` below. Do not send another initialization message.

For a new dedicated session, start `agy --remote-agent` in a private, trusted, empty launcher directory. Send one short message to start the sandbox and wait for the reply. This uses one model turn. Give the conversation a unique name with `/rename`, then reopen it with `/resume` in a new remote client. Verify the original message and copy the full UUID shown after reopening. Some agy versions show a different ID at creation.

```sh
stratopass accounts add build-vm --provider gemini -w REMOTE_UUID --launcher-dir /absolute/path/to/empty-directory
stratopass run --account build-vm --tail 64 -- printf stratopass-ok
```

The experimental `-w new` option requires a client that supplies a remote UUID before the first message. If it cannot, StratoPass stops before sending a command. It never approves trust prompts or sends an initialization message automatically.

When agy reports an idle session, its title command sends a single byte to StratoPass through a private local socket. This prompts an earlier check of the terminal. StratoPass still polls for missed updates and verifies the job ID, output and exit code before reporting a result.

## Job health and retention

Use `stratopass health --account build --since 3600 --brief` for one alias’s totals. Omit `--brief` for its recent failures and hints. The filter matches the exact recorded alias, even after removal or reuse. No matches yield zero jobs. The scan reads local metadata without consulting the registry or running quota checks. It only recovers abandoned jobs and cleans up staged inputs within the selected account and time window.

Use `--provider` with `health`, `stats` or `list` to check one provider across accounts. For Codex Cloud, `codex-agent` selects agent jobs and `codex` selects direct SSH jobs. Combine `--provider` and `--account` to match both names as recorded when each job ran.

To compare accounts in one pass, use `stratopass stats --by-account --since 3600 --json`. Add `--provider codex-agent` for Codex agent jobs. The report groups jobs by the account name saved at submission. `accounts` replaces `providers`. Jobs without a valid account name appear under `unassigned`. The `overall` totals include both groups.

To see how long jobs on one account took over the past hour, run `stratopass stats --account build --since 3600 --json`. Compare `start_delay_ms` (from job creation to the start of the provider call) with `wall_ms` (from that point to completion). The first includes queue time and the second includes provider startup. Without `--since`, `stats` covers all saved jobs. Both reports select jobs by creation time.

Use `stratopass stats --timings --by-account --since 3600` to compare typical and long waits. Each row gives the sample count, p50 and p95 in milliseconds for the start delay, runtime and recorded account slot wait. Add `--json` for `start_delay_ms`, `wall_ms` and `slot_wait_ms`. Omit `--by-account` to group by provider.

Percentiles use the nearest rank. For 20 samples, p50 is the tenth shortest and p95 is the nineteenth. StratoPass skips missing or reversed timestamps for each measurement separately, and the runtime of jobs finished with `collect`. A dash (`null` in JSON) means no samples. Slot waits can overlap the start delay. Neither measures CPU load on the VM.

For jobs with a positive `--wait-slot`, `status ID --json` reports `slot_wait_ms` once the wait ends. Zero means the job didn’t have to wait. The timer excludes quota checks, provider startup and program execution. A busy account slot alone tells you nothing about CPU load on the VM.

```sh
stratopass health --brief
stratopass health --provider codex-agent --since 86400 --json
stratopass list --provider codex-agent --state unknown --limit 10 --brief
stratopass list --limit 10 --json
stratopass list --account build --state unknown --limit 10 --brief
stratopass list --state done --truncated --brief
stratopass prune --older-than 604800
```

Health reads local job metadata for the last day by default. Use `--brief` for a single line of totals. The full report groups outcomes by provider and alias and lists up to ten recent problems. Exit 124 is a possible timeout. A program can also return that code itself. Inspect `status ID --json` before taking action on an unverified result. Health sends no telemetry and starts no jobs.

When an account lock prevents dispatch, the job counts as `blocked`. For these jobs, `health --json` includes the total in `reason_counts.account_slot_busy` and counts by alias in `account_slot_busy_counts`. Both fields are omitted when there are no matches. The full text report shows `slot_busy` on affected account lines. Counts cover the entire reporting window and exclude older diagnostics that also indicated quota or configuration problems.

Run `stratopass health --account NAME` to see what’s running and what’s waiting. `in_flight` counts jobs in `submitting` or `running`. `oldest_in_flight_ms` measures elapsed time since the first of those jobs started, including provider setup. `queued` and `oldest_queued_ms` cover preflight checks and time waiting for the account.

In JSON, `account_in_flight` and `account_queue` list `jobs` and `oldest_ms` for each affected account in the selected window. Both groups count toward `active`. StratoPass omits the elapsed time if it can’t verify every start time. Check VM load separately.

`health --json` groups completed waits by account in `account_slot_wait_ms`. Each entry gives the total and mean in milliseconds, including zero waits, cancellations and expired waits. `known` counts the measurements. Jobs with a wait budget but no usable measurement count as `unknown` and don’t affect the mean. The text report shows the total with `+?` if any measurements are missing.

Health reports inconsistent states and exits as `unknown` with `reason=invalid_metadata`. The optional `reason_counts.invalid_metadata` total covers the whole window. These records cannot trigger provider diagnostics or collection advice. Health accepts older records that omit a null exit. Program exits range from 0 to 255, except for local Windows jobs, which retain the signed process status.

StratoPass saves the first verified Codex thread ID while the CLI is running. If collection stops, use `stratopass status ID --json` to find it. The reader validates each JSON line as it arrives. Only the final answer can supply the result. A later error, duplicate field or second answer leaves the result unconfirmed.

Codex event limits are 32 MiB per stream, 16 MiB per line and 8 MiB for the events after subtracting decoded command output. Only output from a completed command in an active turn before the answer qualifies. The receipt itself is limited to 4 MiB.

For Codex agent jobs, `cli_launch_failed` means the local client could not start and the job was `blocked`. Other CLI diagnostics leave the job `unknown`. Check the original session before retrying. `health --json` counts empty, malformed, incomplete and truncated event streams under `cli_no_events`, `cli_invalid_event`, `cli_incomplete_turn` and `cli_output_truncated`. A cancelled or timed-out wait is `cli_interrupted`. Any other nonzero client exit is `cli_exit_error`. A completed turn with no final answer counts as `receipt_unconfirmed`. For Gemini, `terminal_input_unconfirmed` means the local terminal did not confirm sending Enter. The remote command may have run.

StratoPass retains the last screen in its private tmux session for up to 30 seconds after the Gemini client exits. If the reply starts above the visible screen, StratoPass checks the original pane and its scrollback together. It accepts only a complete reply that extends into the visible screen and passes both output checks. If a read fails without returning any bytes, StratoPass can repeat it once. The pane, its history and the session title share that single retry. If the terminal has closed and no part of the result appeared, StratoPass can reopen the original conversation once by its full UUID and wait up to 30 seconds for it to load. It verifies the job ID, exit code and both streams, and never runs the command again.

agy 1.6.7 does not restore direct Bash output after the client exits, although the remote program can keep running. Each Gemini job therefore saves its receipt, including retained output, on the VM in `/tmp/stratopass-UID`. Only the VM user can read that directory, and later jobs prune it to the 32 newest entries. With agy 1.6.7 or later, the reopened terminal sends one fixed command in the same conversation. That command waits for the original program until the job’s deadline, prints the saved receipt and deletes it. If the program never started or ended without a receipt, the job stays `unknown`. If `/tmp` is not writable, the job still runs without this recovery.

With earlier clients, recovery sends no input. It checks the idle conversation ID before and after reading the visible reply. If the idle prompt appears before the reply, StratoPass allows up to two seconds for the conversation to redraw within the same 30-second limit. It stops if the session changes or shows a partial result.

With agy 1.6.7 or later, StratoPass starts with a smaller terminal for typical commands. For large pastes, it checks the character count shown by the client. If the command scrolls out of view before that check, StratoPass widens the same terminal and checks again without pasting twice. The initial size does not change your `--tail` limit. If only the end of the reply fits and there is no scrollback, it widens the same terminal once, and adds rows when the reply is too large for the widest terminal. If all of stderr is visible, StratoPass can reserve less space for that stream. `terminal_resized: true` records the attempt. The complete reply must match the visible bytes, the original session and job IDs, and both output digests. StratoPass never joins fragments from different screens.

`stratopass status JOB_ID --json` includes `terminal_frame_recovered: true` for a result verified from the retained terminal, or `terminal_reopened: true` when the recovery terminal started. Before trying to reconnect, StratoPass records whether the local client exited (`terminal_loss: client_exit`) or the tmux server disappeared (`terminal_loss: server_missing`). If tmux reports a signal, `terminal_signal` records its number even when the recovery terminal fails to start.

If the launcher has a finite CPU time limit, `status JOB_ID --json` records its soft limit in seconds as `terminal_cpu_limit_s` at submission. A signal alone cannot tell you whether the client reached that limit. With Antigravity CLI 1.6.7 or later, StratoPass starts eligible large jobs in a smaller terminal and widens it if needed to read the reply. This leaves `--tail` and the VM timeout unchanged.

If the job stays `unknown`, `run`, `status`, `wait` and `result` show the local signal when available. `health` prints `local_client_signal` on the affected row, and `health --json` includes `terminal_signal` in that entry in `recent_failures`. The remote program may still have finished. Check the original session before retrying.

Cancelling a Gemini job before submission returns `cancelled` with exit 130. Once StratoPass tries to send the command, `cancel` stops the local wait. The remote command may still be running. Without a verified receipt, the state stays `unknown` and `health --json` reports `wait_cancelled`. Check the original session before retrying. You can still import a matching receipt with `stratopass collect JOB_ID FILE`.

In `health --json`, `terminal_capture_failed` identifies a lost terminal read, `session_unverified` means the original idle session could not be verified, and `receipt_conflict` means the terminal showed ambiguous results. These jobs remain `unknown`.

When recovery occurs, `health --json` includes `gemini_recovery`. It counts results verified from the last screen and reports how often reopening or widening the terminal recovered a verified result. A nonzero program exit still counts as a verified result. Manual collection never counts as automatic recovery. `client_signals` counts local client exits by signal number, including those followed by successful recovery.

When a saved message gives no more detail, health uses `submission_unconfirmed` for Gemini and `completion_unconfirmed` for Codex. Both jobs stay `unknown`. Check the original session before retrying.

For Codex agent jobs, `health --json` groups reported token counts by alias under `account_codex_usage`. Each field shows the total and mean across measured jobs, plus counts of jobs with a reading (`known`) and without one (`unknown`). This includes program failures and unconfirmed executions. Missing, all-zero or inconsistent readings count as unknown. Fields without any measurements are omitted. Overflow sets both values to null and adds `overflow`. These are recorded turns only. Billing may include other activity.

`list` shows the newest jobs first. Filter by the exact recorded account name with `--account NAME`, even if you’ve removed the alias. Use `--state` to select one of `queued`, `submitting`, `running`, `awaiting_receipt`, `done`, `failed`, `blocked`, `cancelled` or `unknown`. StratoPass checks for abandoned workers on matching accounts before it filters by state.

Use `list --truncated` to find jobs that dropped stdout or stderr bytes during capture. Add `--state done` to find successful commands with incomplete output. The filter uses the same counts as `health`. Pruning logs or replaying a shorter tail does not count as truncation.

`--limit N` keeps the newest N matches in memory. Ties go to the higher job ID. The CLI still reads local metadata to find the matches. `--brief` prints the local job ID, state and exit code (`-` if unconfirmed). If output was truncated, the last two columns show bytes dropped from stdout and stderr. Use `--json` for complete records.

Pruning previews how many bytes old successful logs occupy. Add `--apply` to remove those output files. Metadata, failures and unconfirmed jobs remain. A pruned job keeps its original exit in JSON and reports unavailable output on text replay.

## Output, files and privacy

SSH and local jobs spool full output by default, even when `run` or `submit` includes `--tail`. With SSH or Codex SSH, add `--capture N` to retain the last 0 to 1,048,576 bytes of each stream on the VM before transfer. Earlier bytes are discarded. This option uses Python 3 on the VM and cannot be combined with `--tail`. Other remote adapters already use a Python 3 wrapper. Codex agent and Grok requests require UTF-8 arguments and scripts and show them as quoted text for inspection. Repetitive inputs may cost more tokens. Other Python adapters use zlib for long arguments and scripts when it saves space. Use `status JOB_ID --json` to check `stdout_dropped` and `stderr_dropped` before relying on complete logs. The default per-stream tail is 512 bytes for agent requests and 4,096 for other receipts. `--tail 0` keeps the status and byte counts.

StratoPass stores the dropped-byte counts with the exit code in the job record. If you read the old `receipt.json` file in a job directory, switch to `stratopass status JOB_ID --json`. Existing jobs stay intact. You can still pass a saved reply to `stratopass collect`.

With `--capture`, SSH sends scripts, stdin and `--file` data as binary streams. StratoPass compresses each input when that saves space. The VM checks the lengths and rejects extra bytes before starting your program. If the upload breaks, StratoPass reports `unknown` and leaves the exit code empty.

Receipts carry the job ID, exit status, Base64 output and dropped-byte counts. Codex agent, Claude and Grok jobs use one SHA-256 digest for all six values, including the exit status and counts. The fields `job`, `exit`, `o`, `od`, `e` and `ed` represent the ID, exit, stdout, bytes dropped from stdout, stderr and bytes dropped from stderr. The digest in `h` is standard padded Base64 of SHA-256 over those ASCII values in that order, separated by LF with no final separator. Numbers use decimal notation. Older receipts with a separate SHA-256 for each retained stream remain valid. Other providers use that original format.

For Codex Cloud and other SSH hosts with `--capture 8192` or more, and Gemini with `--tail 8192` or more, the VM can compress stdout and stderr separately before Base64 encoding. It skips compression if Python lacks zlib or the compressed stream would save 128 bytes or less. A compressed stream uses `stdout_zlib` or `stderr_zlib` in place of its usual field. StratoPass limits decompression to the requested number of bytes, then checks the digest of the original bytes. The terminal output, saved logs and dropped-byte counts stay the same.

Checksums detect transcription errors. A remote endpoint or agent can fabricate a receipt, so independently verify consequential results.

### Shell and Python scripts

Choose `--script FILE` for a shell script or `--python FILE` for Python 3. StratoPass reads the file on the client. Put script arguments after `--`. With `run` or `submit`, use `--script -` or `--python -` to read the source from stdin. Batch rows require a file. Use `./-` for a file named `-`.

```sh
stratopass run -w my-codex --python - -- "two words" <<'PY'
import sys
print(sys.argv[1])
PY

stratopass run -w my-codex --script - -- build <<'SH'
set -eu
cmake -S . -B "$1"
cmake --build "$1"
ctest --test-dir "$1" --output-on-failure
SH
```

The target needs the selected interpreter. Unix jobs use `/bin/sh` or `python3`, including SSH jobs launched from Windows. Local Windows jobs use `sh.exe` or `python.exe`.

Python receives your arguments in `sys.argv[1:]`. The script name in `sys.argv[0]` is synthetic, and `__file__` may be missing or temporary. Pass paths to files already on the target as arguments. If a script reads files relative to `__file__`, send the script and its inputs together with `--file report.py --file data.csv -- python3 report.py`.

StratoPass reads the source even on dry runs. Scripts cannot contain NUL bytes. With `-`, stdin must contain a nonempty script. Programs receive EOF by default. For Unix shell scripts saved on Windows, use UTF-8 without a BOM and LF line endings.

Use `--stdin FILE` to send binary data separately from the command or script. Use `--stdin -` for a pipe. Only one option can read from the pipe. StratoPass snapshots up to 1 MiB of input before dispatch. Batch rows require files and share up to 4 MiB across distinct input paths. A dry run reads the files without sending them.

```sh
stratopass run -w my-codex --stdin sample.bin -- sha256sum
stratopass run --account build --python analyze.py --stdin records.csv
```

In PowerShell 7, pass the file path directly. Piping `Get-Content` to `--stdin -` can change binary data because it reads text by default. This example checks the bytes received by Python 3 on your Codex SSH workspace against the local file.

```powershell
$exe = "$env:LOCALAPPDATA\StratoPass\bin\stratopass.exe"
$file = '.\sample data.bin'
$expected = (Get-FileHash -LiteralPath $file -Algorithm SHA256 -ErrorAction Stop).Hash
$digestCode = 'import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())'
$actual = & $exe run -w my-codex --stdin $file -- python3 -I -c $digestCode
if ($LASTEXITCODE -ne 0 -or $actual -ne $expected) { throw 'Binary input check failed' }
$actual
```

The selected provider receives the input. On `codex-agent` and `grok` it becomes part of the prompt and counts toward the context limit. Prefer direct SSH for large inputs. Direct SSH with `--stdin` needs Python 3 on the host.

Direct SSH scripts also need `/bin/sh` and `/bin/cat` on the host. An incomplete transfer reports `unknown` with no exit code. A verified script that returns 125 reports `failed` with exit 125.

Both script options accept up to 1 MiB before transport-specific limits. Dock accepts scripts up to 96 KiB.

The encoded command, including any input files, must be under 112 KiB for Dock, under 120 KiB for Raft and under 128 KiB for Gemini. On Windows clients the limit for Dock and Raft is 28 KiB. If the command is too large, StratoPass tries stronger compression locally on the same input. If it still won’t fit, the job is `blocked` without sending the command. Check `command_bytes` in `stratopass status ID --json` for the final size and `reason_counts.command_too_large` in `stratopass health --json` for the count. Split the input or use an SSH workspace.

For all three providers, `--dry-run --json` reports the encoded size in `command_bytes` when the command fits. Oversized commands fail before the account wait begins. In a batch, StratoPass reports the first oversized row before starting any jobs. You can check the same limit offline with `batch FILE --check`.

### Pass environment variables

A new VM starts without your local environment variables. Use `--pass-env NAME` to copy one variable from your shell, or `--pass-env NAME=VALUE` to set a value for this job. Repeat the option for each variable. StratoPass copies only the variables you name and fails before dispatch if `NAME` is unset.

```sh
stratopass run --account NAME --pass-env RUST_LOG --pass-env APP_MODE=test -- cargo test
```

The option works with commands, scripts, `--file` inputs and batch rows. Start each name with an ASCII letter or underscore. Later characters can also be digits. Values must be valid UTF-8. Names and values together can use up to 16 KiB per job. Job metadata records only the count in `env_vars`.

Values travel with the command. They can appear in process listings, provider history and, on `codex-agent` and `grok`, the model prompt. Keep secrets in the provider’s own secret settings.

### Check for local edits the VM doesn’t have

Add `--check-git` to `run` or `submit` when you test a checkout that already exists on the VM. StratoPass reads the commit and the number of uncommitted changes, including untracked files, in your current Git repository. On the VM it reads the commit in the job’s working directory before starting the program. Use `--cwd` to select the remote checkout.

```sh
stratopass run --account NAME --cwd /repo --check-git -- pytest
```

The program runs either way. StratoPass then prints a warning on stderr if the commits differ, if they match but you have uncommitted local changes, or if it can’t find a commit on the VM. The warning also appears with `--brief` and on `wait` and `result`. It stays out of the saved logs. `status JOB_ID --json` shows both commits, the change count and any warning under `git_check`.

StratoPass sends nothing about your local repository to the VM. The check doesn’t compare uncommitted edits on the VM. It is unavailable in batches, with `--file` inputs, and on `local` and `claude`. Receipt providers and `--capture` need at least 128 bytes per stream, and the check uses 29 of them for stderr.

### Run a command with local files

Use `--file PATH` once per file. StratoPass copies just those files into a fresh directory, preserving their relative paths. The command runs there with empty stdin. For example, send a Python module and its tests without pushing a commit.

```sh
stratopass run --account NAME --file pricing.py --file tests/test_pricing.py -- python3 -m pytest
```

The VM needs Python 3 and any dependencies your command uses. StratoPass creates the directory under the system temp directory or, with `--cwd DIR`, inside `DIR`. It removes the directory when the program exits. A forced stop can leave it behind. You get stdout, stderr and the exit code. Generated files stay on the VM until cleanup.

To select several tracked files from your working tree, pipe `git ls-files -z` to `--files0-from -`. Run both commands in the same directory. Review the selection before sending it. StratoPass reads the files on disk, including uncommitted edits.

```sh
git ls-files -z -- 'src/*.py' 'tests/*.py' pyproject.toml |
  stratopass run --account NAME --files0-from - -- python3 -m pytest
```

You can also pass `--files0-from FILE`. The list must contain one or more UTF-8 paths, each ending in a NUL byte, and fit in 1 MiB. Batch rows require a named list. You can add individual `--file` paths, and each path must be unique across the whole selection.

Use relative paths to regular files. Prefix names starting with `-` with `./`. Absolute paths, `..`, symlinks and duplicate names are rejected. Run scripts through their interpreter because file permissions aren’t copied. Use `--file` and `--files0-from` with `-- PROGRAM`. Neither option can be combined with `--stdin`, `--python` or `--script`.

Each job accepts up to 1 MiB including names and framing, subject to the transport limits above. A batch reads up to 4 MiB across distinct `--file`, `--files0-from` and `--stdin` paths before starting any jobs. Dry runs read the files locally.

Job metadata records the count in `files`. Providers receive both names and contents. On `codex-agent` and `grok` they’re part of the prompt. Anything your program prints can appear in job logs.

### Compile and run a single file

With a C++ compiler on the VM, build and run in one job. Here `--cwd .` keeps the temporary executable in the workspace. If compilation fails, the command returns the compiler’s exit code. Otherwise the program gets one argument, `two words`.

```sh
stratopass run --account NAME --file main.cpp --cwd . -- sh -c 'c++ -std=c++17 main.cpp -o app && exec ./app "$@"' app 'two words'
```

### Keep a build cache across VM resets

Use `--cache REMOTE:KEY:DIR` with a command on Codex SSH, SSH or Unix `--provider local`. For example, keep Cargo’s `target` directory in Google Drive or OneDrive. Choose one line and replace the account, checkout, remote and key.

```sh
stratopass run --account build --cwd /repo --cache gdrive:app-linux-x64-rust-v1:target -- cargo test
stratopass run --account build --cwd /repo --cache onedrive:app-linux-x64-rust-v1:target -- cargo test
```

The **execution host** needs Python 3, rclone, network access and a named [Google Drive](https://rclone.org/drive/) or [OneDrive](https://rclone.org/onedrive/) remote. Run `rclone config` on that host and verify the name with `rclone listremotes --long`. For disposable VMs, provision this configuration separately at startup. Keep credentials out of the checkout, arguments and job inputs. On SSH the archive moves directly between the VM and storage. Only the wrapper, command, optional stdin and job results cross SSH.

- `REMOTE` is an existing rclone name. `KEY` identifies compatible builds. Include the project, target platform, compiler and a dependency version or lockfile hash. Change the key when these change. Each key maps to `StratoPass/cache-v1/KEY.tar.gz` in that remote.
- `DIR` is one top-level directory relative to the job’s working directory. Each field starts with an ASCII letter or digit and accepts up to 128 letters, digits, dots, underscores or hyphens. Use lowercase letters in the key.
- An absent or empty directory is eligible for restore. StratoPass downloads into temporary storage in the checkout, checks the archive and renames the staged directory into place. A nonempty directory takes priority. A successful command saves a nonempty directory. A failed command never publishes its changes.
- A missing object starts a cold build. Other restore failures skip both restore and save. Transfer errors appear on stderr and preserve the program exit code. The job timeout covers transfers and execution. Inspect `stratopass logs JOB_ID` for cache messages. A dry run only checks the request.
- Use `-- PROGRAM` with optional `--stdin`. Script and file-staging options are incompatible. The limit is 200,000 entries and 4 GiB each for the archive and file contents. Allow room for both on the host. The helper skips links to other paths and special files, stores hard-linked files independently and preserves file timestamps and executable bits. It repacks the full directory and asks rclone to compare checksums before copying.

**Trust and concurrency.** Cache only disposable build products. Archives can contain executable code and private data. Use a private remote and run trusted builds only. Anyone able to change a cached file can influence later builds. A build on the host can also access its rclone configuration. Use a dedicated account with limited permissions. Avoid simultaneous writers to a checkout or key. Use separate directories or clean the existing directory when changing keys.

#### Trigger a cached job through MCP

The optional [stdio server](../scripts/cache_mcp.py) exposes one tool, `run_cached_build()`. The operator fixes the command and destination at startup. The tool takes no arguments and returns only the job ID, state and exit code. For SSH it keeps the last 4 KiB of each log stream. Use the job ID to inspect the logs separately.

Set your MCP client to launch the following command using absolute paths. Use `--local` in place of `--account build` for a Unix job on this machine. The server requires Python 3.10+ and the MCP Python SDK. `uv run` reads the dependency from the script.

```sh
uv run --script /path/to/stratopass/scripts/cache_mcp.py \
  --cli /path/to/stratopass/build/stratopass --account build --cwd /repo \
  --cache gdrive:app-linux-x64-rust-v1:target -- cargo test
```

The normal CTest suite uses fake SSH and rclone executables. To try the MCP flow locally with rclone, Make and a C compiler, run the following from the source checkout. It compiles a tiny program, removes the build directory and checks that the next build runs the restored executable without recompiling.

```sh
uv run --script tests/fixtures/cache_mcp_smoke.py build/stratopass
```

For **live** tests, use a remote configured on this machine. Each test uploads synthetic data under a random key and deletes that object after the check. The first test verifies the restored bytes after a failed build. The MCP test uploads a small executable. Use only a destination where this is allowed.

```sh
python3 -I tests/fixtures/cache_roundtrip.py build/stratopass gdrive --mib 17
python3 -I tests/fixtures/cache_roundtrip.py build/stratopass onedrive --mib 17
uv run --script tests/fixtures/cache_mcp_smoke.py build/stratopass --remote gdrive
uv run --script tests/fixtures/cache_mcp_smoke.py build/stratopass --remote onedrive
```

### SSH file transfers

Use `push` to upload one regular file or `pull` to download one. The limit is 16 MiB in either direction. Linux, macOS and Windows clients can connect to a Unix host with Python 3. The SSH process has a five-minute timeout.

```sh
stratopass push -w my-codex inputs.csv inputs.csv
stratopass pull -w my-codex results.csv results.csv
```

For a saved `ssh` or `codex` account, replace `-w my-codex` with `--account NAME`. The transfer uses the account’s SSH executable, host, quota checks and exclusive slot.

- `push` takes an in-memory snapshot of files up to 128 KiB. For larger files, the client reads the same open file twice. The first pass records the running SHA-256 digest after each 128 KiB block. The second checks that digest before sending each block. Each byte travels over SSH once.
- `pull` reads the remote file once. The host streams up to 128 KiB at a time, checks the file’s size and modification time, then sends the SHA-256 digest.

Choose a new destination name. The receiver writes to a private temporary file and verifies the digest before publishing the file. It never overwrites a destination, even if another process creates it during the transfer. Pushes and Unix pulls use a hard link in the original destination directory, even if it moves. Windows pulls rename the open temporary file.

A successful transfer prints the SHA-256 digest. If a push is unconfirmed, check the destination on the same host before retrying. Transfers create no job record. Both paths can appear in local process listings and shell history.

Only send data authorized for the target. Commands, scripts and output can appear in process listings, shell or provider histories, remote repositories and logs. Keep secrets out of them. Protect local job data under `$XDG_STATE_HOME/stratopass` (default `~/.local/state/stratopass`) or `%LOCALAPPDATA%\StratoPass\state` on Windows, or set `STRATO_STATE` to a private directory. Output remains there until you remove it.

## Profiles and batches

Save a JSON file at `$XDG_CONFIG_HOME/stratopass/config.json` (default `~/.config/stratopass/config.json`) or point `STRATO_CONFIG` at one. Windows falls back to `%USERPROFILE%\.config\stratopass\config.json` if HOME is unset. Use a file you own, with no group or other write access. The optional `bin` field selects a trusted executable.

```json
{"profiles":{"ci":{"provider":"codex","workspace":"my-codex","timeout":600}}}
```

Use `stratopass run --profile ci -- make test`. For a batch, save a JSON array of argument lists as `batch.json`. Each row contains the arguments after `run`.

```json
[
  ["--profile", "ci", "--", "make", "test"],
  ["--provider", "colab-ssh", "-w", "analysis", "--", "python3", "--version"]
]
```

```sh
stratopass batch batch.json --check
stratopass batch batch.json --dry-run
stratopass batch batch.json --jobs 2 --brief
```

If several rows use the same saved account, run `stratopass batch batch.json --jobs 2 --one-per-account`. For rows targeting `build`, `build` and `docs`, the first build and the docs job can start together. The second build starts after the first finishes, even if the first failed. Reports stay in manifest order.

This option runs at most one row per `--account` name at a time within the batch. Each row keeps its original target. Rows without `--account` can use any free worker. If another process holds the account, the row’s `--wait-slot` limit still applies.

Use `--check` when you only need to validate a manifest. It runs the same offline checks as `--dry-run` and prints `planned`, a tab and the row count on success. A bad row returns 125 with its one-based index on stderr and no partial output. It creates no jobs and checks no live quota. Use `--dry-run --json` instead to inspect the selected targets. In batches, spell a path named `--check` as `./--check`.

The CLI checks all rows offline before starting any. Repeated script paths share a snapshot during execution. StratoPass caches up to 4 MiB of script contents per batch and stores overflow in private temporary files. Dry runs never stage files. Reports stay in input order. The default is two concurrent jobs, with a limit of ten. A batch of agent jobs sends a separate request for each row. To use one model turn for several checks, put them in one script.

Use `batch FILE --brief` for one tab-separated line per row in input order. Each line has the job ID, state and exit code, just like `run --brief`. A dash in the first column means the row has no saved job ID. A dash in the third means the exit code is unknown. Use `--json` instead for full metadata. Put output options on the batch command itself.

A batch waits for every row and returns the first nonzero exit in input order, or 0 if all succeeded. If writing the report fails, the CLI returns 125 and gives a local lookup command on stderr. Use that command to check saved jobs without resubmitting the batch. A failed write of a `status` or `wait` response also returns 125.
