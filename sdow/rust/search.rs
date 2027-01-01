//! Memory-mapped graph search with sparse distances and complete shortest paths.
use std::{
    collections::{hash_map::Entry, HashMap},
    env,
    ffi::c_void,
    fmt::{self, Write as _},
    fs::File,
    io::{self, BufRead, Write},
    os::fd::AsRawFd,
};
unsafe extern "C" {
    fn mmap(a: *mut c_void, n: usize, p: i32, f: i32, fd: i32, o: i64) -> *mut c_void;
    // The advice constants below are Linux-specific. madvise takes a native
    // pointer and size_t, while our posix_fadvise binding assumes 64-bit off_t
    // for both the file offset and length.
    #[cfg(target_os = "linux")]
    fn madvise(addr: *mut c_void, length: usize, advice: i32) -> i32;
    #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
    fn posix_fadvise(fd: i32, offset: i64, len: i64, advice: i32) -> i32;
    fn munmap(a: *mut c_void, n: usize) -> i32;
}
struct Mapping {
    // mmap survives closing the file, but posix_fadvise needs its descriptor.
    #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
    file: File,
    ptr: *mut c_void,
    len: usize,
}
impl Mapping {
    fn open(path: &str) -> io::Result<Self> {
        let f = File::open(path)?;
        let len = f.metadata()?.len() as usize;
        if len == 0 {
            return Err(io::Error::other("empty graph"));
        }
        let ptr = unsafe { mmap(std::ptr::null_mut(), len, 1, 2, f.as_raw_fd(), 0) };
        if ptr as isize == -1 {
            return Err(io::Error::last_os_error());
        }
        // Frontier vertices are scattered across the graph. On small VMs,
        // automatic read-ahead can evict useful pages. Ask Linux to skip it
        // and let prefetch() target the next batch instead.
        #[cfg(target_os = "linux")]
        unsafe {
            const MADV_RANDOM: i32 = 1;
            madvise(ptr, len, MADV_RANDOM);
        }
        Ok(Self {
            #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
            file: f,
            ptr,
            len,
        })
    }
    // Without the Linux file advice binding, mmap loads pages on demand.
    #[cfg(not(all(target_os = "linux", target_pointer_width = "64")))]
    fn prefetch(&self, _offset: usize, _len: usize) {}

    #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
    fn prefetch(&self, offset: usize, len: usize) {
        // A zero length means "through EOF" to posix_fadvise. Skip empty lists.
        if len == 0 {
            return;
        }
        // Ask Linux to start these reads before the batch touches the mapping.
        // Both hints are optional. If either fails, mmap still serves every read.
        unsafe {
            const POSIX_FADV_WILLNEED: i32 = 3;
            posix_fadvise(
                self.file.as_raw_fd(),
                offset as i64,
                len as i64,
                POSIX_FADV_WILLNEED,
            );
        }
    }
    // Populate the Linux page cache before READY. A large WILLNEED hint
    // alone can be capped by the device's read-ahead limit. Keep the
    // scratch space fixed and bound startup work even for larger graphs.
    #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
    fn warm_index(&self, index: &Index) {
        use std::os::unix::fs::FileExt;
        let mut buf = vec![0; 128 * 1024];
        let end = index.entries + 8 * index.rows + 4;
        let len = (end - index.groups).min(64 * 1024 * 1024);
        for offset in (0..len).step_by(buf.len()) {
            let size = buf.len().min(len - offset);
            if self
                .file
                .read_exact_at(&mut buf[..size], (index.groups + offset) as u64)
                .is_err()
            {
                // Warming is optional. The validated mapping serves all reads.
                break;
            }
        }
    }
    fn bytes(&self) -> &[u8] {
        unsafe { std::slice::from_raw_parts(self.ptr as *const u8, self.len) }
    }
}
impl Drop for Mapping {
    fn drop(&mut self) {
        unsafe {
            munmap(self.ptr, self.len);
        }
    }
}
// Limit how many vertices we read ahead, even on very large frontiers.
const BATCH: usize = 64;

