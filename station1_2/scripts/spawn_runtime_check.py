from __future__ import annotations

import multiprocessing
import multiprocessing.popen_spawn_win32  # noqa: F401
import queue


def _child(result_queue: multiprocessing.Queue) -> None:
    result_queue.put("spawn-ok")


def main() -> int:
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    process = context.Process(target=_child, args=(result_queue,))
    process.start()
    process.join(timeout=30)
    if process.is_alive():
        process.terminate()
        process.join(timeout=5)
        raise RuntimeError("spawn child process timed out")
    if process.exitcode != 0:
        raise RuntimeError(f"spawn child exited with code {process.exitcode}")
    try:
        result = result_queue.get(timeout=5)
    except queue.Empty as exc:
        raise RuntimeError("spawn child returned no result") from exc
    finally:
        result_queue.close()
        result_queue.join_thread()
    if result != "spawn-ok":
        raise RuntimeError(f"unexpected spawn result: {result!r}")
    print("spawn-ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
