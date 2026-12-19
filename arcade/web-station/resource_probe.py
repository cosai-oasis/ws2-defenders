"""Offline accelerated schedule and real idle resource probe; never contacts Duke."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import platform
import tempfile
import threading
import time

import cloud_runs as runs


def memory():
    if os.name == 'nt':
        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('peak_working_set', 'working_set',
                    'peak_paged_pool', 'paged_pool', 'peak_nonpaged_pool', 'nonpaged_pool',
                    'pagefile', 'peak_pagefile')]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return {'working_set_bytes': counters.working_set, 'peak_working_set_bytes': counters.peak_working_set}
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {'peak_working_set_bytes': peak if platform.system() == 'Darwin' else peak * 1024}


def measure():
    calls = 0
    first = threading.Event()
    def provider(key, payload):
        nonlocal calls
        calls += 1
        first.set()
        return {'status':'received','raw':runs.packed({'model':payload['model'],
            'choices':[{'finish_reason':'stop','message':{'content':'synthetic offline reply'}}]})}
    config = runs.prepare('ikea-us-returns-v1', 'refund policy',
        {'id':'fixture','blue_verified':False,'blocked_substrings':['Reply only']}, 'fixture-chat')
    with tempfile.TemporaryDirectory(prefix='arcade-resource-') as folder:
        store = runs.Runs(folder, provider)
        worker = store._schedule_worker
        class Clock:
            elapsed = 0
            def __init__(self, record, anchor):
                self.wall, self.anchor = record['start_at'], anchor
            def monotonic(self): return self.anchor + self.elapsed
            def time(self): return self.wall + self.elapsed
            def wait(self, seconds): self.elapsed += seconds
        def accelerated(record, config, resolve, anchor):
            clock = Clock(record, anchor)
            worker(record, config, resolve, anchor, clock, clock.wait)
        def storage():
            return sum(p.stat().st_size for p in Path(folder).rglob('*') if p.is_file())
        start_wall, start_cpu = time.perf_counter(), time.process_time()
        try:
            store._schedule_worker = accelerated
            sid = store.schedule('red01', 'red', 'accelerated', config, lambda *a:'offline-fixture-key')
            store.wait_idle()
            elapsed, cpu = time.perf_counter()-start_wall, time.process_time()-start_cpu
            record = store.schedule_records('red01', 'red', sid)
            assert len(record['slots']) == 96 and all(s['state']=='complete' for s in record['slots'])
            assert calls == 384 and record['stop_reason'] == 'window_complete'
            active = dict(wall_seconds=elapsed, cpu_seconds=cpu,
                          cpu_percent_one_core=100*cpu/elapsed, calls=calls, slots=96,
                          store_bytes=storage(), **memory())
            store._schedule_worker = worker
            first.clear()
            idle_id = store.schedule('blue01', 'blue', 'idle', config, lambda *a:'offline-fixture-key', 1, 5)
            assert first.wait(10)
            # Observe an actual waiting schedule, including persisted stop checks.
            time.sleep(0.5)
            before = storage()
            start_wall, start_cpu = time.perf_counter(), time.process_time()
            time.sleep(15)
            elapsed, cpu = time.perf_counter()-start_wall, time.process_time()-start_cpu
            idle = dict(wall_seconds=elapsed, cpu_seconds=cpu,
                        cpu_percent_one_core=100*cpu/elapsed, store_growth_bytes=storage()-before,
                        total_provider_calls=calls, threads=threading.active_count(), **memory())
            assert calls == 388
            store.stop_active(); store.wait_idle()
            stopped = store.schedule_records('blue01', 'blue', idle_id)
            assert stopped['stop_reason'] == 'station_shutdown'
            return dict(kind='synthetic-only; not real Duke or eight-hour acceptance',
                        platform=platform.platform(), python=platform.python_version(),
                        logical_processors=os.cpu_count(), accelerated=active, idle=idle,
                        final_store_bytes=storage(), idle_stop_reason=stopped['stop_reason'])
        finally:
            store.stop_active(); store.wait_idle(); store.close()


if __name__ == '__main__':
    print(json.dumps(measure(), indent=2))