#[derive(Clone, Copy)]
struct Index {
    base: usize,
    groups: usize,
    entries: usize,
    rows: usize,
}

enum Layout {
    Legacy(usize),
    Indexed([Index; 2]),
}

struct Graph {
    map: Mapping,
    n: usize,
    external_n: usize,
    dense_ids: Option<usize>,
    m: usize,
    layout: Layout,
}

fn word(data: &[u8], p: usize) -> u32 {
    u32::from_le_bytes(data[p..p + 4].try_into().unwrap())
}

impl Graph {
    fn new(path: &str) -> io::Result<Self> {
        let map = Mapping::open(path)?;
        let d = map.bytes();
        let dense = d.starts_with(b"\0\0\0\0SDW3");
        let indexed = dense || d.starts_with(b"\0\0\0\0SDW2");
        let header = if indexed { 8 } else { 0 };
        if d.len() < header + 8 {
            return Err(io::Error::other("short graph"));
        }
        let external_n = word(d, header) as usize;
        let m = word(d, header + 4) as usize;
        let (n, dense_ids, index_start) = if dense {
            if d.len() < 20 {
                return Err(io::Error::other("short graph"));
            }
            let n = word(d, 16) as usize;
            let end = 20usize
                .checked_add(
                    4usize
                        .checked_mul(n)
                        .ok_or_else(|| io::Error::other("invalid graph header"))?,
                )
                .ok_or_else(|| io::Error::other("invalid graph header"))?;
            if external_n == 0 || n > external_n || n > 2 * m || (m > 0 && n == 0) || end > d.len()
            {
                return Err(io::Error::other("invalid graph header"));
            }
            // Binary search can silently miss a page if even an unvisited pair is inverted.
            map.prefetch(20, end - 20);
            let mut previous = None;
            for p in (20..end).step_by(4) {
                let id = word(d, p);
                if id as usize >= external_n || previous.is_some_and(|last| last >= id) {
                    return Err(io::Error::other("invalid dense IDs"));
                }
                previous = Some(id);
            }
            (n, Some(20), end)
        } else {
            (external_n, None, 16)
        };
        let layout = if indexed {
            let mut pos = index_start;
            let mut read_index = || -> io::Result<Index> {
                if (!dense && n == 0) || pos + 8 > d.len() {
                    return Err(io::Error::other("invalid graph header"));
                }
                let size = word(d, pos) as usize;
                let rows = word(d, pos + 4) as usize;
                let base = pos + 8;
                let groups = base + size;
                let entries = groups + 12 * n.div_ceil(64);
                pos = entries + 8 * rows + 4;
                if pos > d.len()
                    || rows > n.min(m)
                    || !(m..=5 * m).contains(&size)
                    || word(d, entries) != 0
                    || word(d, pos - 4) as usize != size
                {
                    return Err(io::Error::other("invalid graph index"));
                }
                Ok(Index {
                    base,
                    groups,
                    entries,
                    rows,
                })
            };
            let blocks = [read_index()?, read_index()?];
            if pos != d.len() {
                return Err(io::Error::other("invalid graph length"));
            }
            #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
            if dense {
                for index in &blocks {
                    map.warm_index(index);
                }
            }
            Layout::Indexed(blocks)
        } else {
            let width = [4, 8]
                .into_iter()
                .find(|size| d.len() == 8 + 2 * (size * (n + 1) + 4 * m))
                .ok_or_else(|| io::Error::other("invalid graph length"))?;
            Layout::Legacy(width)
        };
        Ok(Self {
            map,
            n,
            external_n,
            dense_ids,
            m,
            layout,
        })
    }

    fn original(&self, v: u32) -> u32 {
        if let Some(base) = self.dense_ids {
            let i = v as usize;
            assert!(i < self.n, "invalid dense ID");
            word(self.map.bytes(), base + 4 * i)
        } else {
            v
        }
    }

