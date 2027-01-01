"""Bring the index up to date. Runs in its own process so the window stays responsive.

Every finished file is saved, so stopping and starting again simply continues.
"""
import ctypes
import hashlib
import multiprocessing as mp
import os
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool

import db
import extract
import scan


def file_hash(path):
    with open(scan.long_path(path), "rb") as f:
        return hashlib.file_digest(f, "blake2b").digest()[:16]


def cpu_worker_count():
    """Half the logical cores, but no more workers than free memory can hold."""
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong) for name in ("total", "free", "total_page", "free_page",
                                                    "total_virtual", "free_virtual", "extended")]

    memory = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))
    return max(1, min((os.cpu_count() or 2) // 2, memory.free // (800 << 20)))


def gpu_is_faster(gpu_workers, cpu_workers):
    """Measure both: an integrated GPU is often slower than the CPU next to it."""
    def measure(engine):
        # in a throw-away process, because a bad graphics driver can crash it
        with ProcessPoolExecutor(1) as pool:
            return pool.submit(extract.seconds_per_image, engine).result()

    try:
        return measure("gpu") / gpu_workers < measure("openvino") / cpu_workers
    except Exception:  # no usable GPU
        return False


def under(path, root):
    return os.path.normcase(path).startswith(os.path.normcase(os.path.join(root, "")))


def run_pool(jobs, with_ocr, workers, initargs, stopped):
    """Yield (job, result) for jobs = (path, kind, ...). Survives workers killed by a broken file."""
    jobs = iter(jobs)
    retry = []  # jobs that were running when a worker crashed: rerun one at a time to find the culprit

    def new_pool():
        return ProcessPoolExecutor(workers, initializer=extract.init_worker, initargs=initargs)

    pool, running, more = new_pool(), {}, True

    def submit(job):
        nonlocal pool
        try:
            future = pool.submit(extract.extract, job[0], job[1], with_ocr)
        except BrokenProcessPool:  # a worker died between two submits
            pool.shutdown(wait=False)
            pool = new_pool()
            future = pool.submit(extract.extract, job[0], job[1], with_ocr)
        running[future] = job

    try:
        while not stopped():
            while more and not retry and len(running) < workers * 2:
                job = next(jobs, None)
                if job is None:
                    more = False
                else:
                    submit(job)
            alone = bool(retry) and not running
            if alone:
                submit(retry.pop())
            if not running:
                return
            finished, _ = wait(running, timeout=0.5, return_when=FIRST_COMPLETED)
            crashed = False
            for future in finished:
                job = running.pop(future)
                try:
                    yield job, future.result()
                except BrokenProcessPool:
                    crashed = True
                    if alone:
                        yield job, ("", False, "Worker crashed on this file", False)
                    else:
                        retry.append(job)
            if crashed:
                retry += running.values()
                running.clear()
                pool.shutdown(wait=False)
                pool = new_pool()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def update(con, roots, kinds, use_admin=False, hwnd=None, report=lambda *a: None,
           stopped=lambda: False, gpu=None):
    """Index new and changed files below roots, drop deleted ones."""
    roots = [r for r in roots if os.path.isdir(r)]  # an unplugged drive must not empty the index
    known = {os.path.normcase(path): (row_id, mtime, size, state, kind, path) for
             row_id, path, mtime, size, state, kind in
             con.execute("SELECT id, path, mtime, size, state, kind FROM files")}
    seen, fresh, pending = set(), [], []
    for path, kind, mtime, size in scan.find(roots, kinds, use_admin, hwnd):
        if stopped():
            return
        key = os.path.normcase(path)
        if key in seen:  # overlapping roots
            continue
        seen.add(key)
        old = known.get(key)
        if old and old[1:3] == (mtime, size):
            if old[3] == db.PENDING_OCR:
                pending.append((path, kind, mtime, size))
        else:
            fresh.append((path, kind, mtime, size))
        if len(seen) % 500 == 0:
            report("list", len(seen), 0)

    def drop(row_ids):
        with con:
            for row_id in row_ids:
                db.delete(con, row_id)

    gone = [(row_id, size) for key, (row_id, _, size, _, kind, path) in known.items()
            if key not in seen and kind in kinds and any(under(path, r) for r in roots)]
    # A vanished file with the size of a new one was probably moved or renamed. Its text stays
    # until the end of the scan, so that need_ocr can hand it over to the new path.
    new_sizes = {job[3] for job in fresh + pending}
    drop(row_id for row_id, size in gone if size not in new_sizes)
    maybe_moved = [row_id for row_id, size in gone if size in new_sizes]

    # Images are findable by name at once; their content follows in the OCR phase.
    texts = []
    with con:
        for job in fresh:
            if job[1] == "image":
                db.save(con, *job, "", db.PENDING_OCR)
                pending.append(job)
            else:
                texts.append(job)

    def store(job, result, digest=None, count_done=0, total=0, phase=""):
        path, kind, mtime, size = job
        text, needs_ocr, error, retry = result
        state = db.FAILED if error else db.PENDING_OCR if needs_ocr else db.DONE
        # mtime 0 never matches, so a file that was locked is tried again next time
        with con:
            db.save(con, path, kind, 0 if retry else mtime, size, text, state, error, digest)
        if needs_ocr:
            pending.append(job)
        report(phase, count_done, total)

    cores = os.cpu_count() or 4
    if texts:
        workers = max(1, min(8, cores // 2, len(texts)))
        for n, (job, result) in enumerate(run_pool(texts, False, workers, (), stopped), 1):
            store(job, result, None, n, len(texts), "text")

    if stopped():
        return
    if not pending:
        drop(maybe_moved)
        return
    pending.sort(key=lambda job: job[2], reverse=True)  # recently changed files first
    total, done = len(pending), 0
    report("ocr", 0, total)
    digests = {}

    def need_ocr():
        """Skip files whose exact content was read before."""
        nonlocal done
        for job in pending:
            if stopped():
                return
            try:
                digest = file_hash(job[0])
            except OSError as e:
                done += 1
                store(job, ("", False, str(e), True), None, done, total, phase)
                continue
            twin = con.execute("SELECT path, body FROM files WHERE hash=? AND state=?",
                               (digest, db.DONE)).fetchone()
            if twin:
                text = twin[1][len(db.clean(os.path.basename(twin[0]) + " |")):]
                done += 1
                store(job, (text, False, None, False), digest, done, total, phase)
                continue
            digests[job[0]] = digest
            yield job

    gpu_workers, cpu_workers = 3, cpu_worker_count()
    if gpu is None:  # measuring takes some seconds, not worth it for a handful of images
        gpu = total > 100 and gpu_is_faster(gpu_workers, cpu_workers)
    phase = "ocr_gpu" if gpu else "ocr_cpu"
    workers = min(total, gpu_workers if gpu else cpu_workers)
    for job, result in run_pool(need_ocr(), True, workers, (gpu,), stopped):
        done += 1
        store(job, result, digests.pop(job[0]), done, total, phase)
    if not stopped():
        drop(maybe_moved)


def main(db_path, roots, kinds, use_admin, hwnd, events, stop):
    """Process entry point. events receives (phase, done, total)."""
    last = 0

    def stopped():
        return stop.is_set() or not mp.parent_process().is_alive()

    def report(phase, done, total):
        nonlocal last
        if time.monotonic() - last > 0.2 or done == total:
            last = time.monotonic()
            events.put((phase, done, total))

    try:
        con = db.connect(db_path)
        update(con, roots, kinds, use_admin, hwnd, report, stopped)
        con.close()
        events.put(("stopped" if stop.is_set() else "done", 0, 0))
    except Exception as e:
        events.put(("error", f"{type(e).__name__}: {e}", 0))
