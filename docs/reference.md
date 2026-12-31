# StratoPass reference

[Agent setup](https://github.com/1337isnot1337/stratopass/blob/main/llms.txt) · [Benchmarks](https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/README.md)

## Install on Linux

From a checkout, run `bash scripts/install.sh`. The installer verifies the pinned release checksum and version, then installs the executable under `$HOME/.local/bin`. Use `--prefix DIR` to change the installation prefix or `--from DIR` to use a local archive and checksums. It leaves existing programs and shell startup files alone.


The [release archive](https://github.com/1337isnot1337/stratopass/releases) contains the x86-64 executable and Bash and Fish completions. It was built on Ubuntu 24.04 and requires compatible glibc, libstdc++ and OpenSSL 3 libraries. For manual installation, download the archive and `SHA256SUMS` into an empty directory, then run

```sh
sha256sum -c SHA256SUMS
tar -xzf stratopass-linux-x86_64.tar.gz
install -Dm755 bin/stratopass "$HOME/.local/bin/stratopass"
stratopass doctor
```

### Build from source

```sh
sudo apt-get install cmake g++ libssl-dev nlohmann-json3-dev python3 git openssh-client
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel 2
ctest --test-dir build --output-on-failure
cmake --install build --prefix "$HOME/.local"
stratopass doctor
```

Use a C++20 compiler and CMake 3.20 or later. The tests use local fixtures for the provider CLIs. The doctor command checks installed executables without contacting providers.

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
| `claude` | Omit | One [Claude Code cloud](https://code.claude.com/docs/en/claude-code-on-the-web) request. Collect the receipt manually |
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

For Claude, StratoPass creates a temporary Git repository containing one generated Python script. Sign in with a Claude account and enable cloud repository uploads. An API key alone is insufficient. Open the returned session URL and copy the final JSON object into a file. A successful submission returns 125 with state `awaiting_receipt`. Use the local job ID for `collect`, which returns the program’s exit status.

```sh
stratopass run --provider claude --tail 128 -- python3 -c 'print(6*7)'
stratopass list
stratopass collect JOB_ID receipt.json
```

## Output, files and privacy

SSH and local jobs spool full output. Other adapters run a small Python 3 wrapper on the VM. The wrapper returns a receipt with the job ID, exit status, two Base64 streams, SHA-256 digests of the retained bytes and counts of the bytes omitted from the start of each stream. The default per-stream tail is 512 bytes for agent requests and 4,096 for other receipts. `--tail 0` keeps the status and byte counts. Both hashes then cover empty strings. Checksums detect transcription errors. A remote endpoint or agent can fabricate a receipt, so independently verify consequential results.

Pass `--script FILE` to send a shell script, up to 1 MiB before transport-specific limits. Dock needs an encoded request under 112 KiB. Gemini needs a shell command under 128 KiB after encoding. The script runs with `/bin/sh`. Ordinary program arguments refer to files already on the target. To move one regular file up to 16 MiB on an SSH workspace, use a new destination name. Transfers require Python 3 and hard-link support, verify the SHA-256 digest, and refuse to overwrite a destination.

```sh
stratopass push -w my-codex inputs.csv inputs.csv
stratopass pull -w my-codex results.csv results.csv
```

Only send data authorized for the target. Commands, scripts and output can appear in process listings, shell or provider histories, remote repositories and logs. Keep secrets out of them. Protect local job data under `$XDG_STATE_HOME/stratopass` (default `~/.local/state/stratopass`) or set `STRATO_STATE` to a private directory. Output remains there until you remove it.

## Profiles and batches

Save a JSON file at `$XDG_CONFIG_HOME/stratopass/config.json` (default `~/.config/stratopass/config.json`) or point `STRATO_CONFIG` at one. Use a file you own, with no group or other write access. The optional `bin` field selects a trusted executable.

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
