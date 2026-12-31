# StratoPass reference

[Agent setup](https://github.com/1337isnot1337/stratopass/blob/main/llms.txt) · [Benchmarks](https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/README.md)

## Install

Use the installer from a checkout. It verifies the selected archive against the release’s `SHA256SUMS` and checks the executable version. It leaves shell startup files and unrelated executables alone.

| Client | Command | Default executable |
| --- | --- | --- |
| Linux x64 and ARM64 | `bash scripts/install.sh` | `$HOME/.local/bin/stratopass` |
| macOS Intel and Apple silicon | `bash scripts/install.sh` | `$HOME/.local/bin/stratopass` |
| Windows x64 | `pwsh -NoProfile -File scripts/install.ps1` | `$env:LOCALAPPDATA\StratoPass\bin\stratopass.exe` |

To install offline, download the matching [archive](https://github.com/1337isnot1337/stratopass/releases) and `SHA256SUMS` to one directory. Pass `--from DIR` on Unix or `-From DIR` on Windows. To change the destination prefix use `--prefix DIR` or `-Prefix DIR`.

Linux binaries target Ubuntu 24.04 and require compatible glibc, libstdc++, zlib and OpenSSL 3. macOS binaries link OpenSSL statically. The Windows client uses native executables, including OpenSSH, and needs Windows 10 version 1903 or newer for UTF-8 command lines. Use WSL for the Gemini adapter. The client platform and the remote workspace are independent. Remote programs run in a Unix environment.

### Build from source

Use a C++20 compiler and CMake 3.20 or later. On Debian or Ubuntu, install `cmake g++ libssl-dev zlib1g-dev nlohmann-json3-dev python3 git openssh-client coreutils`. On macOS ensure Python 3 and Git are installed, then install `nlohmann-json openssl@3 coreutils` with Homebrew, set `OPENSSL_ROOT_DIR=$(brew --prefix openssl@3)` in the environment and put the coreutils `libexec/gnubin` directory on PATH for the SSH tests.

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

The tests use local fixtures for provider CLIs. Run `stratopass doctor --json` to check installed executables. Only a real job can verify authorization and connectivity.

## First command

In a Codex cloud task with SSH enabled, select **Set up SSH** in the desktop app. Choose a profile name, create the profile, and verify the connection and host key with the command the app provides. Use the profile name as the workspace. See [OpenAI’s setup instructions](https://learn.chatgpt.com/docs/environments/cloud-environments#preview-an-app-or-connect-over-ssh).

```sh
stratopass run -w my-codex -- pwd
stratopass run -w my-codex -- /bin/sh -c 'printf "hello\n"; exit 7'
echo "$?"
```

The second program prints `hello` and exits with status 7. StratoPass passes each argument literally. Use a shell explicitly for pipelines and redirects.

## Choose where a program runs

| Provider | Workspace passed with `-w` | How results arrive |
| --- | --- | --- |
| `codex` (default) | Codex SSH profile | Direct SSH. Separate stdout and stderr |
| `ssh` | Existing SSH alias | Same transport for another authorized host |
| `gemini` | Full UUID of an initialized Antigravity remote session | Experimental remote Bash mode. Checks session and paste before pressing Enter |
| `colab-ssh` | Existing Colab session name | Direct `colab ssh`. Leaves the session running |
| `colab` | Omit | Direct `colab run`. Requests a temporary CPU runtime |
| `dock` | Existing Codex portal | Detached [Dock](https://github.com/ekisu/dock) job. A receipt separates the two streams in the combined log |
| `raft` | Existing `location:box-id` | Direct [CloudSSH](https://github.com/Microck/cloudssh) execution |
| `codex-agent` | Omit | One Codex Cloud request per job, with automatic receipt capture |
| `claude` | Omit | One [Claude Code cloud](https://code.claude.com/docs/en/claude-code-on-the-web) request. Experimental automatic capture on Linux and macOS, with manual recovery |
| `local` | Omit | Explicit local test run |

Install and sign into the CLI for each provider you use. SSH needs a verified host key, a noninteractive login, `/bin/sh` and GNU `timeout` on the target. Use `--cwd` to select a checkout. StratoPass suppresses an SSH profile's interactive startup command.

For [Antigravity](https://antigravity.google/docs/remote-agents/?tab=cli), use agy 1.6.4 or later, tmux and Python 3. Send one message in a remote session to start its sandbox. Resume that session with its full UUID. Verify the workspace yourself if agy requests trust. `STRATO_GEMINI_DIR` can point to an existing empty, owner-only directory. The adapter reads the terminal, so UI changes can block it.

[Colab](https://github.com/googlecolab/google-colab-cli) uses compute units. Check `colab usage` and `colab sessions` before allocation and after interruption. A direct job can still consume plan capacity. StratoPass does not determine entitlements, provision Codex workspaces, pool accounts or switch providers automatically.

## Run and collect

```sh
stratopass run -w my-codex --dry-run --json -- make test
stratopass run --provider colab-ssh -w analysis --script checks.sh -- quick
job=$(stratopass submit -w my-codex --timeout 600 -- make test)
stratopass status "$job" --json
stratopass wait "$job"
stratopass stats --json
```

`submit` leaves a local worker running. Keep the machine online. `wait` replays output after the worker finishes. `logs` prints the output saved so far. `result` replays it with the program exit code. Use `cancel` to request cancellation. A provider may keep working after local cancellation.

`run --json` prints metadata and still returns the program status. A nonzero program exit is `failed`. A deadline normally returns 124. Status 125 can also indicate a CLI problem. Check the JSON state to distinguish a program that exited 125 from an unconfirmed run. A `blocked` run stopped before dispatch. An `unknown` run may have executed. Check the original workspace before retrying.

### Claude results

Install Git and the Claude CLI. Sign in with a Claude account and enable cloud repository uploads. An API key alone is insufficient. StratoPass submits a temporary Git repository containing only the generated Python runner and its inputs. Claude’s submission reply identifies the session. It does not include the program’s output.

On Linux and macOS, install tmux to enable automatic capture. When the Claude CLI advertises session attachment, StratoPass opens the existing session in a private terminal and reads its output. It sends no keystrokes or follow-up prompt. It checks the job ID, exit status, retained byte limits and digests before accepting a receipt. Account restrictions can still prevent attachment.

If attachment is disabled, the CLI needs interaction, or a verified receipt is unavailable, the job can return `awaiting_receipt` with status 125. Native Windows uses this manual path. Open the original session URL, save the final JSON and use the **local** job ID to collect it. If the state is `unknown` and there is no URL, check existing cloud sessions for a receipt with the same job ID. Do not resubmit the command.

```sh
stratopass run --provider claude --tail 128 -- python3 -c 'print(6*7)'
stratopass list
stratopass collect JOB_ID receipt.json
```

## Output, files and privacy

SSH and local jobs spool full output. Other adapters run a small Python 3 wrapper on the VM. Long arguments and scripts use Python’s zlib module when compression saves space. Use `status JOB_ID --json` to check `stdout_dropped` and `stderr_dropped` before relying on complete logs. The wrapper returns a receipt with the job ID, exit status, two Base64 streams, SHA-256 digests of the retained bytes and counts of the bytes omitted from the start of each stream. The default per-stream tail is 512 bytes for agent requests and 4,096 for other receipts. `--tail 0` keeps the status and byte counts. Both hashes then cover empty strings. Checksums detect transcription errors. A remote endpoint or agent can fabricate a receipt, so independently verify consequential results.

Pass `--script FILE` to send a shell script, up to 1 MiB before transport-specific limits. Dock needs an encoded request under 112 KiB. Gemini needs a shell command under 128 KiB after encoding. The script runs with `/bin/sh`. Ordinary program arguments refer to files already on the target. To move one regular file up to 16 MiB on an SSH workspace, use a new destination name. Transfers require Python 3 and hard-link support, verify the SHA-256 digest, and refuse to overwrite a destination.

```sh
stratopass push -w my-codex inputs.csv inputs.csv
stratopass pull -w my-codex results.csv results.csv
```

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
stratopass batch batch.json --dry-run
stratopass batch batch.json --jobs 2 --json
```

The CLI checks all rows offline before starting any. Reports stay in input order. The default is two concurrent jobs, with a limit of ten. A batch of agent jobs sends a separate request for each row. To use one model turn for several checks, put them in one script.
