import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from sdow.rust_search import RustSearch, RustSearchError


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.worker = self.root/'worker'
        self.graph = self.root/'graph'
        self.graph.touch()

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, code):
        self.worker.write_text('#!/usr/bin/env python3\nimport sys,time\nprint("READY",flush=True)\nfor line in sys.stdin:\n '+code+'\n')
        self.worker.chmod(0o755)

    def pool(self, **kw):
        p = RustSearch(str(self.worker),str(self.graph),100,workers=1,**kw)
        self.addCleanup(p.close)
        return p

    def test_invalid_ids_do_not_reach_or_kill_worker(self):
        self.script('print("[[1,2]]",flush=True)')
        p = self.pool(timeout=2)
        worker = next(iter(p.processes))
        for source, target in [(-1, 2), (1, -1), (-1, -1), (100, 2), (2, 100), (100, 100)]:
            with self.subTest(source=source, target=target):
                self.assertEqual(p.search(source, target), [])
        self.assertEqual(p.search(1, 1), [[1]])
        self.assertEqual(p.search(1, 2), [[1, 2]])
        self.assertIsNone(worker.poll())
        self.assertEqual(p.processes, {worker})

    def test_records_queue_and_worker_time_on_success_and_timeout(self):
        self.script('time.sleep(.05);print("[[1,2]]",flush=True)')
        p = self.pool(timeout=2)
        timing = {}
        self.assertEqual(p.search(1, 2, timings=timing), [[1, 2]])
        self.assertGreaterEqual(timing['worker_queue_ms'], 0)
        self.assertGreaterEqual(timing['graph_search_ms'], 40)
        p.timeout = .01
        failed = {}
        with self.assertRaises(RustSearchError):
            p.search(1, 2, timings=failed)
        self.assertGreaterEqual(failed['worker_queue_ms'], 0)
        self.assertGreaterEqual(failed['graph_search_ms'], 0)

    def test_deadline_and_recovery(self):
        self.script('time.sleep(2)')
        p = self.pool(timeout=2)
        p.timeout = .2
        before=time.monotonic()
        with self.assertRaisesRegex(RustSearchError,'deadline'): p.search(1,2)
        self.assertLess(time.monotonic()-before,1.5)
        self.script('print("[[1,2]]",flush=True)')
        p.timeout = 2
        self.assertEqual(p.search(1,2), [[1,2]])

    def test_response_limit_and_invalid_output(self):
        self.script('print("["+"1"*1000+"]",flush=True)')
        p=self.pool(timeout=2,max_response_bytes=64)
        with self.assertRaisesRegex(RustSearchError,'response limit'): p.search(1,2)
        self.script('print("[[1,3]]",flush=True)')
        with self.assertRaisesRegex(RustSearchError,'invalid paths'): p.search(1,2)
        self.script('print("[[1,2]]",flush=True)')
        self.assertEqual(p.search(1,2),[[1,2]])

    def test_queue_deadline(self):
        self.script('time.sleep(2)')
        p=self.pool(timeout=2)
        p.timeout=.2
        barrier=threading.Barrier(3); errors=[]
        def query():
            barrier.wait()
            try: p.search(1,2)
            except RustSearchError as e: errors.append(str(e))
        threads=[threading.Thread(target=query) for _ in range(2)]
        for t in threads: t.start()
        barrier.wait()
        for t in threads: t.join(2)
        self.assertEqual(len(errors),2)
        self.assertTrue(any('deadline' in e for e in errors))

    def test_rss_guard(self):
        self.script('time.sleep(2)')
        p=self.pool(timeout=2,max_worker_mib=64)
        with mock.patch('sdow.rust_search.worker_memory_bytes',return_value=9999999999):
            with self.assertRaisesRegex(RustSearchError,'memory limit'): p.search(1,2)

    def test_queue_capacity(self):
        self.script('time.sleep(2)')
        with mock.patch.dict(os.environ, {'SDOW_RUST_MAX_WAITING':'1'}):
            p=self.pool(timeout=2)
        started=threading.Event()
        def busy():
            started.set()
            try: p.search(1,2)
            except RustSearchError: pass
        first=threading.Thread(target=busy);first.start();started.wait(1)
        # Wait until the worker has left the available queue.
        for _ in range(100):
            if p.available.empty(): break
            time.sleep(.01)
        second=threading.Thread(target=busy);second.start()
        for _ in range(100):
            if p.waiting._value == 0: break
            time.sleep(.01)
        with self.assertRaisesRegex(RustSearchError,'queue is full'): p.search(1,2)
        first.join(3);second.join(3)

    def test_actual_worker_memory_limit(self):
        self.script('x=bytearray(100*1024*1024);time.sleep(2)')
        p=self.pool(timeout=3,max_worker_mib=64)
        with self.assertRaisesRegex(RustSearchError,'memory limit'): p.search(1,2)

    def test_pool_memory_limit(self):
        self.script('x=bytearray(80*1024*1024);time.sleep(1);print("[[1,2]]",flush=True)')
        with mock.patch.dict(os.environ, {'SDOW_RUST_MAX_POOL_MIB':'128'}):
            p=RustSearch(str(self.worker),str(self.graph),100,workers=2,timeout=3,max_worker_mib=256)
        self.addCleanup(p.close)
        barrier=threading.Barrier(3); outcomes=[]
        def query():
            barrier.wait()
            try: outcomes.append(p.search(1,2))
            except RustSearchError as e: outcomes.append(str(e))
        threads=[threading.Thread(target=query) for _ in range(2)]
        for t in threads:t.start()
        barrier.wait()
        for t in threads:t.join(4)
        self.assertEqual(len(outcomes),2)
        self.assertTrue(any(isinstance(x,str) and 'pool memory limit' in x for x in outcomes),outcomes)
        self.assertIn([[1,2]],outcomes)

    def test_restart_rate_limit_and_recovery(self):
        self.script('print("invalid",flush=True)')
        with mock.patch.dict(os.environ, {'SDOW_RUST_MAX_RESTARTS_PER_MINUTE':'1'}):
            p=self.pool(timeout=2)
        with self.assertRaises(RustSearchError): p.search(1,2)
        with self.assertRaises(RustSearchError): p.search(1,2)
        self.script('print("[[1,2]]",flush=True)')
        with self.assertRaisesRegex(RustSearchError,'restart rate'): p.search(1,2)
        p.restart_times[0] = time.monotonic() - 61
        self.assertEqual(p.search(1,2),[[1,2]])

    def test_close_during_worker_restart(self):
        self.script('print("invalid",flush=True)')
        p=self.pool(timeout=5)
        with self.assertRaises(RustSearchError): p.search(1,2)
        marker=self.root/'restarting'
        self.worker.write_text('#!/usr/bin/env python3\nimport pathlib,time\npathlib.Path('+repr(str(marker))+').touch()\ntime.sleep(4)\nprint("READY",flush=True)\n')
        self.worker.chmod(0o755)
        failures=[]
        def query():
            try:p.search(1,2)
            except (RustSearchError,ValueError,OSError) as e:failures.append(str(e))
        thread=threading.Thread(target=query);thread.start()
        for _ in range(200):
            if marker.exists():break
            time.sleep(.01)
        self.assertTrue(marker.exists())
        before=time.monotonic();p.close()
        self.assertLess(time.monotonic()-before,1.5)
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(failures)

    def test_closed_and_forked(self):
        self.script('print("[[1,2]]",flush=True)')
        p=self.pool()
        with mock.patch('sdow.rust_search.os.getpid',return_value=-1):
            with self.assertRaisesRegex(RustSearchError,'fork'): p.search(1,2)
        p.close()
        with self.assertRaisesRegex(RustSearchError,'closed'): p.search(1,2)

if __name__ == '__main__': unittest.main()
