"""Run the API under cProfile for a fixed window and print where the CPU time goes.

Usage: uv run python bench/profile_server.py [--delay 8] [--duration 30] [--port 8000]
The server listens on 0.0.0.0 with one worker; start the load right after launching it,
so that the window [delay, delay + duration] lies inside the load, and read the report
when the server stops by itself.

cProfile slows Python code down (typically 2-3 times), so profile at a rate the server can
sustain (for example 50 requests per second) and read the shares, not the absolute times.
"The event loop idle wait" is the time the loop spends waiting for the network and the
database: if it is large, the server is waiting, not computing.
"""

import argparse
import asyncio
import cProfile
import pstats
import time

import uvicorn

IDLE_MARKERS = ("GetQueuedCompletionStatus", "select.epoll", "select.select", "kqueue")
IDLE = "event loop idle wait"


def package_of(file_name: str, label: str) -> str:
    if any(marker in label for marker in IDLE_MARKERS):
        return IDLE
    path = file_name.replace("\\", "/")
    if "/site-packages/" in path:
        return path.split("/site-packages/", 1)[1].split("/", 1)[0]
    if path.startswith("~"):
        return "built-in functions"
    if "/src/ledger/" in path:
        return "ledger (this project)"
    return "python standard library"


def print_report(profiler: cProfile.Profile, wall: float, top: int) -> None:
    profile = pstats.Stats(profiler).get_stats_profile()
    total = profile.total_tt or 1e-9
    groups: dict[str, float] = {}
    functions: list[tuple[float, str]] = []
    for label, entry in profile.func_profiles.items():
        group = package_of(entry.file_name, label)
        groups[group] = groups.get(group, 0.0) + entry.tottime
        if group != IDLE:
            functions.append((entry.tottime, label))

    idle = groups.get(IDLE, 0.0)
    print(f"\nprofiled window: {wall:.1f} s wall, {total:.1f} s in profiled functions")
    print(f"event loop idle wait: {100 * idle / total:.0f}% of the profiled time")
    print("\nshare of the profiled time by package:")
    for group, seconds in sorted(groups.items(), key=lambda kv: kv[1], reverse=True)[:15]:
        print(f"  {100 * seconds / total:5.1f}%  {group}")
    print(f"\ntop {top} functions by own time (idle wait excluded):")
    for seconds, label in sorted(functions, reverse=True)[:top]:
        print(f"  {100 * seconds / total:5.1f}%  {label[-110:]}")
    profiler.dump_stats("bench/results/profile.prof")
    print("\nraw data: bench/results/profile.prof")


async def run(delay: float, duration: float, port: int, top: int) -> None:
    config = uvicorn.Config(
        "ledger.main:app",
        host="0.0.0.0",  # noqa: S104
        port=port,
        log_level="warning",
        access_log=False,  # noqa: S104
    )
    server = uvicorn.Server(config)
    profiler = cProfile.Profile()

    async def window() -> None:
        print(f"profiling window starts in {delay:.0f} s and lasts {duration:.0f} s", flush=True)
        await asyncio.sleep(delay)
        started = time.perf_counter()
        profiler.enable()
        await asyncio.sleep(duration)
        profiler.disable()
        print_report(profiler, time.perf_counter() - started, top)
        server.should_exit = True

    task = asyncio.create_task(window())
    await server.serve()
    task.cancel()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--delay", type=float, default=8)
    parser.add_argument("--duration", type=float, default=30)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--top", type=int, default=25)
    args = parser.parse_args()
    asyncio.run(run(args.delay, args.duration, args.port, args.top))


if __name__ == "__main__":
    main()
