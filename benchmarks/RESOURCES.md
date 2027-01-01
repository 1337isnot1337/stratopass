# Offline resource benchmarks

CI compares the packaged Linux x86-64 candidate with earlier releases on the same runner. The scripts use temporary local state and contact no providers. The [verification job](https://github.com/1337isnot1337/stratopass/blob/main/.github/workflows/ci.yml) lists the release checksums and commands for the full suite.

Use a quiet Linux host with procfs, Python 3 and GNU time at `/usr/bin/time`. In a POSIX shell, set `baseline`, `previous`, `last`, `v036`, `v037` and `candidate` to the absolute paths of the verified v0.2.0, v0.3.1, v0.3.5, v0.3.6, v0.3.7 and current binaries, respectively. Run from the repository root.

```sh
(
    set -eu
    python3 benchmarks/resources.py "$baseline" "$candidate"
    python3 benchmarks/accounts.py "$candidate"
    for suite in workloads bounded history
    do
        python3 "benchmarks/$suite.py" "$baseline" "$candidate"
    done
    for suite in collect scripts transfer pull batch_scripts log_tail
    do
        python3 "benchmarks/$suite.py" "$previous" "$candidate"
    done
    python3 benchmarks/transfer.py "$previous" "$candidate" --account
    python3 benchmarks/history.py "$previous" "$candidate" --large
    python3 benchmarks/batch_scripts.py "$previous" "$candidate" --agent
    python3 benchmarks/idle.py "$previous" "$candidate"
    python3 benchmarks/batch_stdin.py "$candidate"
    python3 benchmarks/brief.py "$candidate" --batch-check
    python3 benchmarks/receipt_size.py
    python3 benchmarks/bounded.py "$last" "$candidate" --compare-captures
    python3 benchmarks/terminal_cost.py "$last" "$candidate"
    python3 benchmarks/accounts.py --pinned-fixture "$last" "$candidate"
    python3 benchmarks/transfer.py "$v036" "$candidate" --framed-baseline
    python3 benchmarks/many.py "$v036" "$candidate"
    python3 -I benchmarks/mixed.py "$v036" "$candidate"
    python3 benchmarks/input_transfer_cost.py "$v036" "$candidate"
    python3 -I benchmarks/codex_noise.py "$v037" "$candidate"
    python3 benchmarks/wait_slot.py "$candidate"
)
```

To compare terminal output, queue delays and SSH transfers, set `v0322`, `v0323` and `v0324` to the verified binaries for v0.3.22, v0.3.23 and v0.3.24.

```sh
python3 -I benchmarks/run_brief.py "$v0322" "$candidate"
python3 -I benchmarks/slot_handoff.py "$v0322" "$candidate" --ticket
python3 -I benchmarks/many.py "$v0323" "$candidate" --batch
python3 -I benchmarks/input_transfer_cost.py "$v0324" "$candidate" --framed
```

## What CI checks

`resources.py` times one local `/bin/true`, a 32-job dry run and two serial batches. One batch runs `/bin/true` eight times. The other runs 32 shell commands with distinct binary logs and deliberate failures. The `stats` cases use two synthetic histories. One contains 5,000 successes. Half of the 20,000 jobs in the other are failures with diagnostics and token counts. A resource regression fails CI only when the increase exceeds both the relative and absolute thresholds in `GATES`.

`workloads.py` sums times for 24 serial shell commands and measures their status queries separately. It checks binary output, `logs` and `result` replay, and scripts of 1 KiB and 256 KiB. The detached `submit` and `wait` pair measures only end-to-end wall time because neither CLI accounts for the worker's CPU or memory. Only correctness failures stop this suite.

`bounded.py` simulates SSH with 8 MiB of stdout and 2 MiB of stderr. It checks full output on both binaries and two capture limits on the candidate. `--capture 512` keeps the last 512 bytes per stream and must reduce stored state. `--capture 0` saves no log bytes. Both must return exit 23 and exact dropped-byte counts with request and response together under 1% of the raw output size.

`collect.py` verifies legacy receipts on both binaries and a compact Claude receipt on the candidate alone. `receipt_size.py` compares encoded receipt sizes. `log_tail.py` checks saved binary logs against caller-side tails and uses empty logs to isolate extra reads for `--tail 512` and `--tail 0`.

`history.py` verifies newest-first JSON output against 5,000 synthetic jobs. The candidate's `list --limit 10 --json` must return the ten newest records in under 1% of the baseline's full output bytes. It still scans the history. The `--large` fixture adds 4,096 diagnostic bytes to every record. Full JSON and text listings must each match their reference output and save at least 8 MiB of median peak RSS against v0.3.1.

Run `python3 -I benchmarks/history.py V0328 CANDIDATE --provider` to find the ten newest unconfirmed Codex agent jobs across four accounts in a history of 5,000 jobs. The baseline filters by state and uses the smallest limit that includes all ten. The candidate also filters by provider. The benchmark checks every output byte and excludes any extra work needed to select the ten jobs from the baseline response.

Run `python3 -I benchmarks/command_limit.py V0328 CANDIDATE --dock` to compare checks for an oversized Dock request while the account slot is locked. It uses a one-second wait budget and no provider connection.

Run `python3 -I benchmarks/replay_check.py V0333 CANDIDATE --save` on Linux to compare shell redirection with `--save-stdout`. Each run saves 1 MiB of binary output. The checks cover existing files and a change to the saved stderr bytes. All destinations are inside a temporary directory.

Run `python3 -I benchmarks/replay_check.py V0331 CANDIDATE` on Linux to check `result --require-complete` with a compact receipt containing 1 MiB per stream. It checks both versions on the original bytes, then shortens or extends stdout and replaces or empties stderr. The script reports median CPU, elapsed time and peak RSS for intact output after one warmup, plus file count and metadata size. CPU includes GNU time. Elapsed time includes both pipes.

Run `python3 -I benchmarks/input_transfer_cost.py V0331 CANDIDATE --output` to measure SSH capture replies. A local stand-in runs the remote wrapper with a 1 MiB limit. It sends back the combined C++ sources in `src`, 1 MiB of pseudorandom bytes or 1 MiB of zeros. The benchmark checks the program exit and both streams. It counts application bytes before SSH framing or compression, including the command and wrapper in the total.

Run `python3 -I benchmarks/install_download.py scripts/install.sh dist` on Linux with a matching release directory. A local `curl` stand-in serves the verified release. It counts the payload bytes requested on the first install and two reinstalls, one with an archive-only manifest and one with executable digests. These counts exclude the installer script and HTTP headers.

Run `python3 -I benchmarks/history.py V0334 CANDIDATE --truncated` to find successful jobs with dropped output among 5,000 saved jobs. Both commands request brief rows. The baseline returns every successful job. The candidate returns only the rows with recorded drops. The benchmark checks both outputs byte for byte.

Run `python3 -I benchmarks/history.py V0332 CANDIDATE --timings` on Linux to compare a full listing with the p50 and p95 report for 5,000 jobs on 13 accounts. The benchmark independently sorts the known waits and durations for each account. It omits the time a caller would need to parse the listing and compute the same report.

Run `python3 -I benchmarks/file_list.py V0332 CANDIDATE` from a Linux Git checkout. The benchmark previews the same build inputs using individual paths and the output of `git ls-files -z`. It compares argument and pipe sizes, checks 256 jobs with the same inputs and runs the package tests from six selected files. The batch check compares the full JSON plans, then measures CLI CPU for three validation runs after warmup.

Run `python3 -I benchmarks/history.py V0330 CANDIDATE --accounts` on Linux to compare 13 individual account queries with a single `stats --by-account --json` report. Both versions read the same history of 5,000 jobs. The script checks all 13 summaries and the combined totals. It measures three runs after warmup.

Run `python3 -I benchmarks/command_limit.py V0329 CANDIDATE --batch` on Linux to compare CPU time spent preparing 16 jobs that use one 720,469-byte input. A held account slot stops each row after encoding. Each version runs the same batch three times with a Python script, three times with stdin and three times with `--file`.

Run `python3 -I benchmarks/completed_batch.py V0329 CANDIDATE` for completed jobs. A local Raft stand-in executes each wrapper once. The benchmark compares the first 30 Python modules in the benchmarks directory and a generated test matrix. It checks every digest, job ID, stream and exit code. With one worker, Linux `schedstat` reports the CLI’s own CPU time. The process tree measurement includes the stand-in and programs.

`batch_scripts.py --agent` plans 256 Codex agent requests sharing a 1 MiB script. It verifies every plan without starting Codex. `idle.py` counts voluntary context switches in the CLI while its child waits on a local socket for 1.5 seconds. This single observation measures how often a sleeping process yields the CPU. It cannot measure energy consumption.

`accounts.py` checks 256 offline plans against synthetic registries of 11 and 256 accounts. It verifies ordering and absence of job state, with no calls to SSH or a quota adapter. `--pinned-fixture` measures inventory with shared and distinct identities. Version 0.2.0 predates accounts.

The transfer benchmarks compare the candidate with v0.3.1 using a 16 MiB fixture and a local mock SSH process. `transfer.py` verifies the upload at the mock receiver. `pull.py` replays a response and verifies the saved file. Both check the byte count and SHA-256 digest.

CI fails the memory check if the CLI’s median peak resident memory (RSS) exceeds 80% of the baseline and also exceeds the threshold for that direction (32 MiB for uploads, 24 MiB for downloads). The extra `transfer.py --account` run uses a temporary account only on the candidate and skips this check.

When comparing two builds that both expect `OK` and a space before the upload digest, use `transfer.py --framed-baseline`. Leave it off for v0.3.1, which expects the digest alone.

`many.py` stores 128 finished local jobs with mixed exits. It checks that one grouped query returns the same rows in the same order as 128 separate calls. For `wait`, it also checks the first nonzero exit. Each measurement includes process startup. Child CPU excludes the Python driver.

With `--batch`, `many.py` runs 128 commands per sample. Half use a local SSH stand-in. It checks the report against each saved job and both log files. The [Linux process I/O counters](https://man7.org/linux/man-pages/man5/proc_pid_io.5.html) `wchar` and `syscw` measure logical bytes and write calls during the batch, including pipes. The benchmark also measures the number of bytes sent to the terminal.

`mixed.py` adds eight log reads and a health query to the 128-job workload. It checks that both builds produce the same output and leave all saved files unchanged.

Run `python3 -I benchmarks/codex_noise.py V038 CANDIDATE --tools` on Linux to compare Codex event collection with v0.3.8. A local stand-in emits a command log, then a verified answer with binary output and exit 23. The 9 MiB case checks that the candidate recovers the answer. A log that pushes a single JSON line past 16 MiB must stay unconfirmed. The benchmark records the CLI’s memory high-water mark at the final provider flush, so it misses any later peak.

`codex_noise.py` runs a local Codex stand-in that returns binary program output and a nonzero exit. It varies diagnostic volume independently of the JSON event stream, checks whether a receipt was saved and samples the CLI’s memory high-water mark at the last provider flush. This sample excludes any later growth during final parsing.

`input_transfer_cost.py` feeds 1 MiB of random, mixed and repetitive data through SSH capture. Its local SSH stand-in runs the actual wrapper and checks both output streams, the exit code and the digest of the input. Byte counts cover the remote command, stdin and replies before SSH framing and encryption. CI checks byte savings on random and mixed input and allows up to 512 bytes of overhead on repetitive input. Timing includes the stand-in and workload. Smaller cases exercise the 512-byte boundary and compare command arguments with stdin. The CLI memory sample comes from the end of the request.

With `--framed`, `input_transfer_cost.py` compares captured uploads against v0.3.24. The cases include the project’s C++ sources, a generated Python script, that script with separate stdin and four binary inputs. CI requires at least 10% fewer bytes in six cases and no increase for 1 MiB of random data. The test checks the digest and size of what the program read, both output streams and exit 23.

Run `python3 -I benchmarks/gemini_cancel.py V0335 CANDIDATE` on Linux to compare cancellation before and during submission, during a terminal read and between reads. A local stand-in records Enter without running a command. The timing covers the interval from invoking `cancel` to the original CLI returning during a two-second polling gap. CPU includes the full fixture and its subprocesses. The report uses three runs after warmup and checks the outcome of every request.

Run `python3 -I benchmarks/strict_run.py V0336 CANDIDATE` on Linux to compare `run --brief` followed by `result ID --require-complete` with `run --require-complete`. Both paths run `/bin/cat` once and return the same 15,076 bytes. The script alternates order for 11 measured pairs after warmup. It measures local CLI and program time, excluding setup, cloud startup and network latency.

Run `python3 -I benchmarks/terminal_cost.py V0332 CANDIDATE --cpu-limit` on Linux to compare terminal dimensions under a five-second soft CPU limit. The stand-in executes the command once, then returns short or full binary streams. The benchmark checks the arguments, output, exit code and room for a redraw. Terminal dimensions do not measure CPU time.

Run `python3 -I benchmarks/terminal_cost.py V0326 CANDIDATE --pastes` to measure the number of terminal cells a large Gemini command uses. The stand-in displays a paste length and runs the actual command. The benchmark checks all arguments, both output streams, the exit code and how much space remains for a large reply. It leaves the widest scrollback case unchanged. Cell counts describe terminal dimensions. Measure CPU and memory separately.

Run `python3 -I benchmarks/command_limit.py V0327 CANDIDATE --preview` to check offline plans and occupied accounts. The benchmark holds a local slot lock and gives a command that exceeds the terminal limit one second to acquire it. It checks that the candidate rejects the command before waiting. For a large script that fits after compression, it compares the preview with the command sent to a local stand-in and verifies the script digest.

Run `python3 -I benchmarks/command_limit.py V0325 CANDIDATE` on Linux to check the 128 KiB command limit. The test passes a generated Python test matrix as a script and as stdin. It verifies that v0.3.25 stops before opening a terminal and the candidate sends each command once. Local Gemini and Raft stand-ins run the command. The test checks the SHA-256 digest against the original input and verifies that a short script keeps the same encoded size. `tests/command_limit.py` checks that a command that still exceeds the limit stops before dispatch.

`wait_slot.py` runs once per Linux package. It checks seven lock and cancellation paths, counting quota checks and dispatches. In the lost-reply case the provider must receive exactly one request. A cancelled or expired wait must send none.

## Reading the JSON

The timing suites discard a warmup and use three measured rounds. Script staging and log replay check byte counts in a single run. Times are medians in milliseconds from CLI launch through exit. Linux `wait4` includes user and system CPU from reaped descendants. The `stats` cases include the GNU time launcher in wall time and report CPU in 10 ms increments. Runner load and filesystem speed affect timings.

`peak_rss_kib` is the highest individual process reading across samples. Inherited launcher memory can mask differences near the `/bin/true` control. Do not subtract the control or infer total process tree memory.

Transfer wall time and CPU time include the mock SSH process. Neither benchmark runs the remote Python helper or measures network throughput. The mock samples the CLI’s peak RSS before exiting, so later allocations can be missed. `transfer.py` samples CLI reads before acknowledging the upload. In `pull.py`, both `median_cli_rchar_bytes` and `median_cli_wchar_bytes` include the mock sender and local file publication through exit.

Linux `rchar` and `wchar` count logical bytes, including cached reads and pipe traffic. A payload can count more than once. `syscr` counts read calls. Read counters for `history.py` and `collect.py` include GNU time. Collection also includes Python's pipe reads. Unavailable counters report `null`.

State bytes count file contents, excluding fixtures and filesystem overhead. SSH timings include the local workload and relay. Wire bytes count the command, stdin and both output streams before SSH framing, encryption or compression. The simulation measures no network latency.

## Release measurements

### Checking a batch and waiting for jobs

On the [v0.3.7 release runner](https://github.com/1337isnot1337/stratopass/actions/runs/53059741258/job/164303778066), a single invocation handled 128 already finished jobs. Each query returned the same 1,040 bytes in the same order as the separate v0.3.6 calls. Grouped `wait` returned the first nonzero exit in argument order, 23.

| Query | Separate calls, wall | One call, wall | Separate calls, child CPU | One call, child CPU |
| --- | ---: | ---: | ---: | ---: |
| `status --brief` | 193.662 ms | 3.165 ms | 182.382 ms | 3.052 ms |
| `wait --brief` | 193.146 ms | 3.065 ms | 181.922 ms | 2.962 ms |

These are medians of three local runs on Linux x86-64. No provider was involved. In a separate test, a one-second wait for a busy account used 3.529 ms of child CPU, made no quota calls and dispatched no job.

If only the count is needed, `batch --check` validated the same 256 rows as `batch --dry-run --json` and printed 12 bytes instead of 33,538. That is 4 visible tokens instead of 9,474 with tiktoken 0.14.0 and `o200k_base`, excluding tool framing.

For a 1 MiB random input and a 64-byte capture per stream, the SSH stand-in measured 1,400,066 bytes with v0.3.6 and 1,050,682 with v0.3.7. Child CPU fell from 103.252 to 84.703 ms. This measures the local wrapper and workload before SSH encryption or compression.

### Compact job status

The six offline records in `brief.py` include successful, failed and unconfirmed jobs, a real program exit of 125, and retained and dropped output. The benchmark checks the exact bytes and return code of each query, then totals the output. The optional `--tokens` flag requires a locally cached `o200k_base` vocabulary. It counts UTF-8 text directly and uses Base64 for binary streams. Tool framing and provider billing are outside these estimates.

Across the six `status` queries, the [v0.3.5 candidate](https://github.com/1337isnot1337/stratopass/commit/832b831787151876d7eefc95bf46627f65a42397) returned 71 bytes in brief mode, 253 bytes by default and 1,659 bytes in JSON. With tiktoken 0.14.0, those responses used 34, 85 and 507 visible tokens. Use `--brief` when state, exit and omitted counts suffice. A quiet program can produce fewer bytes on its own.

### Streaming transfers

The [v0.3.4 release check](https://github.com/1337isnot1337/stratopass/actions/runs/53052062681/job/164278127005) transferred a 16 MiB file through a local SSH test double. Values are medians of three runs on the same Linux x64 runner.

| Operation | v0.3.1 | v0.3.4 |
| --- | ---: | ---: |
| Push, CLI peak RSS at acknowledgment | 40,584 KiB | 8,188 KiB |
| Push, wall time | 71.31 ms | 65.67 ms |
| Push, CPU time | 73.81 ms | 78.80 ms |
| Pull, CLI peak RSS at handoff | 22,228 KiB | 8,092 KiB |
| Pull, wall time | 64.33 ms | 48.11 ms |
| Pull, CPU time | 70.13 ms | 53.33 ms |

In this test, v0.3.4 read the 16 MiB upload twice and sent it once. Median push CPU time was 6.8% higher than in v0.3.1.

### Repeated scripts, transfers and saved logs

The [v0.3.3 verification](https://github.com/1337isnot1337/stratopass/actions/runs/53049057999/job/164268600712) compared both binaries on one Linux x64 runner. Timing and memory figures are medians of three samples after warmup.

| Workload | v0.3.1 | v0.3.3 |
| --- | ---: | ---: |
| Plan 256 jobs sharing a 1 MiB script, wall time | 258.71 ms | 3.87 ms |
| Same plan, CPU time | 258.60 ms | 3.79 ms |
| Same plan, logical bytes read by the CLI | 268,461,520 | 1,074,640 |
| Stage a 1 MiB foreground SSH script on disk | 1 MiB | 0 B |
| Collect a 291-byte receipt, wall time | 7.34 ms | 5.08 ms |
| Same collection, minor page faults | 1,386 | 362 |
| Push 16 MiB to a mock SSH receiver, CLI peak RSS at acknowledgment | 40,696 KiB | 24,520 KiB |
| Replay 10 MiB of saved logs, output bytes | 10,485,760 | 1,024 with `--tail 512` |

Batch planning reuses a snapshot of the script. Actual job execution and VM startup are outside that measurement. Log replay with a tail reads the end of each stream and preserves both full files on disk. The SSH fixtures measure local processing only.

To reproduce this table, use the scripts from `4b3c0f6` with v0.3.1 and v0.3.3. Run only `collect`, `scripts`, `transfer`, `batch_scripts` and `log_tail`.

### Earlier releases

The [v0.3.0 verification job](https://github.com/1337isnot1337/stratopass/actions/runs/53039646323/job/164237145321) compared both packaged binaries on one Linux x64 runner. Times are medians of three measured rounds after warmup.

| Workload | v0.2.0 | v0.3.0 |
| --- | ---: | ---: |
| Detached local submit and wait | 155.45 ms | 15.80 ms |
| 32 mixed programs, wall time | 88.53 ms | 81.22 ms |
| 32 mixed programs, CPU | 47.86 ms | 44.06 ms |
| 24 shell commands, wall time | 97.45 ms | 98.88 ms |
| Statistics over 20,000 jobs, wall time | 463.81 ms | 460.99 ms |
| Same statistics, peak RSS | 6,188 KiB | 6,200 KiB |

Waiting on a worker lock removed polling delays on Unix. The short shell and history runs changed little. These local measurements exclude provider startup and model time.

### Choosing a smaller result

| 10 MiB simulated SSH output | v0.2.0 full | v0.3.0 full | v0.3.0 with `--capture 512` |
| --- | ---: | ---: | ---: |
| Request and response bytes | 10,486,350 | 10,486,236 | 3,021 |
| Local job bytes | 10,486,001 | 10,486,001 | 1,381 |
| CPU including relay | 72.91 ms | 72.75 ms | 88.67 ms |
| Peak RSS | 15,012 KiB | 15,012 KiB | 16,176 KiB |

The smaller result traded CPU and memory for a 99.97% reduction in application traffic. Each retained stream ended in the expected 512 bytes, and exit 23 survived. Use full capture when you need the complete output.

Listing only the last ten of 5,000 jobs reduced JSON output from 755,002 to 1,512 bytes. Peak RSS fell from 11,296 to 6,252 KiB relative to the old full listing. The new full listing used 11,352 KiB.

### Account preflight

In a separate Linux x64 comparison, `accounts.py` measured two development builds with identical synthetic inputs. Version 0.2.0 had no named accounts. The newer build reads the registry once for the serial validation pass, then rechecks each live job before dispatch.

| 256 offline plans | `cf66ec0` | `849bfb3` |
| --- | ---: | ---: |
| 11 aliases | 23.89 ms | 10.08 ms |
| 256 aliases | 252.60 ms | 10.70 ms |
