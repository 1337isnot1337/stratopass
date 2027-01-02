# StratoPass benchmarks

## Check a provider

```sh
python3 benchmarks/verify.py build/stratopass --provider codex -w my-codex
```

This submits ten small programs. It compares stdout and stderr as bytes and checks the exit status. Use `--limit 1` for a first probe or `--extended` to run 50 cases. Each attempt is a separate job. The extended set includes signal termination, control bytes and exit codes 254 and 255. Use `--provider local` without `-w` to check the harness on your machine. Direct execution uses no model turn per program. The benchmark records reported token counts separately from missing data.

To check bounded output with one remote job, select the piped Python case explicitly. The default and extended suites both skip it.

```sh
python3 benchmarks/verify.py build/stratopass --provider codex -w my-codex --case stdin-python --capture 8
```

The harness sends the source with `--python -` and passes four literal arguments. It expects exit 37 and the last eight bytes of each stream, with 17 bytes omitted from stdout and 7 from stderr. Substitute `--case stdin-script` for the shell check, which expects exit 23.

The harness passes `--capture` to `codex` and `ssh` and translates it to `--tail` for other remote adapters. Use `--capture 0` to check status and omitted-byte counts with empty logs. Local checks require omitting `--capture`.

### Measurements on 2026-12-31

In the [results CSV](https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/results.csv), a job marked `failed` can match if the test expects a nonzero exit. A mismatch means the job finished and the harness found a wrong exit status, different bytes, incorrect counts or unreadable logs. An unconfirmed attempt means the harness couldn't tell whether the program finished. Check the original session before retrying.

* On a separate Linux host over OpenSSH 10.6p2, all 50 cases matched (median 454 ms, commit `750d9ac`). The test included the CLI's own exit code. This exercised the SSH transport used by the default adapter. The host was outside Codex Cloud.
* On Codex Cloud through `codex-agent` with Codex CLI 0.180.0, all three probes matched (median 40.8 s, commit `c0e1438`). This earlier run checked the exit code in the result and both streams. The harness now also checks the CLI exit code. Three probes give limited evidence about reliability.
* On an initialized Gemini Antigravity remote session, the same three probes matched, including the CLI exit status (median 10.2 s, agy 1.6.7, commit `72b14cd`). Two earlier setup attempts stopped before submission, one at a workspace trust prompt and one on a partial terminal update. The latter led to a guard and a regression test. The measured run used a trusted directory and an existing session.

With named accounts at `cf66ec0`, all three completed Codex probes matched (median 41.36 s) and all three completed Gemini probes matched (median 8.32 s). Three other Gemini attempts stopped before dispatch. A fresh session lacked an ID, another job held the account lock, and a creation-time ID failed to reopen the workspace. Reopening the named conversation in the remote picker gave a usable UUID. Gemini ran each program directly after setup.

