"""Benchmark the Python and Rust terminal engines with identical workloads.

Each case (engine x session count) runs in a fresh subprocess so memory and CPU numbers are not
polluted by earlier cases. Every session prints the same file through the platform shell and is read
the way Termora reads it (one Python reader thread per session); the case checks that every
session received its end marker and the last line of the file.

Usage:
    python scripts/bench_terminal_engines.py                 # all cases, markdown table
    python scripts/bench_terminal_engines.py --sessions 1 5  # subset
    python scripts/bench_terminal_engines.py --json out.json

Measured per case: spawn time, time until the last byte of output arrived in every session ("data"),
time until every session reported end of output ("EOF", includes each engine's exit detection),
throughput over the data time, CPU seconds of the Termora-side process (all threads, native ones included), peak
working set / max RSS of that process, and peak thread count. The pseudo-console host processes
(conhost / OpenConsole) are separate processes and are NOT included in CPU or memory.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
WIN = sys.platform == "win32"
LINES = 4000
LINE = "{:06d} the quick brown fox jumps over the lazy dog 0123456789\n"


# -- process metrics --------------------------------------------------------------------------------
def peak_memory_mb() -> float:
    if WIN:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        gpmi = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        gpmi.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        gpmi(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.PeakWorkingSetSize / 2**20
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def thread_count() -> int:
    if WIN:
        import ctypes
        from ctypes import wintypes

        class TE32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                        ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", wintypes.LONG),
                        ("tpDeltaPri", wintypes.LONG), ("dwFlags", wintypes.DWORD)]
        k32 = ctypes.WinDLL("kernel32")
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x4, 0)
        te = TE32()
        te.dwSize = ctypes.sizeof(TE32)
        n, pid = 0, os.getpid()
        ok = k32.Thread32First(snap, ctypes.byref(te))
        while ok:
            n += te.th32OwnerProcessID == pid
            ok = k32.Thread32Next(snap, ctypes.byref(te))
        k32.CloseHandle(snap)
        return n
    return len(os.listdir(f"/proc/{os.getpid()}/task"))


# -- engines ----------------------------------------------------------------------------------------
def argv_for(path: str, marker: str) -> list[str]:
    if WIN:
        return [os.environ.get("ComSpec", "cmd.exe"), "/d", "/c", f"type {path} & echo {marker}"]
    return ["/bin/sh", "-c", f"cat '{path}'; echo {marker}"]


class PythonEngineSession:
    """The Python engine's I/O path (pywinpty / ptyprocess), as used by PtySession."""

    def __init__(self, argv, env):
        from app.terminal.ptyproc import PtyProcess
        self.p = PtyProcess.spawn(argv, env=env, dimensions=(30, 120))

    def read(self):
        try:
            return self.p.read(65536)
        except EOFError:
            return None

    def close(self):
        if self.p.isalive():
            self.p.terminate(force=True)


class RustEngineSession:
    """The Rust engine's I/O path (termora_engine.PtySession), as used by RustPtySession."""

    def __init__(self, argv, env):
        import termora_engine
        self.s = termora_engine.PtySession(argv, env=env, cols=120, rows=30)

    def read(self):
        while True:
            d = self.s.read(100)
            if d is None or d:
                return d

    def close(self):
        self.s.close(2000)


