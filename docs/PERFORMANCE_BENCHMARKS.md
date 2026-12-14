# Terminal engine benchmarks

All numbers below were **measured** on 2026-12-14 with `scripts/bench_terminal_engines.py`; nothing is
estimated. Re-run it on your machine before relying on them.

**Machine:** Intel Core i7-13620H (10 cores / 16 threads), Windows 11 build 26300, CPython 3.12.7,
`termora_engine` 0.1.0 release build, pywinpty 3.1.2.

## 1. PTY / process layer (both engines, identical workload)

Each session runs `cmd /d /c type <file> & echo DONE-n` and is read the way Termora reads it (one Python
reader thread per session). File: 4 000 lines, 252 000 bytes per session. Each case runs in a fresh
process; the median of 3 runs is shown. Every session of every case received the complete output.

| Sessions | Engine | Spawn / session | Last byte | EOF detected | Throughput | CPU (Termora process) | Peak memory | Peak threads |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | Python | 13.8 ms | 1.89 s | 1.94 s | 0.13 MB/s | 1.31 s | 23.7 MB | 9 |
| 1 | Rust | 13.6 ms | 0.12 s | 0.34 s | 2.02 MB/s | 0.22 s | 23.3 MB | 8 |
| 5 | Python | 12.0 ms | 1.78 s | 1.83 s | 0.68 MB/s | 1.80 s | 27.6 MB | 29 |
| 5 | Rust | 11.9 ms | 0.20 s | 0.45 s | 6.00 MB/s | 0.45 s | 26.4 MB | 24 |
| 10 | Python | 12.4 ms | 3.02 s | 3.03 s | 0.80 MB/s | 4.25 s | 32.8 MB | 54 |
| 10 | Rust | 13.2 ms | 0.28 s | 0.54 s | 8.60 MB/s | 0.47 s | 29.9 MB | 44 |
| 25 | Python | 16.0 ms | 5.12 s | 5.20 s | 1.17 MB/s | 16.19 s | 45.9 MB | 129 |
| 25 | Rust | 13.8 ms | 0.52 s | 0.78 s | 11.64 MB/s | 0.66 s | 40.1 MB | 104 |
| 50 | Python | 21.0 ms | 7.23 s | 7.30 s | 1.66 MB/s | 30.53 s | 68.2 MB | 254 |
| 50 | Rust | 14.4 ms | 0.93 s | 1.21 s | 12.98 MB/s | 1.44 s | 61.1 MB | 204 |

Columns: *Last byte* = until every session received its end marker; *EOF detected* = until every
session reported end of output (includes each engine's exit detection; for Rust this includes the
~0.2 s quiet period before the console is closed); *Throughput* = total bytes / last-byte time;
*CPU* and *memory* = the Termora-side process only (all its threads, native ones included).

### What these numbers do and do not show

* **Different console hosts.** pywinpty ships and uses its own `OpenConsole.exe`; the Rust engine uses
  the system `conhost` via portable-pty. Part of the difference may come from the console host, not
  from Python vs Rust. Host processes are separate and are not in the CPU/memory columns.
* **Python CPU** grows with busy sessions because pywinpty's `read()` loop polls; Termora's
  `PtySession` uses that same loop, so this is how the app behaves today.
* **Threads** (from the table: 50 sessions = 204 vs 254 with a baseline of 4): the Rust engine costs
  4 threads per session (1 Python reader + 3 native: reader, writer, child waiter); the Python engine
  costs about 5 in this harness (1 reader + pywinpty's internal threads). In the app, the Python
  engine's `PtySession` adds one more (its writer thread). Thread counts are fixed per session in both.
* **Spawn time** is about the same (12-21 ms); Python's grows at 25-50 sessions in this run.
* The interactive feel of a single shell (typing latency) was not benchmarked.

## 2. Screen emulator (parse only)

The same 252 KB of output fed in 4 KiB chunks into a 120×30 screen with 5 000 lines of scrollback,
median of 5 runs (`scripts/bench_terminal_engines.py --emulators --repeat 5`):

| Emulator | Parse time | Throughput |
|---|---:|---:|
| pyte (`TerminalScreen`, Python panes) | 320 ms | 0.75 MB/s |
| alacritty_terminal (`RustScreen`, Rust panes, including the Python adapter's per-chunk sync) | 4 ms | 53.59 MB/s |

Painting is not included (both engines use the same QPainter renderer; the Rust screen builds row
objects for the rows being painted and caches them until the next output).

## Reproduce

```
venv\Scripts\python.exe scripts\bench_terminal_engines.py --repeat 3 --json bench.json
venv\Scripts\python.exe scripts\bench_terminal_engines.py --emulators --repeat 5
venv\Scripts\python.exe scripts\bench_terminal_engines.py --sessions 1 5 --engines rust
```

Linux numbers have not been measured yet (no Linux machine was available).
