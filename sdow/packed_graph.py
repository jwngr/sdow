"""Read the packed Wikipedia graph."""
import mmap
import os
import struct


class PackedGraph:
  def __init__(self, path):
    self.file = open(path, 'rb')
    try:
      if os.fstat(self.file.fileno()).st_size < 8:
        raise ValueError('Packed graph header is truncated')
      self.data = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_READ)
      self.nodes, self.edges = struct.unpack_from('<II', self.data)
      self.offset_size = next((size for size in (4, 8)
                               if len(self.data) == 8 + 2 * (size * (self.nodes + 1) + 4 * self.edges)), None)
      if self.offset_size is None:
        self.data.close()
        raise ValueError('Packed graph has an invalid length')
      self.block = self.offset_size * (self.nodes + 1) + 4 * self.edges
      self.offset_format = '<I' if self.offset_size == 4 else '<Q'
      for direction in (0, 1):
        base = 8 + direction * self.block
        if (struct.unpack_from(self.offset_format, self.data, base)[0] != 0 or
            struct.unpack_from(self.offset_format, self.data, base + self.offset_size * self.nodes)[0] != self.edges):
          self.data.close()
          raise ValueError('Packed graph has invalid boundary offsets')
    except BaseException:
      self.file.close()
      raise

  def close(self):
    self.data.close()
    self.file.close()

  def _range(self, direction, page_id):
    if page_id < 0 or page_id >= self.nodes:
      return (0, 0, 0)
    base = 8 + direction * self.block
    start, end = struct.unpack_from('<II' if self.offset_size == 4 else '<QQ', self.data, base + self.offset_size * page_id)
    if start > end or end > self.edges:
      raise ValueError('Packed graph contains invalid offsets')
    return start, end, base + self.offset_size * (self.nodes + 1)

  def _count(self, page_ids, direction):
    return sum(end - start for start, end, _ in (self._range(direction, page_id) for page_id in page_ids))

  def _links(self, page_ids, direction):
    for page_id in page_ids:
      start, end, base = self._range(direction, page_id)
      if start != end:
        yield page_id, self._ids(base, start, end)

  def _ids(self, base, start, end):
    for i in range(start, end):
      page_id = struct.unpack_from('<I', self.data, base + 4 * i)[0]
      if page_id >= self.nodes:
        raise ValueError('Packed graph contains an invalid page ID')
      yield page_id

  def fetch_outgoing_links_count(self, page_ids):
    return self._count(page_ids, 0)

  def fetch_incoming_links_count(self, page_ids):
    return self._count(page_ids, 1)

  def fetch_outgoing_links(self, page_ids):
    return self._links(tuple(page_ids), 0)

  def fetch_incoming_links(self, page_ids):
    return self._links(tuple(page_ids), 1)