The [Linux x64 build](https://github.com/1337isnot1337/stratopass/actions/runs/53039289257) at `849bfb3` passed all ten Gemini cases (median 7.59 s) and both additional Codex cases (`argv` and `script`, 49.05 s and 40.98 s). The release changed only test fixtures and documentation after this build. The Codex provider did not report token totals. These samples exercise specific cases and cannot estimate general availability.

With plaintext programs at [`36f5570`](https://github.com/1337isnot1337/stratopass/actions/runs/53041105212), both Codex checks passed again. The argument test took 40.93 s and the shell script took 41.81 s.

The [build tagged v0.3.2](https://github.com/1337isnot1337/stratopass/actions/runs/53046184486) passed four live checks. That version never shipped. Both providers preserved all four literal arguments of a piped script, including the empty string and `$HOME`. The script saw EOF on stdin, wrote the expected bytes to each stream and exited 23. It took 47.77 seconds on Codex and 7.36 seconds on Gemini. Codex also passed the argument test and Gemini passed the binary test. Use `--case stdin-script` to repeat just the piped script.

On [the compact Codex build](https://github.com/1337isnot1337/stratopass/actions/runs/53048188050), all three Codex probes matched. They covered binary data, a script piped over stdin, and the same script with an eight-byte output limit. The last run kept the final eight bytes of stdout, reported 20 omitted bytes, preserved stderr and returned exit 23.

The first bounded Gemini probe ended unconfirmed after 172.68 seconds. The terminal reported a failed precondition and produced no receipt. We left that attempt in the results. The [v0.3.3 build](https://github.com/1337isnot1337/stratopass/actions/runs/53049057999) recognized that error in a simulated terminal. A separate live Gemini probe on this build returned the exact three-byte suffix and omitted-byte count in 7.78 seconds.

On `4b3c0f6`, Gemini matched `both-streams-2300` in 8.43 seconds. It kept the last 2,300 bytes of each stream, reported 772 bytes omitted from stdout and 260 from stderr, and returned exit 23.

The median covers `run` through completion, excluding subsequent log reads. These targets and suites differ. To reproduce a run, select the appropriate command below. Each sends real jobs.

```sh
python3 benchmarks/verify.py build/stratopass --provider ssh -w my-host --extended
python3 benchmarks/verify.py build/stratopass --provider codex-agent --case ascii --case binary --case nonzero
python3 benchmarks/verify.py build/stratopass --provider grok --case ascii --case binary --case nonzero
python3 benchmarks/verify.py build/stratopass --provider gemini -w SESSION_UUID --case ascii --case binary --case nonzero
python3 benchmarks/verify.py build/stratopass --provider gemini -w SESSION_UUID --case both-streams-2300 --capture 2300
```

### Version 0.2.0 checks

The live Codex Cloud checks on `ca74601` matched ASCII, binary output and a deliberate exit 23, including the CLI status and both streams. The median elapsed time was 48.2 seconds. A fourth probe passed a script and an argument containing the same 8,192-byte string. That attempt returned `unknown`. Checking the session showed that the wrapper failed before launching the program because the VM had no writable temporary directory.

After the fix, the same probe on `4940536` verified both compressed fields, the literal arguments, the two 8-byte binary tails, 8,189 omitted bytes on each stream and exit 23. The original failure remains in the results. All three standard probes also passed again on this release build (median 42.1 seconds). That makes four matches in four live Codex checks on the release build, and seven in eight across these two revisions. The samples are small. Claude attachment tests used a simulated CLI and terminal.

### Prompt size

Direct SSH sends no model request per program after workspace setup. The table shows visible `codex-agent` request tokens, with byte counts in parentheses where recorded. The offline comparison used `tiktoken` 0.14.0 with `o200k_base`, a fixed job ID, a 120-second timeout and a 512-byte tail.

| Request | v0.1.0 | v0.2.0 | `cf66ec0` | v0.3.1 | v0.3.3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shell hello | 440 (1,400 B) | 419 (1,298 B) | 405 (1,145 B) | 386 (1,139 B) | 391 (1,120 B) |
| `/bin/echo` without arguments | — | 401 | 383 | 377 (1,116 B) | 382 (1,097 B) |
| 100 one-byte arguments | 751 (2,066 B) | 435 (1,345 B) | 421 | 577 (1,516 B) | 582 (1,497 B) |
| 1 KiB repetitive script | 1,322 (2,818 B) | 556 (1,528 B) | 542 | 838 (2,288 B) | 848 (2,291 B) |
| Latency report script | 978 (2,282 B) | 752 (1,812 B) | 738 | 611 (1,796 B) | 621 (1,799 B) |

In v0.3.1, Codex can inspect the UTF-8 program and arguments directly. This costs fewer tokens for the latency report. Highly repetitive scripts and long lists of short arguments used fewer tokens in the older compressed format. Keep scripts short or use direct SSH for large inputs.

For hello, the visible request plus expected receipt fell from 506 tokens in v0.3.1 (386 + 120) to 458 in v0.3.3 (391 + 67). The compact receipt uses one SHA-256 digest covering the job ID, exit code, both streams and both omitted-byte counts. For two 4 KiB streams of deterministic random ASCII, the expected receipt costs 7,514 tokens at `--tail 4096`, 994 at `--tail 512`, 184 at `--tail 64` and 55 at `--tail 0`. Smaller tails discard earlier output. Reproduce those estimates with `prompt_size.py --extended` and the binary path.

`request_tokens` estimates the visible prompt. `receipt_tokens` estimates the expected reply, including the retained output. Neither count covers server instructions, tool traffic, reasoning or network framing. The live Codex jobs above returned no usable token totals, so billed usage remains unknown.

The first run may download the tokenizer vocabulary. These checks use a fake Codex executable and submit no jobs.

```sh
uv run --with tiktoken==0.14.0 python benchmarks/prompt_size.py build/stratopass
uv run --with tiktoken==0.14.0 python benchmarks/prompt_size.py build/stratopass --python-only
uv run --with tiktoken==0.14.0 python benchmarks/prompt_size.py build/stratopass --extended
uv run --with tiktoken==0.14.0 python benchmarks/prompt_matrix.py build/stratopass
```

Use `--python-only` to compare `print('hello')` three ways without running the eight output cases. Under `python_hello`, compare `python3_c` (the `python3 -c` baseline) with `python_file` (`--python FILE`) and `python_stdin` (`--python -`). The benchmark checks that the file and stdin produce identical requests after replacing the job ID. All three use the same expected output and a 512-byte tail. `--extended` includes this comparison when the binary supports `--python`.

Use `python3 benchmarks/codex_usage.py --cli codex THREAD_UUID` for provider-reported usage when available. Counters may cover several turns.

### Codex command logs

The [v0.3.9 release check](https://github.com/1337isnot1337/stratopass/actions/runs/53072029183/job/164343690608) fed a synthetic command log to each Linux x86-64 binary before a valid result. The program exited with code 23. Both versions preserved the result after a 6 MiB log. Only v0.3.9 preserved it after a 9 MiB log.

| Log | v0.3.8 memory | v0.3.9 memory | v0.3.8 wall time | v0.3.9 wall time |
| --- | ---: | ---: | ---: | ---: |
| 6 MiB | 14,564 KiB | 6,716 KiB | 148 ms | 120 ms |
| 9 MiB | 22,516 KiB | 6,680 KiB | 95 ms | 133 ms |

The 9 MiB timings cover different outcomes. Both versions rejected a line over 16 MiB. The [benchmark](https://github.com/1337isnot1337/stratopass/blob/v0.3.9/benchmarks/codex_noise.py) reports medians of three trials after a warmup. It samples the CLI’s memory high-water mark before the provider exits, so it misses later peaks. Wall time includes the local stand-in and excludes network and cloud startup.

The [v0.3.10 release check](https://github.com/1337isnot1337/stratopass/actions/runs/53082137752/job/164375944411) repeated the comparison against v0.3.9 with a third input containing escaped quotes and line breaks. Both versions returned the same binary output and exit code 23 in all three cases.

| Synthetic Codex log | v0.3.9 CPU time | v0.3.10 CPU time |
| --- | ---: | ---: |
| 6 MiB plain text | 104.7 ms | 78.0 ms |
| 9 MiB plain text | 122.9 ms | 81.3 ms |
| 6 MiB escaped build output | 138.7 ms | 115.5 ms |

Each value is the median of three runs after a warmup. CPU time covers StratoPass, the local stand-in for Codex and the test program on Linux x86-64. To reproduce it, run [codex_noise.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.10/benchmarks/codex_noise.py) with the two binaries in version order and append `--streaming`.

### Recovering a result after a disconnect

We closed the Gemini client after a real VM had printed the complete result, before StratoPass could read it. On [`c15c79d`](https://github.com/1337isnot1337/stratopass/commit/c15c79dd90aaebf7135597119d22ed98cdd47056), the job stayed unconfirmed until we imported the saved result. On v0.3.10, StratoPass recovered the last 4,500 bytes of each stream from the original terminal, reported 32 omitted bytes on stdout and 64 on stderr, and returned exit code 23. It opened one client and sent the command once.

This was one forced disconnect per build. The [offline test](https://github.com/1337isnot1337/stratopass/blob/v0.3.10/tests/gemini_disconnect.py) covers both a client exit and the loss of the entire terminal.

### Waiting for a shared account

The [v0.3.14 release check](https://github.com/1337isnot1337/stratopass/actions/runs/53092946279/job/164411464755) paused worker A while it waited for a local account slot, freed the slot, then sent an immediate command and started waiter B. Both builds used the same offline SSH stub on Linux x86-64.

| Build | Account listing while A waited | Immediate command | Dispatch order |
| --- | --- | --- | --- |
| v0.3.12 | Ready | Ran | Immediate command, B, A |
| v0.3.14 | Busy | Blocked | A, B |
| v0.3.14 with A interrupted | Busy before A exited | Blocked | B |

Run [slot_order.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.14/benchmarks/slot_order.py) with the v0.3.12 and v0.3.14 binaries in that order. The check measures which jobs start first when workers share a local registry and alias. It makes no network requests.

### Running a batch across two accounts

The [Linux x86-64 check](https://github.com/1337isnot1337/stratopass/actions/runs/53102348497/job/164439938775) ran eight commands with two workers. The first four commands used one account and the next four used another. Each command slept for 120 ms in an offline SSH fixture. Both versions allowed ten seconds to wait for an account.

| Median of three runs | v0.3.17 | v0.3.18 with `--one-per-account` |
| --- | ---: | ---: |
| Batch elapsed time | 927 ms | 532 ms |
| Time both accounts ran commands together | 120 ms | 481 ms |
| Sum of all jobs’ slot waits | 657 ms | 0 ms |

With `--one-per-account`, the second worker starts on the other account. [The benchmark](https://github.com/1337isnot1337/stratopass/blob/v0.3.18/benchmarks/batch_accounts.py) checks that jobs on each account run in file order and that results come back in the original order. These timings exclude network and provider startup.

### Reading a complete report in one command

The [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53172268149/job/164661060220) read the same 15,076 bytes from `/bin/cat` on every run. In v0.3.36 the caller used `run --brief` and then `result ID --require-complete`. In v0.3.37 it used `run --require-complete`. Both paths ran the program once and returned identical output.

| Median of 11 runs after warmup | v0.3.36 | v0.3.37 |
| --- | ---: | ---: |
| CLI invocations | 2 | 1 |
| Elapsed time | 5.40 ms | 3.58 ms |
| CPU time | 4.65 ms | 2.91 ms |

These figures cover the local CLI and program. Cloud startup and network time are excluded. Run `python3 -I benchmarks/strict_run.py V0336 CANDIDATE` on Linux to reproduce the comparison.

### Cancelling a Gemini wait

The [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53161676740/job/164625994311) issued `stratopass cancel` about 100 ms into the two-second gap between terminal reads. A local stand-in counted submissions without executing the command. The test measured how quickly the original CLI returned.

| Median of three runs after warmup | v0.3.35 | v0.3.36 |
| --- | ---: | ---: |
| Time from cancellation to CLI exit | 1903.58 ms | 3.23 ms |
| CPU for the whole fixture | 25.20 ms | 24.24 ms |

The test cancelled before submission, while sending Enter, during a read and between reads. Before submission both versions returned `cancelled`. In the other cases v0.3.36 reported `wait_cancelled` and kept the remote result `unknown`. A later matching receipt still supplied the program’s actual exit code. The delay covers local cancellation only. Run `python3 -I benchmarks/gemini_cancel.py V0335 CANDIDATE` on Linux to reproduce the checks.

### Finding successful jobs with incomplete output

A program can exit successfully even when its logs exceed the capture limit. In the [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53154763176/job/164604048693), 4,950 of 5,000 offline jobs succeeded. 30 of those successes dropped stdout or stderr bytes.

| Median of three runs after warmup | v0.3.34, `list --state done --brief` | v0.3.35, adding `--truncated` |
| --- | ---: | ---: |
| Output | 119,004 bytes | 924 bytes |
| Peak RSS | 6.89 MiB | 6.22 MiB |
| CPU | 56.24 ms | 51.60 ms |
| Elapsed | 56.43 ms | 51.82 ms |

Both commands read the same history. The filter selects rows before sorting and printing. The comparison checks every output byte and excludes the caller’s work to filter the original listing. CPU includes GNU time. Run `python3 -I benchmarks/history.py V0334 CANDIDATE --truncated` on Linux to reproduce it.

### Saving binary output to a new file

The [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53151329709/job/164593986433) saved 1 MiB of stdout from a completed job that also had 1 MiB of stderr. Both commands verified the same receipt and wrote identical files.

| Median of three runs after warmup | v0.3.33, `--require-complete` with redirection | v0.3.34, `--save-stdout` |
| --- | ---: | ---: |
| Peak RSS | 10.00 MiB | 8.52 MiB |
| CPU | 4.62 ms | 4.16 ms |
| Elapsed | 4.72 ms | 4.47 ms |

The baseline discarded stderr. The new command checked both streams in chunks and flushed the temporary file to disk before publishing it. CPU includes GNU time.

After a one-byte change to stderr, both commands refused the result. Redirection had already emptied the test destination. The new command left no output file. In a separate check with intact logs, it preserved an existing destination. Run `python3 -I benchmarks/replay_check.py V0333 CANDIDATE --save` on Linux to reproduce these checks.

### Selecting build inputs with Git

The [file list check](https://github.com/1337isnot1337/stratopass/actions/runs/53147070344/job/164580188726) previewed the same 49 build files twice. Repeating `--file` used 1,257 bytes of command arguments. The `--files0-from -` option used 16 argument bytes and read 914 bytes from Git on stdin. The file contents sent to a provider are the same either way.

The check also ran the project’s release packaging tests in a fresh directory using just the six selected files. Run `python3 -I benchmarks/file_list.py V0332 CANDIDATE` on Linux to repeat both checks with the local provider.

For 256 rows using the same files, StratoPass can reuse the last validated selection. Changing a path, the order of the paths or the list file makes it check the new selection.

| Planning 256 jobs | Batch and file list | Median CLI CPU |
| --- | ---: | ---: |
| v0.3.32, repeated `--file` | 388,243 B | 19.23 ms |
| v0.3.33, repeated `--file` | 388,243 B | 11.09 ms |
| v0.3.33, shared `--files0-from` | 27,941 B | 3.24 ms |

All three JSON plans matched. The byte counts exclude the files themselves. CPU figures are medians of three `batch --check` runs after a warmup. No jobs ran during planning.

### Comparing typical and long waits

The [Linux benchmark](https://github.com/1337isnot1337/stratopass/actions/runs/53147070344/job/164580188726) checked p50 and p95 across 5,000 simulated jobs on 13 accounts. With v0.3.32 the caller needed the individual timestamps from `list --json` to compute percentiles. Version 0.3.33 printed them with `stats --by-account --timings --json`. The benchmark sorted each account’s samples independently to check every result.

| Median of three runs | Full listing | Timing report |
| --- | ---: | ---: |
| Output | 1,679,957 B | 2,469 B |
| CLI and launcher CPU | 86.39 ms | 81.09 ms |
| Elapsed | 86.54 ms | 81.22 ms |
| Peak RSS | 8.14 MiB | 6.46 MiB |

The report printed 99.85% fewer bytes. Both commands read the same local job history. The listing measurement excludes parsing and calculating percentiles in the caller. Run `python3 -I benchmarks/history.py V0332 CANDIDATE --timings` to reproduce the comparison.

### Running Gemini with a CPU time limit

With a five-second soft CPU limit on each local process, a [simulated client](https://github.com/1337isnot1337/stratopass/actions/runs/53147070344/job/164580188726) started with 224 × 76 cells on v0.3.32 and 160 × 44 on v0.3.33. Both versions widened to 2048 columns for two full 44,000-byte streams.

The smaller view can add a redraw. With a folded paste and 4,096 bytes on each stream, v0.3.32 read the reply immediately. The new version widened the same terminal. Both verified every byte and returned exit code 23. This test measures terminal size. It cannot tell us how much CPU the live client saves. Run `python3 -I benchmarks/terminal_cost.py V0332 CANDIDATE --cpu-limit` to repeat it.

### Sending large results back over SSH

A [Linux benchmark](https://github.com/1337isnot1337/stratopass/actions/runs/53143879916/job/164570137171) ran the real `--capture 1048576` wrapper with a local SSH stand-in. It read the project’s 361,717 bytes of C++ source files on the stand-in and sent the bytes back. Two more runs used 1 MiB of pseudorandom bytes and 1 MiB of zeros to test the extremes. Both versions returned the exact bytes and exit code.

| Contents | Reply, v0.3.31 | Reply, v0.3.32 | Total, v0.3.31 | Total, v0.3.32 |
| --- | ---: | ---: | ---: | ---: |
| C++ sources | 482,557 | 161,826 | 483,903 | 163,317 |
| Pseudorandom | 1,398,369 | 1,398,369 | 1,399,715 | 1,399,860 |
| Zeros | 1,398,369 | 6,398 | 1,399,715 | 7,889 |

Counts are in bytes before SSH framing or compression. The total includes the command and the wrapper. For pseudorandom data, the reply size stayed the same and the wrapper added 145 bytes. Run `python3 -I benchmarks/input_transfer_cost.py V0331 CANDIDATE --output` to repeat the comparison.

### Checking saved output before replay

The [Linux benchmark](https://github.com/1337isnot1337/stratopass/actions/runs/53143879916/job/164570137171) collected a compact receipt with 1 MiB each of stdout and stderr. It then ran `result --require-complete` on intact files and checked every byte.

| Intact output | v0.3.31 | v0.3.32 |
| --- | ---: | ---: |
| CPU | 3.54 ms | 6.83 ms |
| Elapsed | 4.78 ms | 7.47 ms |
| Peak RSS | 6.05 MiB | 9.99 MiB |
| Job metadata | 185 B | 266 B |

CPU, elapsed time and peak RSS are medians of three runs after warmup. CPU includes GNU time. Both versions saved 4 files per job.

The check then shortened stdout, extended it, changed one byte of stderr or emptied stderr. Version 0.3.31 replayed all four altered results. Version 0.3.32 returned 125 in all four cases and printed only a diagnostic. Ordinary replay still shows the saved bytes. Run `python3 -I benchmarks/replay_check.py V0331 CANDIDATE` to repeat the check.

### Comparing 13 accounts in one pass

The [Linux benchmark](https://github.com/1337isnot1337/stratopass/actions/runs/53140301863/job/164558277428) used 5,000 synthetic jobs across 13 accounts. Version 0.3.30 ran `stats --account NAME --json` once per account. Version 0.3.31 ran `stats --by-account --json` once. Every account’s totals matched. The benchmark checked the combined totals separately.

| Median of three runs | Separate queries | Grouped query |
| --- | ---: | ---: |
| CPU | 842.7 ms | 67.2 ms |
| Elapsed | 856.7 ms | 67.4 ms |
| Bytes read | 23,906,376 | 1,838,952 |
| Output | 12,315 B | 6,543 B |

The grouped query used 92.0% less CPU. Timings include GNU time. Bytes read come from the Linux `rchar` counter and include cached reads. Run `python3 -I benchmarks/history.py V0330 CANDIDATE --accounts` to repeat the comparison.

### Rerunning the installer

The [Linux x86-64 check](https://github.com/1337isnot1337/stratopass/actions/runs/53140301863/job/164558277428) served the release through a local `curl` stand-in. The first install requested 638,707 bytes. When the manifest listed only archive hashes, reinstalling requested 638,253 bytes. With the executable digest in the manifest, reinstalling fetched 1,031 bytes and kept the existing binary. That saved 99.84% of the repeat download.

The byte counts exclude the installer script and HTTP headers. The [fixture](https://github.com/1337isnot1337/stratopass/blob/v0.3.31/benchmarks/install_download.py) checks the installed binary after each run.

### Running 16 jobs with the same input

When several batch jobs use the same files, StratoPass can reuse the bytes it compressed during the initial size check. It still builds a separate command for each job.

The [Linux benchmark](https://github.com/1337isnot1337/stratopass/actions/runs/53137610353/job/164549833219) ran 16 jobs in sequence. In the first batch each job received the same 30 [Python files](https://github.com/1337isnot1337/stratopass/tree/v0.3.30/benchmarks) (208,625 bytes) and compiled a different module. In the second each job read 720,469 bytes from stdin. A local Raft stand-in executed each command once. The benchmark checked every job ID, input digest, output and exit code.

| Median of three runs | v0.3.29 | v0.3.30 | Change |
| --- | ---: | ---: | ---: |
| Files, CLI CPU | 65 ms | 38 ms | -41.4% |
| Files, total CPU | 1,236 ms | 1,229 ms | -0.5% |
| Files, elapsed | 1,315 ms | 1,314 ms | under 0.1% |
| Stdin, CLI CPU | 1,572 ms | 141 ms | -91.1% |
| Stdin, total CPU | 2,286 ms | 818 ms | -64.2% |
| Stdin, elapsed | 2,337 ms | 893 ms | -61.8% |

In the [release run](https://github.com/1337isnot1337/stratopass/actions/runs/53138574088/job/164552957191), the file batch used 42% less CLI CPU but took longer, rising from 1.65 to 1.96 seconds. The stdin batch used 91% less CLI CPU and finished in 1.27 seconds, down from 3.49.

Total CPU includes the stand-in and the programs it launched. Elapsed time excludes network and cloud startup. Run `python3 -I benchmarks/completed_batch.py V0329 CANDIDATE` to reproduce the comparison.

A separate [preparation check](https://github.com/1337isnot1337/stratopass/blob/v0.3.30/benchmarks/command_limit.py) used the same 720,469 bytes as a script, stdin or a file. A busy account stopped all 16 rows after encoding and before dispatch. The table shows median CLI CPU time across three runs.

| Input | v0.3.29 | v0.3.30 |
| --- | ---: | ---: |
| `--python` | 1,523 ms | 130 ms |
| `--stdin` | 1,764 ms | 137 ms |
| `--file` | 1,535 ms | 137 ms |

### Finding unconfirmed Codex agent jobs across accounts

The [Linux benchmark](https://github.com/1337isnot1337/stratopass/actions/runs/53134831729/job/164541626019) looks for the ten newest unconfirmed Codex agent jobs across four accounts in a history of 5,000 synthetic jobs. In v0.3.28 the smallest query that included all ten returned 97 unconfirmed jobs. In v0.3.29, `stratopass list --provider codex-agent --state unknown --limit 10 --json` returns just those ten.

| Query | Jobs returned | Output |
| --- | ---: | ---: |
| Filter by state | 97 | 29,496 B |
| Filter by state and provider | 10 | 3,222 B |
| Same query with `--brief` | 10 | 270 B |

The provider filter cut JSON output by 89.1%. Both versions still scan the history. Run `python3 -I benchmarks/history.py V0328 CANDIDATE --provider` with the paths to both binaries.

### Checking the Dock limit

Dock has a 112 KiB limit on the encoded command. Using a local Dock stand-in, we sent the same 720,469 bytes of [test data](https://github.com/1337isnot1337/stratopass/blob/v0.3.29/benchmarks/command_limit.py) two ways. Version 0.3.28 blocked both uploads. With stronger compression, v0.3.29 fit the input into 103,057 bytes with `--stdin` and 103,896 bytes with `--file`. Each command ran once and returned the expected SHA-256 digest.

For a 128 KiB binary input that still exceeded the limit, the [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53134831729/job/164541626019) held the slot and allowed one second to acquire it. Version 0.3.28 waited 1,000 ms for the slot. Version 0.3.29 rejected the input in 10 ms before waiting. Neither command reached Dock. Run `python3 -I benchmarks/command_limit.py V0328 CANDIDATE --dock` to reproduce the slot check.

### Checking command size before waiting for an account

For a job with 12 [Python modules](https://github.com/1337isnot1337/stratopass/tree/v0.3.25/benchmarks) and a packaging script, `run --dry-run --json` predicted a 44,658-byte command. A two-row batch preview gave the same answer for both rows. We ran the job once on Gemini. The local terminal received exactly 44,658 bytes, and all 12 files in the 35,995-byte ZIP matched the originals.

The [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53132217277/job/164533624288) held a local account slot and gave each command one second to acquire it. A 128 KiB binary input exceeded the limit after encoding. In v0.3.27, `--dry-run` and `batch --check` accepted the command, and the live run waited until the slot timed out. In v0.3.28 both previews rejected it and the live run reported the size error before entering the queue.

| Provider | Encoded command | Time to rejection in v0.3.27 | Time to rejection in v0.3.28 |
| --- | ---: | ---: | ---: |
| Gemini | 176,242 B | 1,008 ms | 13 ms |
| Raft | 176,242 B | 1,005 ms | 13 ms |

These timings include the one-second wait where applicable. Neither command reached a provider. Run `python3 -I benchmarks/command_limit.py V0327 CANDIDATE --preview` with the paths to both binaries.

### Laptop CPU while a large script runs on Gemini

A Gemini VM compiled 30 Python modules from [StratoPass v0.3.25](https://github.com/1337isnot1337/stratopass/tree/v0.3.25), waited 7.5 seconds and returned the SHA-256 digest of the script. The same 221,999-byte script produced a 103,495-byte command in both builds. All six digests matched.

With `--tail 512`, v0.3.26 opened a 1,760 × 80 terminal and v0.3.27 opened a 160 × 44 terminal. The local agy process used 89% less CPU per second during the wait.

| Linux laptop, median of three jobs per build | v0.3.26 | v0.3.27 |
| --- | ---: | ---: |
| Client CPU per second of waiting | 234.2 ms | 25.3 ms |
| Peak sampled client RSS | 411 MiB | 362 MiB |
| Elapsed time excluding the queue | 16.75 s | 15.36 s |

We sampled the client’s CPU counters between the first and last terminal reads in the first 7.4 seconds after submission. The samples cover about six seconds per job. They exclude the CLI and tmux. Provider load affects elapsed time.

A separate VM job compiled and zipped 12 Python modules. With `--tail 44000`, StratoPass widened the terminal to read the 35,995-byte ZIP. Both versions replayed that saved result. All 12 files matched the originals byte for byte.

The [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53129313681/job/164524582923) used a local stand-in to check the paste length, all arguments, both streams and the exit code. The table counts rows times columns. The terminal can expand for a large reply.

| Output limit per stream | Initial cells in v0.3.26 | Initial cells in v0.3.27 | Final cells in v0.3.27 |
| --- | ---: | ---: | ---: |
| 512 bytes | 138,240 | 7,040 | 7,040 |
| 4,096 bytes | 138,240 | 17,024 | 17,024 |
| 44,000 bytes | 138,240 | 17,024 | 296,960 |
| 1 MiB | 327,680 | 327,680 | 327,680 |

```sh
python3 -I benchmarks/terminal_cost.py /path/to/v0.3.26/stratopass /path/to/v0.3.27/stratopass --pastes
```

### Fitting larger commands into a terminal

Gemini and Raft require an encoded command under 128 KiB. If fast compression misses that limit, v0.3.26 tries stronger compression locally before sending anything.

We packed 44 Python modules from [v0.3.25](https://github.com/1337isnot1337/stratopass/tree/v0.3.25) into a 319,815-byte script. StratoPass v0.3.25 rejected the script before dispatch. The v0.3.26 candidate sent it to a Gemini VM in one job. The VM compiled every module and returned the SHA-256 digest of the script. It matched the local copy.

The [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53126157369/job/164514910230) used a 720,469-byte Python test matrix, first as a script and then as stdin. StratoPass v0.3.25 blocked all four commands. With v0.3.26, each ran once and returned the SHA-256 digest of the original input. A short script took the same number of bytes on both versions.

| Transport | Matrix as script | Matrix as stdin | Short script |
| --- | ---: | ---: | ---: |
| Gemini | 103,377 B | 103,232 B | 1,247 B |
| Raft | 103,377 B | 103,232 B | 1,247 B |

The table counts command bytes before terminal framing. Local stand-ins ran the shell commands. Data that compresses poorly can still exceed the limit.

```sh
python3 -I benchmarks/command_limit.py /path/to/v0.3.25/stratopass /path/to/v0.3.26/stratopass
```

### Sending files, scripts and stdin over SSH

With `--capture`, StratoPass v0.3.25 sends scripts and input data after the Python wrapper. The VM checks each length and rejects trailing bytes before starting the program. In v0.3.24, the wrapper contained Base64 copies of scripts and most stdin data.

The [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53123096309/job/164504576431) used a local SSH stand-in. Byte counts include the remote command, stdin and both response streams before SSH framing, encryption or compression.

| Input | v0.3.24 | v0.3.25 | Reduction |
| --- | ---: | ---: | ---: |
| C++ sources in one file | 160,395 B | 121,012 B | 24.6% |
| Generated Python script | 411,073 B | 308,874 B | 24.9% |
| Python script with separate stdin | 673,493 B | 571,292 B | 15.2% |
| 32 KiB of random data | 45,804 B | 34,875 B | 23.9% |
| 1 MiB of random data | 1,050,685 B | 1,050,685 B | 0% |
| 1 MiB, half random and half repeating | 708,152 B | 531,644 B | 24.9% |
| 1 MiB of repeating bytes | 13,079 B | 10,339 B | 20.9% |

The source file held 352,179 bytes from this project. The generated script contained a 256 KiB lookup table. In the third case it also read 256 KiB from stdin. Each run checked the digest and size of the data the program read, both output streams and exit 23. All three runs after warmup had identical byte counts.

```sh
python3 -I benchmarks/input_transfer_cost.py /path/to/v0.3.24/stratopass /path/to/v0.3.25/stratopass --framed
```

### Reporting a batch of 128 jobs

The [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53120033199/job/164495778834) ran 64 local commands and 64 commands through a local SSH stand-in. The SSH commands split evenly between the `ssh` and `codex` providers. Each job printed to both streams and exited with 0, 7, 23 or 125.

| Command | Report | Elapsed | CPU | Write calls | Logical bytes written |
| --- | ---: | ---: | ---: | ---: | ---: |
| v0.3.23 `batch --json` | 29,522 B | 429.5 ms | 227.0 ms | 898 | 110,306 B |
| v0.3.24 `batch --json` | 29,522 B | 309.4 ms | 223.7 ms | 770 | 87,330 B |
| v0.3.24 `batch --brief` | 3,216 B | 355.8 ms | 223.9 ms | 769 | 61,024 B |

Each value is the median of three runs with one worker and fresh job storage. Linux write counters include the CLI, its child processes and the report sent to stdout. They measure logical writes, including pipes. The test makes no network requests.

For these direct commands, v0.3.24 saves the first active job record before launch and skips the queue record. That applies to both output formats. The check matched every reported job ID to the saved state, verified both log files and checked that the first failing row set the exit code.

```sh
python3 benchmarks/many.py /path/to/v0.3.23/stratopass /path/to/v0.3.24/stratopass --batch
```

### Keeping build logs out of the terminal

The [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53117439779/job/164487411732) ran a local Python program that wrote 512 KiB each to stdout and stderr. The table counts the bytes the CLI sent to the terminal, including newlines.

| Command | Exit 0 | Exit 23 | Exit 125 |
| --- | ---: | ---: | ---: |
| v0.3.22 `run` | 1,048,576 B | 1,048,576 B | 1,048,576 B |
| v0.3.22 `run --json` | 216 B | 252 B | 253 B |
| v0.3.23 `run --brief` | 24 B | 27 B | 28 B |

All nine jobs replayed both streams byte for byte with `result ID --require-complete`. Exit 125 came from the program, so the summary ended in `failed` and `125`. An unconfirmed job would show `unknown` and a dash.

`--brief` saves terminal output for noisy commands. A silent command prints more with this flag. It leaves log storage and provider traffic unchanged.

```sh
python3 benchmarks/run_brief.py /path/to/v0.3.22/stratopass /path/to/v0.3.23/stratopass
```

### Waking the next job in the queue

The [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53117439779/job/164487411732) put a job behind another waiter on the same account. It measured the time from the earlier waiter leaving the queue until a local SSH stand-in returned a verified result. The earlier waiter left at five different points in the 250 ms polling interval.

| Median across five handoffs | v0.3.22 | v0.3.23 |
| --- | ---: | ---: |
| Release to result | 128.3 ms | 3.6 ms |
| CPU for the whole command | 5.4 ms | 5.4 ms |

The test also opened and closed the file while the first waiter still held its lock. That left the second job in line. Both versions ran it once after the lock was released. This measures local scheduling delay, excluding time spent waiting for other jobs and cloud execution.

```sh
python3 benchmarks/slot_handoff.py /path/to/v0.3.22/stratopass /path/to/v0.3.23/stratopass --ticket
```

### Finding unconfirmed jobs on one account

The [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53114610866/job/164478039009) found the ten newest jobs in state `unknown` for one account. It used a synthetic history of 5,000 jobs on ten accounts with 12 matching records.

| Command | Standard output | Elapsed | CPU | Peak RSS |
| --- | ---: | ---: | ---: | ---: |
| v0.3.21, JSON before filtering | 1,267,196 B | 106.2 ms | 106.0 ms | 13.3 MiB |
| v0.3.22, filtered JSON | 3,022 B | 76.7 ms | 76.5 ms | 6.2 MiB |
| v0.3.22, filtered `--brief` | 270 B | 75.7 ms | 75.5 ms | 6.2 MiB |

The earlier CLI was given the exact cutoff, `--limit 3803`, needed to include the tenth match. Its timing excludes the extra work of filtering that JSON. The new CLI used `list --account build-3 --state unknown --limit 10`. Filtered JSON kept every field on those ten records. The compact listing kept only IDs, states and exit placeholders. All three commands read the local job metadata.

Run [history.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.22/benchmarks/history.py) on Linux with the older binary first, the newer binary second and `--filter`. Times and peak RSS are medians of three trials after warmup. CPU and elapsed times include the GNU time launcher. Output counts measure the bytes a caller receives.

### Storing completed jobs

The [same Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53114610866/job/164478039009) collected 64 offline results, including 16 nonzero exits with truncated output. Each version read the other’s history. The test verified both output streams and the dropped-byte counts on every job.

| Version | Files | Disk space | Time to collect 64 results |
| --- | ---: | ---: | ---: |
| v0.3.21 | 320 | 1,088 KiB | 275.7 ms |
| v0.3.22 | 256 | 832 KiB | 267.7 ms |

StratoPass now stores both byte counts in the job record, saving one file per result. [storage.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.22/benchmarks/storage.py) reports medians of three runs after warmup. Disk space includes the blocks allocated to the files and job directories. Allocation varies by filesystem. Collection time includes CLI startup for each job.

### Planning a batch with shared files

The [Linux run](https://github.com/1337isnot1337/stratopass/actions/runs/53114610866/job/164478039009) planned 256 commands with the same 16 local files. Each row’s files and headers totaled 1 MiB. Both versions read each file once. In v0.3.22, the dry run counts the bytes in each row without copying the contents into a separate request.

| Version | Elapsed | CPU |
| --- | ---: | ---: |
| v0.3.21 | 288.18 ms | 288.09 ms |
| v0.3.22 | 8.99 ms | 8.90 ms |

Both CLIs returned the same 36,246-byte JSON plan. No jobs ran. [batch_scripts.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.22/benchmarks/batch_scripts.py) takes the older binary, the newer binary and `--files`. Times are medians of three runs after warmup.

### Compiling a local file

The [Linux comparison](https://github.com/1337isnot1337/stratopass/actions/runs/53111078795/job/164467844545) built the same 186-byte C++ file using the [v0.3.20 Python wrapper](https://github.com/1337isnot1337/stratopass/blob/v0.3.20/docs/reference.md#compile-and-run-a-single-file) and the [v0.3.21 command](https://github.com/1337isnot1337/stratopass/blob/v0.3.21/docs/reference.md#compile-and-run-a-single-file). Both passed one argument containing a space, preserved stdout and stderr, returned exit 23 and removed their temporary build directory.

| Command | Shell input | SSH request | Elapsed | CPU |
| --- | ---: | ---: | ---: | ---: |
| v0.3.20, `--stdin` and `--python` | 374 B | 1,840 B | 82.5 ms | 81.3 ms |
| v0.3.21, `--file` | 131 B | 1,800 B | 77.5 ms | 73.9 ms |

Shell input includes the full example, including the final newline. The SSH request counts the remote command and stdin before transport framing or compression. Both replies contained 20 bytes. These byte counts do not measure model tokens or billed usage.

[Run file_command.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.21/benchmarks/file_command.py) with the older binary first. It alternates the two builds, discards a warmup and reports medians over three runs. Times include the local SSH stand-in, compiler and program. They exclude network latency and cloud startup.

### Counting jobs waiting for a slot

In the [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53108852313/job/164460033211), two jobs waited for one busy account. StratoPass v0.3.19 used `accounts --json` followed by `health --account edge --json` to count them. In v0.3.20 the account listing itself reported `slot_waiters`.

| How the count was read | Median elapsed | Median CPU |
| --- | ---: | ---: |
| v0.3.19, accounts and health | 37.6 ms | 37.5 ms |
| v0.3.20, accounts | 1.3 ms | 1.2 ms |

The fixture contains 5,000 older jobs and no quota command. Only `health` reads that history. It also reports job ages and can include jobs still checking quota. The two counts agree here because both workers were waiting for the lock. Run [accounts.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.20/benchmarks/accounts.py) with `--queue-fixture` and the two builds in version order. The benchmark alternates the order over three timed rounds after warmup.

### Waiting for an account or a Gemini result

StratoPass v0.3.16 can wake up when a busy Linux account becomes available or when Gemini reports that it’s idle. It still checks the account lock, quota and job receipt. Timed checks cover missed notifications.

| Delay on Linux | v0.3.15 | v0.3.16 |
| --- | ---: | ---: |
| Account released to result, CI | 129 ms | 4 ms |
| Account released to result, laptop | 128 ms | 7 ms |
| Gemini reply ready to result, CI | 2,014 ms | 263 ms |
| Gemini reply ready to result, laptop | 2,017 ms | 267 ms |

To reproduce the [CI measurements](https://github.com/1337isnot1337/stratopass/actions/runs/53097587413/job/164424556410), pass the v0.3.15 and v0.3.16 binaries in that order to each script.

- [slot_handoff.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.16/benchmarks/slot_handoff.py) releases the account at five points in a 250 ms wait and reports the median. It simulates the quota check and SSH command.
- [terminal_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.16/benchmarks/terminal_cost.py) with `--wake` makes a simulated reply available just as a two-second wait begins. This case shows the effect of catching a reply early in that interval.

In one live run per version, a test hook spotted the job’s reply in the terminal 1,793 ms before v0.3.15 read it and 89 ms before v0.3.16 read it. Both runs returned the expected 400 bytes from each stream, omitted byte counts and exit code 23. The hook adds overhead. These timings measure collection delay only.

### Redrawing a long Gemini reply

With a limit of 44,000 bytes per stream, [the same command](https://github.com/1337isnot1337/stratopass/actions/runs/53108852313/job/164460033211) started in a 224 × 76 terminal on both versions. When the reply scrolled off the screen, StratoPass v0.3.20 used the visible end of the message to size the terminal for a single redraw.

| Stderr sent alongside 44,300 bytes of stdout | v0.3.19 columns | v0.3.20 columns |
| --- | ---: | ---: |
| Empty | 2048 | 1152 |
| 375 bytes | 2048 | 1152 |
| 44,500 bytes | 2048 | 2048 |

The redrawn terminal has 80 rows. [terminal_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.20/benchmarks/terminal_cost.py) with both builds in version order and `--redraw` checks the retained bytes, omission counts and exit status in each case.

On a live workspace we sent 44,032 bytes to stdout and left stderr empty. Two runs per version returned the last 44,000 bytes intact, reported 32 omitted bytes and returned exit code 23. A third v0.3.19 run produced conflicting receipts. StratoPass marked it `unknown` and we left it out of the timing comparison.

On the four verified runs, local Gemini client CPU time during redraw was 180 and 130 ms on v0.3.19, then 50 and 70 ms on v0.3.20. We measured from the last capture before resizing to the first complete reply. These samples cover only the redraw and are too few to estimate reliability.

### Gemini startup and long scripts

After five loading screens, a simulated client reported that the workspace was ready. In the [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53106451239/job/164453083384), the time from that notification to the Bash keypress fell from 818 ms to 270 ms. This interval excludes cloud startup.

The terminal can now reuse the space occupied by a verified command as its reply arrives.

| Initial terminal, columns × rows | v0.3.18 | v0.3.19 |
| --- | ---: | ---: |
| Short command, 4,500-byte limit per stream | 160 × 56 | 160 × 44 |
| Long command, 1,750-byte limit per stream | 320 × 80 | 256 × 76 |
| Long command, 44,500-byte limit per stream | 448 × 76 | 256 × 76 |

[terminal_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.19/benchmarks/terminal_cost.py) checks the command arguments, both output streams and the exit code. Pass the two binaries in version order and run it once with `--startup` and once with `--reuse`. A full reply that needs a redraw keeps the same final dimensions.

On a live Gemini workspace, we ran the same 12,584-byte command three times per version, v0.3.18 first. While the script slept, the local Gemini client used a median of 55.2 ms of CPU per second on v0.3.18 and 48.4 ms on v0.3.19. Median time for the whole job increased from 17.13 to 18.03 seconds. All six runs returned the expected binary output, omitted byte counts and exit code 23. We ran the two versions in sequence, so changes in workspace load may have affected these timings.

### Gemini title updates

The Gemini CLI runs a shell command each time it updates the terminal title. StratoPass reads that title to check which session is active and whether the user has input queued. Starting with v0.3.15, StratoPass handles these updates itself. Python 3 runs on the VM.

| Time per update | v0.3.14 | v0.3.15 |
| --- | ---: | ---: |
| CPU on the Linux CI runner | 18.64 ms | 2.18 ms |
| Elapsed on the Linux CI runner | 18.85 ms | 2.29 ms |
| CPU on a Linux laptop | 22.19 ms | 2.69 ms |
| Elapsed on the laptop | 24.35 ms | 4.22 ms |

The [CI run](https://github.com/1337isnot1337/stratopass/actions/runs/53095336267/job/164418055495) and laptop used the same offline test. Run [title_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.15/benchmarks/title_cost.py) with the v0.3.14 and v0.3.15 binaries in that order. After one warmup, the test alternates idle and queued input. Each figure is the median of five groups of eight updates, including the shell and the title command.

In two separate live checks, the same VM workload triggered 11 updates on v0.3.14 and 10 on v0.3.15. Both jobs took about 15 seconds. Both returned the expected 400 bytes from each stream, the omitted byte counts and exit code 23.

### CPU use while a Gemini command runs

With agy 1.6.7 or later, v0.3.17 starts ordinary jobs in a smaller terminal. Keeping fewer cells on screen reduces the work the local client does while the VM runs a command. If the reply is too large, StratoPass can widen that same terminal once. It checks the visible part of the reply against the full result before accepting it.

| Linux laptop, four live jobs per build | v0.3.16 | v0.3.17 |
| --- | ---: | ---: |
| Median local client CPU time per second of waiting | 48.6 ms | 26.0 ms |
| Median elapsed time per job | 14.47 s | 14.58 s |
| Median peak resident memory sampled per job | 357 MiB | 359 MiB |

Each program waited eight seconds on the VM. We sampled the local Gemini client’s CPU counters during the first 7.5 seconds after submission, before it could receive a result. This excludes startup, helpers and result processing. A test wrapper added overhead. Memory samples can miss peaks.

All jobs used `--tail 4500`. Two per build returned 512 bytes per stream. Two filled both streams and dropped 32 bytes from stdout and 64 from stderr. All eight returned the expected bytes and exit code 23. Only the two full replies on v0.3.17 needed a redraw.

To reproduce the [offline size check](https://github.com/1337isnot1337/stratopass/actions/runs/53099714980/job/164432453663), run [terminal_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.17/benchmarks/terminal_cost.py) with the v0.3.16 and v0.3.17 binaries in that order, followed by `--ordinary`. With output limits of 4,096 and 4,500 bytes per stream, the initial terminal shrank from 256 × 80 to 160 × 56 cells. Both builds used 256 × 80 cells for two full streams.

### Gemini terminal size

The same release check ran [terminal_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.14/benchmarks/terminal_cost.py) with `--compact` and a simulated terminal. Both Linux builds sent commands of the same length and returned identical output. The table counts character cells in the initial terminal. It measures screen size only.

| Output limit per stream | Bytes returned per stream | v0.3.12 | v0.3.14 |
| --- | ---: | ---: | ---: |
| 7 | 7 | 20,480 | 6,400 |
| 512 | 512 | 20,480 | 7,040 |
| 4,096 | 4,096 | 20,480 | 20,480 |
| 4,500 | 4,500 | 20,480 | 20,480 |
| 44,500 | 7 | 40,960 | 19,456 |
| 44,500 | 44,500 | 40,960 | 19,456 |

For the last case both builds widened the same terminal once to 163,840 cells and returned every byte. With a 1 MiB output limit, both started at the maximum size of 327,680 cells.

### Gemini command and reply bytes

The [v0.3.12 release check](https://github.com/1337isnot1337/stratopass/actions/runs/53088944761/job/164397980062) ran the same command through both Linux x86-64 builds with a simulated terminal. Each total includes the command sent to the VM and its JSON reply. It excludes terminal formatting and network overhead. Both builds returned the same retained bytes, omitted-byte counts and exit code.

| Output | Bytes per stream requested | v0.3.11 total | v0.3.12 total |
| --- | ---: | ---: | ---: |
| Build log at the default limit | 4,096 | 7,111 | 7,111 |
| Three bytes on stdout | 44,500 | 1,636 | 1,802 |
| CLI reference | 44,500 | 50,700 | 22,755 |
| Repetitive build log on both streams | 44,500 | 120,312 | 6,692 |
| Binary stdout and a repetitive log on stderr | 44,500 | 120,309 | 63,916 |
| Incompressible binary output | 44,500 | 120,306 | 120,472 |

The log is synthetic. In a separate replay of the 64 passing test lines from [Linux CI](https://github.com/1337isnot1337/stratopass/actions/runs/53085413327/job/164384539596), the total fell from 7,764 to 3,379 bytes. Short or incompressible replies cost 166 extra command bytes at the larger limit. Run [terminal_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.12/benchmarks/terminal_cost.py) with the two binaries in version order and append `--receipts` to reproduce the table.

### Large output limits and short replies

With agy 1.6.7 or later, StratoPass can start a command in a smaller terminal and widen it only if the reply gets cut off.

The [v0.3.11 release check](https://github.com/1337isnot1337/stratopass/actions/runs/53086132573/job/164388751477) compared the same commands and output limits on Linux x86-64 with a simulated terminal. Each run requested 44,500 bytes per stream and used 80 rows.

| Command sent | Reply | v0.3.10 columns | v0.3.11 at launch | v0.3.11 after reply |
| --- | --- | ---: | ---: | ---: |
| 1,367 bytes | Fits on screen | 2,048 | 512 | 512 |
| 12,996 bytes | Clipped at 512 columns | 4,096 | 512 | 2,304 |

Column counts describe screen size only. Run [terminal_cost.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.11/benchmarks/terminal_cost.py) with both binaries in version order and append `--viewport` to reproduce the comparison.

In a separate live VM check, StratoPass sent one command, widened the original terminal once and verified the last 44,500 bytes of both stdout and stderr. It reported 32 omitted bytes on stdout, 64 on stderr and exit code 23. The [tmux tests](https://github.com/1337isnot1337/stratopass/blob/v0.3.11/tests/gemini_disconnect.py) also check that a changed session or conflicting reply leaves the job unconfirmed.

### Listing 5,000 jobs

StratoPass v0.3.19 formats each job before sorting. The [Linux check](https://github.com/1337isnot1337/stratopass/actions/runs/53106451239/job/164453083384) compared the full text and JSON listings byte for byte using 5,000 simulated remote jobs with account names, timestamps and output limits.

| Command | v0.3.18 peak RSS | Elapsed | v0.3.19 peak RSS | Elapsed |
| --- | ---: | ---: | ---: | ---: |
| `list` | 10.5 MiB | 92 ms | 6.8 MiB | 81 ms |
| `list --json` | 15.3 MiB | 109 ms | 8.1 MiB | 90 ms |

Each value is the median of three runs after warmup. For a short list, `list --limit 10 --json` returned 3,322 bytes out of 1,660,002. It still inspects all jobs. Run [history.py](https://github.com/1337isnot1337/stratopass/blob/v0.3.19/benchmarks/history.py) with both binaries in version order and `--remote`. The fixture runs offline.

### Account checks and result collection

The [v0.3.8 candidate run](https://github.com/1337isnot1337/stratopass/actions/runs/53064944859/job/164320899967) compared Linux x86-64 binaries with offline providers. The runner made no cloud submissions.

| Workload | Earlier release | v0.3.8 |
| --- | ---: | ---: |
| Plan 256 Codex jobs using one 1 MiB script | 1,104 ms (v0.3.1) | 3.71 ms |
| Collect 1 MiB each of stdout and stderr | 70.4 ms (v0.3.7) | 55.3 ms |
| Read a receipt alongside 16 MiB of CLI diagnostics | Unconfirmed (v0.3.7) | Verified exit 23 |
| Median CLI peak memory on that diagnostic test | 22,776 KiB (v0.3.7) | 6,572 KiB |

The table uses medians of three measured runs after warmup. Planning excludes VM startup and execution. The large receipt test checked every output byte. Its peak RSS, including the stand-in, was 33,196 KiB on both versions. The diagnostic test sampled the CLI separately. Truncating the actual result stream still leaves the job unconfirmed.

In eight runs with 256 configured accounts and one caller, `accounts --brief` printed 83,537 bytes in total. `accounts --ready` printed 29,455 bytes for the same snapshots. It prints only ready accounts. With four callers listing 11 accounts at once, v0.3.7 flagged 45 free rows as busy across eight runs with compact quota data. The candidate flagged none. These counts depend on timing and the mix of available accounts.

The [failure replay](https://github.com/1337isnot1337/stratopass/blob/v0.3.8/benchmarks/failure_replay.py) checks 41 synthetic jobs, including a program that returns 125 and two lost terminal acknowledgements. One lost acknowledgement follows execution and the other precedes it. Both outcomes must stay unconfirmed, with no second submission.

### Local overhead

[Runner results](https://github.com/1337isnot1337/stratopass/actions/runs/53032900124) compare the two Linux x64 binaries on the same machine. Each median covers three measured samples after warmup. Batch runs are serial. These checks measure CLI overhead, excluding network time and VM startup.

| Workload | v0.1.0 wall | v0.2.0 wall | v0.1.0 CPU | v0.2.0 CPU |
| --- | ---: | ---: | ---: | ---: |
| One local command | 3.14 ms | 3.22 ms | 2.13 ms | 2.18 ms |
| Plan 32 commands | 842.40 ms | 1.42 ms | 41.86 ms | 1.39 ms |
| Run 8 commands | 459.11 ms | 20.63 ms | 37.72 ms | 7.82 ms |

Summarizing 5,000 synthetic jobs used 6,384 KiB peak RSS on v0.2.0 and 10,832 KiB on v0.1.0. The launcher limited memory measurements on the smaller workloads. See the [measurement method](https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/RESOURCES.md).

### Historical compressed probe (v0.2.0)

This optional check makes one real Codex agent request. It intentionally exits 23. Run in an empty directory with StratoPass v0.2.0 on PATH and an authorized cloud account.

```sh
python3 - <<'PY'
from pathlib import Path
import json
import subprocess
import tempfile

value = "abcdefgh" * 1024
with tempfile.TemporaryDirectory() as directory:
    script = Path(directory) / "test.sh"
    script.write_text("s=" + value + "\n" + r'''[ "$#" -eq 4 ] && [ "$1" = "$s" ] && [ -z "$2" ] && [ "$3" = 'a b' ] && [ -z "$4" ] || exit 79
printf '%sOUT\000\377' "$1"
printf '%sERR\200\000' "$s" >&2
exit 23
''')
    result = subprocess.run(["stratopass", "run", "--provider", "codex-agent", "--json",
                             "--timeout", "180", "--tail", "8", "--script", script,
                             "--", value, "", "a b", ""], capture_output=True)
job = json.loads(result.stdout)
assert result.returncode == job["exit"] == 23 and job["state"] == "failed", job
assert job["stdout_dropped"] == job["stderr_dropped"] == 8189
logs = subprocess.run(["stratopass", "logs", job["id"]], capture_output=True, check=True)
assert logs.stdout == b"fghOUT\x00\xff" and logs.stderr == b"fghERR\x80\x00"
print("Matched status, retained bytes and dropped counts")
PY
```