def run_case(engine: str, n: int, path: str) -> dict:
    from app.terminal.profiles import local_environment
    cls = RustEngineSession if engine == "rust" else PythonEngineSession
    env = local_environment()
    import termora_engine  # noqa: F401 - load both stacks so the baseline memory is comparable

    from app.terminal import ptyproc  # noqa: F401
    base_threads = thread_count()
    cpu0 = time.process_time()
    t0 = time.perf_counter()
    sessions = [cls(argv_for(path, f"DONE-{i:03d}"), env) for i in range(n)]
    spawn_s = time.perf_counter() - t0
    received = [""] * n
    last_byte = [0.0] * n           # when the end marker arrived (data done; EOF detection excluded)
    peak_threads = [thread_count()]

    def reader(i: int) -> None:
        parts, marker, tail = [], f"DONE-{i:03d}", ""
        while (d := sessions[i].read()) is not None:
            parts.append(d)
            if not last_byte[i]:
                tail = (tail + d)[-64:]
                if marker in tail:
                    last_byte[i] = time.perf_counter() - t0
        received[i] = "".join(parts)

    threads = [threading.Thread(target=reader, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        peak_threads.append(thread_count())
        if time.perf_counter() - t0 > 600:
            break
        time.sleep(0.05)
    wall_s = time.perf_counter() - t0
    cpu_s = time.process_time() - cpu0
    for s in sessions:
        s.close()
    last = LINE.format(LINES - 1).strip()
    complete = sum(1 for i, r in enumerate(received) if f"DONE-{i:03d}" in r and last in r)
    total = sum(len(r.encode("utf-8")) for r in received)
    return {"engine": engine, "sessions": n, "spawn_ms_total": spawn_s * 1000, "spawn_ms_per_session": spawn_s * 1000 / n,
            "wall_s": wall_s, "last_byte_s": max(last_byte), "bytes": total, "mb_per_s": total / 2**20 / max(max(last_byte), 1e-6), "cpu_s": cpu_s,
            "peak_mem_mb": peak_memory_mb(), "peak_threads": max(peak_threads), "base_threads": base_threads,
            "complete": complete}


def bench_emulators(text: str, repeat: int = 3) -> list[dict]:
    """Parse the same output with each emulator the GUI uses (pyte screen vs Rust screen), 120x30."""
    import pyte

    from app.terminal.rust_screen import RustScreen
    from app.terminal.screen import TerminalScreen

    data = text.replace("\n", "\r\n")
    chunks = [data[i:i + 4096] for i in range(0, len(data), 4096)]     # PTY-sized reads
    rows = []
    for name in ("pyte", "rust"):
        times = []
        for _ in range(repeat):
            if name == "pyte":
                screen = TerminalScreen(120, 30, 5000)
                feed = pyte.Stream(screen).feed
            else:
                screen = RustScreen(120, 30, 5000)
                feed = screen.feed
            t = time.perf_counter()
            for c in chunks:
                feed(c)
            times.append(time.perf_counter() - t)
            assert screen.line_text(screen.total_lines - 2).startswith(f"{LINES - 1:06d}"), name
        best = sorted(times)[len(times) // 2]
        rows.append({"emulator": name, "seconds": best, "mb_per_s": len(data) / 2**20 / best})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--emulators", action="store_true", help="only benchmark the screen emulators")
    ap.add_argument("--sessions", type=int, nargs="*", default=[1, 5, 10, 25, 50])
    ap.add_argument("--engines", nargs="*", default=["python", "rust"])
    ap.add_argument("--repeat", type=int, default=1, help="runs per case (the median is reported)")
    ap.add_argument("--json", help="write raw results here")
    ap.add_argument("--case", nargs=3, metavar=("ENGINE", "N", "FILE"), help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.case:
        print(json.dumps(run_case(args.case[0], int(args.case[1]), args.case[2])))
        return 0

    tmp = Path(tempfile.mkdtemp(prefix="termora-bench-"))
    data = tmp / "workload.txt"
    data.write_text("".join(LINE.format(i) for i in range(LINES)), encoding="ascii")
    if args.emulators:
        print("| Emulator | Parse time (median) | Throughput |\n|---|---:|---:|")
        for r in bench_emulators(data.read_text(encoding="ascii"), repeat=max(3, args.repeat)):
            print(f"| {r['emulator']} | {r['seconds'] * 1000:.0f} ms | {r['mb_per_s']:.2f} MB/s |")
        return 0
    results = []
    for n in args.sessions:
        for engine in args.engines:
            runs = []
            for _ in range(args.repeat):
                out = subprocess.run([sys.executable, __file__, "--case", engine, str(n), str(data)],
                                     capture_output=True, text=True, cwd=ROOT, timeout=900, check=False)
                if out.returncode != 0:
                    print(out.stderr, file=sys.stderr)
                    return 1
                runs.append(json.loads(out.stdout.strip().splitlines()[-1]))
            runs.sort(key=lambda r: r["wall_s"])
            r = runs[len(runs) // 2]
            results.append(r)
            print(f"  {engine:6s} n={n:3d}  data {r['last_byte_s']:6.2f}s  eof {r['wall_s']:6.2f}s  {r['mb_per_s']:6.2f} MB/s  cpu {r['cpu_s']:5.2f}s  "
                  f"mem {r['peak_mem_mb']:6.1f} MB  threads {r['peak_threads']:4d}  complete {r['complete']}/{n}",
                  file=sys.stderr, flush=True)
    if args.json:
        Path(args.json).write_text(json.dumps({"platform": platform.platform(), "python": sys.version.split()[0],
                                               "cpu": platform.processor(), "lines": LINES,
                                               "bytes_per_session": data.stat().st_size, "results": results},
                                              indent=2))
    print(f"\nWorkload: {LINES} lines, {data.stat().st_size} bytes per session; {platform.platform()}\n")
    print("| Sessions | Engine | Spawn / session | Last byte | EOF detected | Throughput | CPU (Termora process) | Peak memory | "
          "Peak threads | Complete |")
    print("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in results:
        print(f"| {r['sessions']} | {r['engine']} | {r['spawn_ms_per_session']:.1f} ms | {r['last_byte_s']:.2f} s | "
              f"{r['wall_s']:.2f} s | "
              f"{r['mb_per_s']:.2f} MB/s | {r['cpu_s']:.2f} s | {r['peak_mem_mb']:.1f} MB | {r['peak_threads']} | "
              f"{r['complete']}/{r['sessions']} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
