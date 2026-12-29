"""Supervised local Rust graph-search workers for the packed backend."""
import atexit
from collections import deque
import json
import os
import queue
import selectors
import subprocess
import threading
import time

from sdow.process_memory import worker_memory_bytes


class RustSearchError(RuntimeError):
  """A search could not be completed safely; no partial result is returned."""


class RustSearch:
  def __init__(self, executable, graph_path, nodes, workers=1, timeout=None,
               max_response_bytes=None, max_worker_mib=None):
    if workers < 1 or workers > 64:
      raise ValueError('Rust worker count must be between 1 and 64')
    self.timeout = float(timeout if timeout is not None else os.environ.get('SDOW_RUST_TIMEOUT_SECONDS', '30'))
    self.max_response = int(max_response_bytes if max_response_bytes is not None else os.environ.get('SDOW_RUST_MAX_RESPONSE_BYTES', str(16 * 1024 * 1024)))
    self.max_memory = int(max_worker_mib if max_worker_mib is not None else os.environ.get('SDOW_RUST_MAX_WORKER_MIB', '1536')) * 1024 * 1024
    waiting = int(os.environ.get('SDOW_RUST_MAX_WAITING', '128'))
    self.max_pool_memory = int(os.environ.get('SDOW_RUST_MAX_POOL_MIB', '2048')) * 1024 * 1024
    self.max_restarts = int(os.environ.get('SDOW_RUST_MAX_RESTARTS_PER_MINUTE', '8'))
    if not (0 < self.timeout <= 3600 and 64 <= self.max_response <= 1024 * 1024 * 1024 and self.max_memory >= 64 * 1024 * 1024 and 1 <= waiting <= 4096 and self.max_pool_memory >= 64 * 1024 * 1024 and 1 <= self.max_restarts <= 1024):
      raise ValueError('Invalid Rust search timeout or resource limit')
    worker_memory_bytes(os.getpid())  # Fail at startup if monitoring is unavailable.
    self.owner_pid = os.getpid()
    self.executable = executable
    self.graph_path = graph_path
    self.nodes = nodes
    self.available = queue.Queue()
    self.waiting = threading.BoundedSemaphore(waiting)
    self.stop_monitor = threading.Event()
    self.monitor = None
    self.failures = {}
    self.restart_times = deque()
    self.processes = set()
    self.lock = threading.Lock()
    self.closed = False
    try:
      for _ in range(workers):
        self.available.put(self._start())
    except BaseException:
      self.close()
      raise
    self.monitor = threading.Thread(target=self._monitor, daemon=True, name='sdow-rust-monitor')
    self.monitor.start()
    atexit.register(self.close)

  @staticmethod
  def _stop(p):
    # close() and a request failing during shutdown can both reap the same worker.
    with p._sdow_stop_lock:
      if p.poll() is None:
        try:
          p.terminate()
        except ProcessLookupError:
          pass
        try:
          p.wait(timeout=1)
        except subprocess.TimeoutExpired:
          try:
            p.kill()
          except ProcessLookupError:
            pass
      p.wait()
      if not p.stdin.closed:
        p.stdin.close()
      if not p.stdout.closed:
        p.stdout.close()

  def _kill_over_limit(self, p, reason):
    with self.lock:
      if p in self.processes and p.pid not in self.failures:
        self.failures[p.pid] = reason
        try:
          p.kill()
        except ProcessLookupError:
          pass

  def _monitor(self):
    while not self.stop_monitor.wait(.25):
      with self.lock:
        processes = [p for p in self.processes if p.pid not in self.failures]
      samples = []
      for p in processes:
        if p.poll() is not None:
          continue
        try:
          used = worker_memory_bytes(p.pid)
        except OSError:
          if p.poll() is None:
            self._kill_over_limit(p, 'Cannot monitor Rust worker memory')
          continue
        if used > self.max_memory:
          self._kill_over_limit(p, 'Rust worker memory limit exceeded')
        else:
          samples.append((used, p))
      if samples and sum(used for used, _ in samples) > self.max_pool_memory:
        _, largest = max(samples, key=lambda item: item[0])
        self._kill_over_limit(largest, 'Rust worker pool memory limit exceeded')

  def _readline(self, p, deadline, limit):
    result = bytearray()
    with selectors.DefaultSelector() as selector:
      selector.register(p.stdout, selectors.EVENT_READ)
      while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
          raise RustSearchError('Rust search deadline exceeded')
        if not selector.select(remaining):
          continue
        chunk = os.read(p.stdout.fileno(), min(65536, limit + 1 - len(result)))
        if not chunk:
          raise RustSearchError(self.failures.get(p.pid, 'Rust graph worker exited during search'))
        result.extend(chunk)
        if len(result) > limit:
          raise RustSearchError('Rust search response limit exceeded')
        if b'\n' in result:
          if not result.endswith(b'\n') or result.count(b'\n') != 1:
            raise RustSearchError('Rust graph worker returned invalid framing')
          result.pop()
          return result

  def _start(self, deadline=None):
    p = subprocess.Popen([self.executable, self.graph_path], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, bufsize=0,
                         env={**os.environ, 'SDOW_RUST_MAX_RESPONSE_BYTES': str(self.max_response)})
    p._sdow_stop_lock = threading.Lock()
    with self.lock:
      closed = self.closed
      if not closed:
        self.processes.add(p)
    if closed:
      self._stop(p)
      raise RustSearchError('Rust search is closed')
    try:
      startup_deadline = min(deadline or float('inf'), time.monotonic() + min(self.timeout, 30))
      if self._readline(p, startup_deadline, 64) != b'READY':
        raise RustSearchError('Rust graph worker failed to start')
    except BaseException:
      with self.lock:
        self.processes.discard(p)
      self._stop(p)
      raise
    return p

  def search(self, source, target, timings=None):
    if os.getpid() != self.owner_pid:
      raise RustSearchError('Rust search cannot be used after fork')
    if self.closed:
      raise RustSearchError('Rust search is closed')
    if source < 0 or target < 0 or source >= self.nodes or target >= self.nodes:
      return []
    if source == target:
      return [[source]]
    deadline = time.monotonic() + self.timeout
    queue_started = time.monotonic()
    if not self.waiting.acquire(blocking=False):
      raise RustSearchError('Rust search queue is full')
    try:
      try:
        p = self.available.get(timeout=self.timeout)
      except queue.Empty as error:
        raise RustSearchError('Rust search queue deadline exceeded') from error
    finally:
      self.waiting.release()
      if timings is not None:
        timings['worker_queue_ms'] = round((time.monotonic() - queue_started) * 1000, 3)
    graph_started = time.monotonic()
    try:
      if self.closed:
        raise RustSearchError('Rust search is closed')
      # An idle worker may have died between requests. Replace it before
      # assigning a search, without returning an avoidable failure.
      if p is not None and p.poll() is not None:
        with self.lock:
          self.processes.discard(p)
          self.failures.pop(p.pid, None)
        self._stop(p)
        p = None
      if p is None:
        with self.lock:
          if self.closed:
            raise RustSearchError('Rust search is closed')
          now = time.monotonic()
          while self.restart_times and self.restart_times[0] <= now - 60:
            self.restart_times.popleft()
          if len(self.restart_times) >= self.max_restarts:
            raise RustSearchError('Rust worker restart rate limit exceeded')
          self.restart_times.append(now)
        p = self._start(deadline)
      p.stdin.write(f'{source} {target}\n'.encode('ascii'))
      response = self._readline(p, deadline, self.max_response)
      if response != b'RESPONSE_LIMIT':
        paths = json.loads(response)
        if not isinstance(paths, list) or any(not isinstance(path, list) or not path or
            path[0] != source or path[-1] != target or
            any(type(node) is not int or node < 0 or node >= self.nodes for node in path) for path in paths):
          raise RustSearchError('Rust graph worker returned invalid paths')
        return paths
    except BaseException as error:
      if p is not None:
        with self.lock:
          self.processes.discard(p)
          self.failures.pop(p.pid, None)
        self._stop(p)
        p = None
      if isinstance(error, (OSError, ValueError)):
        raise RustSearchError('Rust graph worker failed') from error
      raise
    finally:
      if timings is not None:
        timings['graph_search_ms'] = round((time.monotonic() - graph_started) * 1000, 3)
      self.available.put(p)
    # The worker consumed the request and sent a complete refusal frame.
    raise RustSearchError('Rust search response limit exceeded')

  def close(self):
    if os.getpid() != self.owner_pid:
      return
    with self.lock:
      if self.closed:
        return
      self.closed = True
      self.stop_monitor.set()
      processes = list(self.processes)
      self.processes.clear()
    if self.monitor and self.monitor is not threading.current_thread():
      self.monitor.join(timeout=2)
    for p in processes:
      self._stop(p)