    fn dense(&self, id: u32) -> Option<u32> {
        if self.dense_ids.is_none() {
            return Some(id);
        }
        let (mut lo, mut hi) = (0, self.n);
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            match self.original(mid as u32).cmp(&id) {
                std::cmp::Ordering::Less => lo = mid + 1,
                std::cmp::Ordering::Greater => hi = mid,
                std::cmp::Ordering::Equal => return Some(mid as u32),
            }
        }
        None
    }

    // Each group covers 64 page IDs. Only set bits have a link-count entry.
    fn index_address(&self, dir: usize, v: u32) -> (usize, usize) {
        match &self.layout {
            Layout::Legacy(width) => (
                8 + dir * (width * (self.n + 1) + 4 * self.m) + width * v as usize,
                2 * width,
            ),
            // Validation also reads the next rank (or stops at the last group).
            Layout::Indexed(blocks) => (blocks[dir].groups + 12 * (v as usize / 64), 16),
        }
    }

    fn entry_address(&self, index: Index, p: usize, v: u32) -> Option<usize> {
        let data = self.map.bytes();
        let mask = u64::from_le_bytes(data[p + 4..p + 12].try_into().unwrap());
        // Check the group before treating a missing bit as an empty list.
        let rank = word(data, p) as usize;
        let next_rank = if p + 12 == index.entries {
            let used = (self.n - 1) % 64 + 1;
            assert!(used == 64 || mask >> used == 0, "invalid graph padding");
            index.rows
        } else {
            word(data, p + 12) as usize
        };
        assert!(
            (p != index.groups || rank == 0)
                && rank + mask.count_ones() as usize == next_rank
                && next_rank <= index.rows,
            "invalid graph rank"
        );
        let bit = 1u64 << (v % 64);
        if mask & bit == 0 {
            return None;
        }
        let row = rank + (mask & (bit - 1)).count_ones() as usize;
        Some(index.entries + 8 * row)
    }

    // Absolute byte bounds and degree. Frontier selection never decodes links.
    fn range(&self, dir: usize, v: u32) -> (usize, usize, usize) {
        let data = self.map.bytes();
        let (p, _) = self.index_address(dir, v);
        match &self.layout {
            Layout::Legacy(width) => {
                let offset = |i: usize| {
                    if *width == 4 {
                        word(data, i) as usize
                    } else {
                        u64::from_le_bytes(data[i..i + 8].try_into().unwrap()) as usize
                    }
                };
                let start = offset(p);
                let end = offset(p + width);
                assert!(start <= end && end <= self.m, "invalid graph offsets");
                let base = p + width * (self.n + 1 - v as usize);
                (base + 4 * start, base + 4 * end, end - start)
            }
            Layout::Indexed(blocks) => {
                let index = blocks[dir];
                let Some(entry) = self.entry_address(index, p, v) else {
                    return (0, 0, 0);
                };
                let start = index.base + word(data, entry) as usize;
                let degree = word(data, entry + 4) as usize;
                let end = index.base + word(data, entry + 8) as usize;
                assert!(
                    degree > 0
                        && degree <= self.m
                        && start + degree <= end
                        && end <= start + 5 * degree
                        && end <= index.groups,
                    "invalid graph entry"
                );
                (start, end, degree)
            }
        }
    }

    fn edge_count(&self, dir: usize, front: &[u32], limit: usize) -> usize {
        let mut count = 0;
        for batch in front.chunks(BATCH) {
            if batch.len() > 1 {
                for &v in batch {
                    let (p, len) = self.index_address(dir, v);
                    self.map.prefetch(p, len);
                }
                // The compact index has a second level. Once the group masks
                // are in flight, request each present row before reading any
                // degrees. The last four bytes are the next row's offset.
                #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
                if let Layout::Indexed(blocks) = &self.layout {
                    for &v in batch {
                        let (p, _) = self.index_address(dir, v);
                        if let Some(entry) = self.entry_address(blocks[dir], p, v) {
                            self.map.prefetch(entry, 12);
                        }
                    }
                }
            }
            for &v in batch {
                count += self.range(dir, v).2;
                if count > limit {
                    return count;
                }
            }
        }
        count
    }

    fn neighbors(&self, dir: usize, v: u32) -> impl Iterator<Item = u32> + '_ {
        let (mut pos, end, degree) = self.range(dir, v);
        let data = &self.map.bytes()[..end];
        let mut last = 0;
        (0..degree).map(move |i| {
            let id = match self.layout {
                Layout::Legacy(_) => {
                    let id = word(data, pos);
                    pos += 4;
                    id
                }
                Layout::Indexed(_) => {
                    let mut delta = 0u64;
                    let mut shift = 0;
                    loop {
                        assert!(shift <= 28, "invalid graph delta");
                        let byte = data[pos];
                        pos += 1;
                        delta |= ((byte & 127) as u64) << shift;
                        if byte < 128 {
                            break;
                        }
                        shift += 7;
                    }
                    assert!(i == 0 || delta > 0, "duplicate neighbor");
                    last = u32::try_from(last as u64 + delta).expect("graph delta overflow");
                    last
                }
            };
            assert!(
                (id as usize) < self.n && (i + 1 < degree || pos == end),
                "invalid neighbor list"
            );
            id
        })
    }
}
#[derive(Default)]
struct Vertex {
    depth: u32,
    // One-based index into the parent list. Zero marks the end of a chain.
    parent_head: u32,
}

