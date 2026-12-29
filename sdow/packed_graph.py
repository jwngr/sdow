"""Read the packed Wikipedia graph."""
import bisect
import mmap
import os
import struct

# A zero node count cannot occur in a v1 graph.
MAGIC = b'\0\0\0\0SDW2'
DENSE_MAGIC = b'\0\0\0\0SDW3'


class PackedGraph:
  def __init__(self, path):
    self.file = open(path, 'rb')
    try:
      if os.fstat(self.file.fileno()).st_size < 8:
        raise ValueError('Packed graph header is truncated')
      self.data = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_READ)
      self.dense = self.data[:8] == DENSE_MAGIC
      if self.dense or self.data[:8] == MAGIC:
        self.format = 'sdow-packed-v3' if self.dense else 'sdow-packed-v2'
        self._read_index()
      else:
        self.format = 'sdow-packed-v1'
        self._read_legacy()
        self.active = self.nodes
    except BaseException:
      if hasattr(self, 'data'):
        self.data.close()
      self.file.close()
      raise

  def _read_index(self):
    if len(self.data) < (20 if self.dense else 16):
      raise ValueError('Packed graph header is truncated')
    self.nodes, self.edges = struct.unpack_from('<II', self.data, 8)
    self.blocks = []
    self.active = struct.unpack_from('<I', self.data, 16)[0] if self.dense else self.nodes
    pos = 20 + 4 * self.active if self.dense else 16
    if self.dense and (self.active > self.nodes or self.active > 2 * self.edges or
                       (self.edges and not self.active) or pos > len(self.data)):
      raise ValueError('Invalid dense ID range')
    # Binary search requires the entire mapping to be strictly increasing.
    if self.dense:
      previous = -1
      for index in range(self.active):
        page_id = self._original(index)
        if not previous < page_id < self.nodes:
          raise ValueError('Invalid dense page IDs')
        previous = page_id
    for _ in range(2):
      if not self.nodes or pos + 8 > len(self.data):
        raise ValueError('Invalid packed graph header')
      size, rows = struct.unpack_from('<II', self.data, pos)
      base = pos + 8
      groups = base + size
      entries = groups + 12 * ((self.active + 63) // 64)
      pos = entries + 8 * rows + 4
      if (pos > len(self.data) or rows > min(self.active, self.edges) or
          not self.edges <= size <= 5 * self.edges or
          struct.unpack_from('<I', self.data, entries)[0] != 0 or
          struct.unpack_from('<I', self.data, pos - 4)[0] != size):
        raise ValueError('Invalid packed graph index')
      self.blocks.append((base, groups, entries, rows))
    if pos != len(self.data):
      raise ValueError('Packed graph has an invalid length')

  def _read_legacy(self):
    self.nodes, self.edges = struct.unpack_from('<II', self.data)
    self.offset_size = next((size for size in (4, 8)
                             if len(self.data) == 8 + 2 * (size * (self.nodes + 1) + 4 * self.edges)), None)
    if self.offset_size is None:
      raise ValueError('Packed graph has an invalid length')
    self.block = self.offset_size * (self.nodes + 1) + 4 * self.edges
    fmt = '<I' if self.offset_size == 4 else '<Q'
    for direction in (0, 1):
      base = 8 + direction * self.block
      if (struct.unpack_from(fmt, self.data, base)[0] != 0 or
          struct.unpack_from(fmt, self.data, base + self.offset_size * self.nodes)[0] != self.edges):
        raise ValueError('Packed graph has invalid boundary offsets')

  def close(self):
    self.data.close()
    self.file.close()

  def _original(self, index):
    return struct.unpack_from('<I', self.data, 20 + 4 * index)[0]

  def _range(self, direction, page_id):
    """Return absolute byte bounds and link count, without reading neighbors."""
    if page_id < 0 or page_id >= self.nodes:
      return (0, 0, 0)
    if self.dense:
      index = bisect.bisect_left(range(self.active), page_id, key=self._original)
      if index == self.active or self._original(index) != page_id:
        return (0, 0, 0)
      page_id = index
    if self.format != 'sdow-packed-v1':
      base, groups, entries, rows = self.blocks[direction]
      group = groups + 12 * (page_id // 64)
      rank, mask = struct.unpack_from('<IQ', self.data, group)
      # Check the full group before interpreting a missing bit as an empty list.
      if group + 12 == entries:
        if mask >> ((self.active - 1) % 64 + 1):
          raise ValueError('Invalid packed graph padding')
        next_rank = rows
      else:
        next_rank = struct.unpack_from('<I', self.data, group + 12)[0]
      if (group == groups and rank != 0) or rank + mask.bit_count() != next_rank or next_rank > rows:
        raise ValueError('Invalid packed graph rank')
      bit = 1 << (page_id % 64)
      if not mask & bit:
        return (0, 0, 0)
      row = rank + (mask & (bit - 1)).bit_count()
      start, degree, end = struct.unpack_from('<III', self.data, entries + 8 * row)
      if not (0 < degree <= self.edges and degree <= end - start <= 5 * degree and base + end <= groups):
        raise ValueError('Invalid packed graph entry')
      return base + start, base + end, degree
    index = 8 + direction * self.block
    fmt = '<II' if self.offset_size == 4 else '<QQ'
    start, end = struct.unpack_from(fmt, self.data, index + self.offset_size * page_id)
    if start > end or end > self.edges:
      raise ValueError('Packed graph contains invalid offsets')
    base = index + self.offset_size * (self.nodes + 1)
    return base + 4 * start, base + 4 * end, end - start

  def _count(self, page_ids, direction):
    return sum(self._range(direction, page_id)[2] for page_id in page_ids)

  def _links(self, page_ids, direction):
    for page_id in page_ids:
      start, end, degree = self._range(direction, page_id)
      if degree:
        yield page_id, self._ids(start, end, degree)

  def _ids(self, start, end, degree):
    page_id = 0
    for i in range(degree):
      if self.format == 'sdow-packed-v1':
        page_id = struct.unpack_from('<I', self.data, start)[0]
        start += 4
      else:
        previous = page_id
        for shift in range(0, 35, 7):
          if start >= end:
            raise ValueError('Truncated packed delta')
          byte = self.data[start]
          start += 1
          page_id += (byte & 127) << shift
          if byte < 128:
            break
        else:
          raise ValueError('Invalid packed delta')
        if i and page_id == previous:
          raise ValueError('Duplicate packed neighbor')
      if page_id >= self.active:
        raise ValueError('Packed graph contains an invalid page ID')
      yield self._original(page_id) if self.dense else page_id
    if start != end:
      raise ValueError('Packed link count mismatch')

  def fetch_outgoing_links_count(self, page_ids):
    return self._count(page_ids, 0)

  def fetch_incoming_links_count(self, page_ids):
    return self._count(page_ids, 1)

  def fetch_outgoing_links(self, page_ids):
    return self._links(tuple(page_ids), 0)

  def fetch_incoming_links(self, page_ids):
    return self._links(tuple(page_ids), 1)
