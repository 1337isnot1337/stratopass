# Offline resource benchmarks

On pushes, CI compares the packaged Linux x86-64 candidate with the checksum-verified v0.2.0 release on the same runner. The scripts use temporary local state and contact no providers.

To reproduce the comparison, use a quiet Linux host with Python 3 and GNU time at `/usr/bin/time`. From the repository root, set `baseline` and `candidate` to the absolute paths of the two trusted executables, then run the scripts in order.

```sh
(
    set -e
    for suite in resources workloads bounded history
    do
        python3 "$PWD/benchmarks/$suite.py" "$baseline" "$candidate"
    done
)
```

## What CI checks

`resources.py` times one local `/bin/true`, a 32-job dry run and two serial batches. One batch runs `/bin/true` eight times. The other runs 32 shell commands with distinct binary logs and deliberate failures. The `stats` cases use two synthetic histories. One contains 5,000 successes. Half of the 20,000 jobs in the other are failures with diagnostics and token counts. A resource regression fails CI only when the increase exceeds both the relative and absolute thresholds in `GATES`.

`workloads.py` sums times for 24 serial shell commands and measures their status queries separately. It checks binary output, `logs` and `result` replay, and scripts of 1 KiB and 256 KiB. The detached `submit` and `wait` pair measures only end-to-end wall time because neither CLI accounts for the worker's CPU or memory. Only correctness failures stop this suite.

`bounded.py` uses a local SSH stand-in to relay 8 MiB of stdout and 2 MiB of stderr. Both binaries save full streams by default. On the candidate, `--capture 512` opts into a Python 3 wrapper that returns each stream's last 512 bytes and dropped-byte count. `--tail` alone leaves SSH output intact and cannot be combined with `--capture`. CI verifies the saved bytes and exit status. Capture must use less state storage than both defaults and transfer under 1% of the raw output size, including the request.

`history.py` verifies newest-first JSON output against 5,000 synthetic jobs. The candidate's `list --limit 10 --json` must return the ten newest records in under 1% of the baseline's full output bytes. It still scans the history.

`accounts.py` checks 256 offline plans against synthetic registries of 11 and 256 accounts. It verifies ordering and absence of job state, with no calls to SSH or a quota adapter. Pass two account-capable binaries to compare them side by side. Version 0.2.0 predates accounts.

## Reading the JSON

Each suite discards one warmup and varies execution order over three measured rounds. Times are medians in milliseconds from CLI launch through exit. Linux `wait4` includes user and system CPU from reaped descendants. The `stats` cases include the GNU time launcher in wall time and report CPU in 10 ms increments. Runner load and filesystem speed affect timings.

`peak_rss_kib` is the highest individual process reading across samples. Inherited launcher memory can mask differences near the `/bin/true` control. Do not subtract the control or infer total process tree memory.

State bytes count file contents, excluding fixtures and filesystem overhead. SSH timings include the local workload and relay. Wire bytes count the command, stdin and both output streams before SSH framing, encryption or compression. The simulation measures no network latency.