#[derive(Default)]
struct Side {
    front: Vec<u32>,
    vertices: HashMap<u32, Vertex>,
    values: Vec<u32>,
    links: Vec<u32>,
}
impl Side {
    fn new(root: u32) -> Self {
        Self {
            front: vec![root],
            vertices: HashMap::from([(root, Vertex::default())]),
            ..Self::default()
        }
    }
    fn visit_paths(
        &self,
        v: u32,
        root: u32,
        current: &mut Vec<u32>,
        visit: &mut impl FnMut(&[u32]) -> fmt::Result,
    ) -> fmt::Result {
        current.push(v);
        if v == root {
            visit(current)?;
        } else {
            let mut entry = self.vertices[&v].parent_head;
            while entry > 0 {
                let i = entry as usize - 1;
                self.visit_paths(self.values[i], root, current, visit)?;
                entry = self.links[i];
            }
        }
        current.pop();
        Ok(())
    }
}
// Count the shorter frontier first. Ties still expand backward so the
// order of paths returned by the worker stays the same.
fn expand_forward(g: &Graph, forward: &[u32], backward: &[u32]) -> bool {
    if forward.len() <= backward.len() {
        let cost = g.edge_count(0, forward, usize::MAX);
        cost < g.edge_count(1, backward, cost)
    } else {
        let cost = g.edge_count(1, backward, usize::MAX);
        g.edge_count(0, forward, cost) < cost
    }
}

// Buffer only a complete response. Over-limit searches can then return a
// standalone error without leaving a partial line or restarting the worker.
struct Response {
    json: String,
    limit: usize,
}

impl fmt::Write for Response {
    fn write_str(&mut self, value: &str) -> fmt::Result {
        let needed = self.json.len() + value.len();
        if needed > self.limit {
            return Err(fmt::Error);
        }
        if needed > self.json.capacity() {
            let capacity = (2 * self.json.capacity()).min(self.limit).max(needed);
            self.json.reserve_exact(capacity - self.json.len());
        }
        self.json.push_str(value);
        Ok(())
    }
}

