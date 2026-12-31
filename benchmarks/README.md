# StratoPass benchmarks

## Check a provider

```sh
python3 benchmarks/verify.py build/stratopass --provider codex -w my-codex
```

This submits ten small programs. It compares stdout and stderr as bytes and checks the exit status. Use `--limit 1` for a first probe or `--extended` to run 50 cases. Each attempt is a separate job. The extended set includes signal termination, control bytes and exit codes 254 and 255. Use `--provider local` without `-w` to check the harness on your machine. Direct execution uses no model turn per program. The benchmark records reported token counts separately from missing data.

### Measurements on 2026-12-31

[Individual results](https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/results.csv) cover one pass per target. A match requires the expected exit status and byte-for-byte stdout and stderr. A test that expects a nonzero exit can pass with a job state of `failed`.

* On a separate Linux host over OpenSSH 10.6p2, all 50 cases matched (median 454 ms, commit `750d9ac`). The test included the CLI's own exit code. This exercised the SSH transport used by the default adapter. The host was outside Codex Cloud.
* On Codex Cloud through `codex-agent` with Codex CLI 0.180.0, all three probes matched (median 40.8 s, commit `c0e1438`). This earlier run checked the exit code in the result and both streams. The harness now also checks the CLI exit code. Three probes give limited evidence about reliability.
* On an initialized Gemini Antigravity remote session, the same three probes matched, including the CLI exit status (median 10.2 s, agy 1.6.7, commit `72b14cd`). Two earlier setup attempts stopped before submission, one at a workspace trust prompt and one on a partial terminal update. The latter led to a guard and a regression test. The measured run used a trusted directory and an existing session.

The median covers `run` through completion, excluding subsequent log reads. These targets and suites differ. To reproduce a run, select the appropriate command below. Each sends real jobs.

```sh
python3 benchmarks/verify.py build/stratopass --provider ssh -w my-host --extended
python3 benchmarks/verify.py build/stratopass --provider codex-agent --case ascii --case binary --case nonzero
python3 benchmarks/verify.py build/stratopass --provider gemini -w SESSION_UUID --case ascii --case binary --case nonzero
```

### Token measurements

SSH sends commands directly. It needs no model request from StratoPass once the workspace is ready. For the optional Codex agent path, the fixed `hello` example went from 677 request tokens at `0fdc0e4` to 440 at `750d9ac` (35% smaller). The expected JSON response adds 120 tokens. The measurement uses `o200k_base`, a fixed job ID, a 120-second deadline and a 512-byte tail. To count tokens locally, run

```sh
uv run --with tiktoken==0.14.0 python benchmarks/prompt_size.py build/stratopass
```

The live Codex runs returned no usable token counters. Total usage and billing remain unknown. The sample counts omit server instructions, tools and reasoning. To check for provider-reported usage, run `python3 benchmarks/codex_usage.py --cli codex THREAD_UUID`. Counters may cover multiple turns in that thread.
