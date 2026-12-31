# CPU and memory benchmark

CI checks accuracy with `verify.py`. Run this offline benchmark from the repository root on a quiet Linux host with GNU time installed. Pass trusted binaries by absolute path. CI compares the Linux x86-64 build with the checksum-verified v0.1.0 release on the same runner.

```sh
python3 "$PWD/benchmarks/resources.py" "$PWD/build/stratopass"
```

Each command and batch trial uses fresh temporary state. Cases cover one local `/bin/true` job, a 32-job dry run and eight serial jobs. After one warmup per case and binary, three measured rounds alternate binary order.

Each JSON line gives one binary’s median wall and CPU times (ms) per case, from CLI launch through exit. Linux `wait4` counts user and system CPU, including reaped descendants.

`peak_rss_kib` is the highest single-process reading across samples. Near the bare `/bin/true` baseline (`control_peak_rss_kib`), inherited launcher memory can mask differences. Do not subtract the baseline or infer total process tree memory.

The separate `stats` test summarizes 5,000 synthetic completed jobs, checking the counts and total duration on every run. It reuses the same private fixture and alternates execution order. GNU time forks after startup so Python’s memory footprint does not set the minimum reported peak. The median wall time includes the launcher, and the maximum RSS covers the CLI process.