fn write_paths(g: &Graph, s: u32, t: u32, response: &mut Response) -> fmt::Result {
    if s == t {
        return write!(response, "[[{s}]]");
    }
    let (Some(s), Some(t)) = (g.dense(s), g.dense(t)) else {
        return response.write_str("[]");
    };
    let (mut a, mut b) = (Side::new(s), Side::new(t));
    while !a.front.is_empty() && !b.front.is_empty() {
        let (side, opposite, dir) = if expand_forward(g, &a.front, &b.front) {
            (&mut a, &b, 0)
        } else {
            (&mut b, &a, 1)
        };
        let opposite_depth = opposite.vertices[&opposite.front[0]].depth;
        let mut found = false;
        let mut next = Vec::new();
        let old = std::mem::take(&mut side.front);
        for batch in old.chunks(BATCH) {
            // Request only the chosen side's adjacency lists. Consume them
            // in their original order, regardless of when each read finishes.
            for &v in batch {
                let (start, end, _) = g.range(dir, v);
                g.map.prefetch(start, end - start);
            }
            for &v in batch {
                let depth = side.vertices[&v].depth + 1;
                for w in g.neighbors(dir, v) {
                    // Once the frontiers meet, finish this layer for every shortest
                    // path, but only record parents at the opposite frontier.
                    if opposite
                        .vertices
                        .get(&w)
                        .is_some_and(|entry| entry.depth == opposite_depth)
                    {
                        found = true;
                    } else if found {
                        continue;
                    }
                    let entry = match side.vertices.entry(w) {
                        Entry::Vacant(entry) => {
                            next.push(w);
                            entry.insert(Vertex {
                                depth,
                                parent_head: 0,
                            })
                        }
                        Entry::Occupied(entry) => entry.into_mut(),
                    };
                    if entry.depth == depth {
                        side.values.push(v);
                        side.links.push(entry.parent_head);
                        entry.parent_head = side.values.len() as u32;
                    }
                }
            }
        }
        side.front = next;
        if found && !b.front.is_empty() {
            let backward_depth = b.vertices[&b.front[0]].depth;
            response.write_char('[')?;
            let (mut left, mut right) = (Vec::new(), Vec::new());
            let mut separator = "";
            for &meeting in &a.front {
                if b.vertices
                    .get(&meeting)
                    .is_some_and(|entry| entry.depth == backward_depth)
                {
                    a.visit_paths(meeting, s, &mut left, &mut |prefix| {
                        b.visit_paths(meeting, t, &mut right, &mut |suffix| {
                            write!(response, "{separator}[")?;
                            let mut nodes = prefix.iter().rev().chain(&suffix[1..]);
                            write!(response, "{}", g.original(*nodes.next().unwrap()))?;
                            for node in nodes {
                                write!(response, ", {}", g.original(*node))?;
                            }
                            response.write_char(']')?;
                            separator = ", ";
                            Ok(())
                        })
                    })?;
                }
            }
            if !separator.is_empty() {
                return response.write_char(']');
            }
            response.json.clear();
        }
    }
    response.write_str("[]")
}

fn run() -> io::Result<()> {
    let args: Vec<_> = env::args().collect();
    if args.len() != 2 {
        return Err(io::Error::other("usage: worker graph"));
    }
    let limit = match env::var("SDOW_RUST_MAX_RESPONSE_BYTES") {
        Ok(value) => value.parse().map_err(io::Error::other)?,
        Err(env::VarError::NotPresent) => 16 * 1024 * 1024,
        Err(error) => return Err(io::Error::other(error)),
    };
    if !(64..=1024 * 1024 * 1024).contains(&limit) {
        return Err(io::Error::other("invalid response limit"));
    }
    let g = Graph::new(&args[1])?;
    let stdout = io::stdout();
    let mut out = stdout.lock();
    writeln!(out, "READY")?;
    out.flush()?;
    for line in io::stdin().lock().lines() {
        let line = line?;
        let pair: Vec<u32> = line
            .split_whitespace()
            .map(|v| v.parse())
            .collect::<Result<_, _>>()
            .map_err(io::Error::other)?;
        if pair.len() != 2 || pair.iter().any(|&v| v as usize >= g.external_n) {
            return Err(io::Error::other("invalid query"));
        }
        // Match the supervisor's byte limit, which includes the line ending.
        let mut response = Response {
            json: String::new(),
            limit: limit - 1,
        };
        match write_paths(&g, pair[0], pair[1], &mut response) {
            Ok(()) => writeln!(out, "{}", response.json)?,
            Err(fmt::Error) => writeln!(out, "RESPONSE_LIMIT")?,
        }
        out.flush()?;
    }
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("rust worker: {e}");
        std::process::exit(1);
    }
}
