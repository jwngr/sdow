//! Memory-mapped graph search with sparse distances and complete shortest paths.
use std::{
    collections::HashMap,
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

struct Graph {
    map: Mapping,
    n: usize,
    m: usize,
    offset_size: usize,
}
impl Graph {
    fn new(path: &str) -> io::Result<Self> {
        let map = Mapping::open(path)?;
        let d = map.bytes();
        if d.len() < 8 {
            return Err(io::Error::other("short graph"));
        }
        let n = u32::from_le_bytes(d[0..4].try_into().unwrap()) as usize;
        let m = u32::from_le_bytes(d[4..8].try_into().unwrap()) as usize;
        let offset_size = [4, 8].into_iter()
            .find(|size| d.len() == 8 + 2 * (size * (n + 1) + 4 * m))
            .ok_or_else(|| io::Error::other("invalid graph length"))?;
        Ok(Self { map, n, m, offset_size })
    }
    fn u32(&self, p: usize) -> u32 {
        u32::from_le_bytes(self.map.bytes()[p..p + 4].try_into().unwrap())
    }
    fn offset(&self, p: usize) -> usize {
        if self.offset_size == 4 {
            self.u32(p) as usize
        } else {
            u64::from_le_bytes(self.map.bytes()[p..p + 8].try_into().unwrap()) as usize
        }
    }
    fn block(&self, d: usize) -> usize {
        8 + d * (self.offset_size * (self.n + 1) + 4 * self.m)
    }
    // Read degrees in batches. When comparing frontiers, a partial sum
    // above the other side's total already proves which side is cheaper.
    fn edge_count(&self, dir: usize, front: &[u32], limit: usize) -> usize {
        let mut count = 0;
        for batch in front.chunks(BATCH) {
            // Two adjacent offsets give each vertex's degree. Defer reading
            // the actual links until we know which frontier to expand.
            if batch.len() > 1 {
                for &v in batch {
                    self.map.prefetch(self.block(dir) + self.offset_size * v as usize, 2 * self.offset_size);
                }
            }
            for &v in batch {
                let (start, end, _) = self.range(dir, v);
                count += end - start;
                if count > limit {
                    return count;
                }
            }
        }
        count
    }
    fn range(&self, d: usize, v: u32) -> (usize, usize, usize) {
        let b = self.block(d);
        let i = v as usize;
        let start = self.offset(b + self.offset_size * i);
        let end = self.offset(b + self.offset_size * (i + 1));
        assert!(start <= end && end <= self.m, "invalid graph offsets");
        (start, end, b + self.offset_size * (self.n + 1))
    }
}
#[derive(Default)]
struct Side {
    front: Vec<u32>,
    dist: HashMap<u32, u32>,
    heads: HashMap<u32, u32>,
    values: Vec<u32>,
    links: Vec<u32>,
}
impl Side {
    fn new(root: u32) -> Self {
        Self {
            front: vec![root],
            dist: HashMap::from([(root, 0)]),
            ..Self::default()
        }
    }
    fn add_parent(&mut self, child: u32, parent: u32) {
        self.values.push(parent);
        self.links.push(*self.heads.get(&child).unwrap_or(&0));
        self.heads.insert(child, self.values.len() as u32);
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
            let mut entry = *self.heads.get(&v).unwrap_or(&0);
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
    let (mut a, mut b) = (Side::new(s), Side::new(t));
    while !a.front.is_empty() && !b.front.is_empty() {
        let (side, opposite, dir) = if expand_forward(g, &a.front, &b.front) {
            (&mut a, &b, 0)
        } else {
            (&mut b, &a, 1)
        };
        let opposite_depth = opposite.dist[&opposite.front[0]];
        let mut found = false;
        let mut next = Vec::new();
        let old = std::mem::take(&mut side.front);
        for batch in old.chunks(BATCH) {
            // Request only the chosen side's adjacency lists. Consume them
            // in their original order, regardless of when each read finishes.
            for &v in batch {
                let (x, y, base) = g.range(dir, v);
                g.map.prefetch(base + 4 * x, 4 * (y - x));
            }
            for &v in batch {
                let (x, y, base) = g.range(dir, v);
                let depth = side.dist[&v] + 1;
                for e in x..y {
                    let w = g.u32(base + 4 * e);
                    assert!((w as usize) < g.n);
                    // Once the frontiers meet, finish this layer for every shortest
                    // path, but only record parents at the opposite frontier.
                    if opposite.dist.get(&w) == Some(&opposite_depth) {
                        found = true;
                    } else if found {
                        continue;
                    }
                    let old = side.dist.get(&w).copied();
                    if old.is_none() {
                        side.dist.insert(w, depth);
                        next.push(w);
                    }
                    if old.is_none() || old == Some(depth) {
                        side.add_parent(w, v);
                    }
                }
            }
        }
        side.front = next;
        if found && !b.front.is_empty() {
            let backward_depth = b.dist[&b.front[0]];
            response.write_char('[')?;
            let (mut left, mut right) = (Vec::new(), Vec::new());
            let mut separator = "";
            for &meeting in &a.front {
                if b.dist.get(&meeting) == Some(&backward_depth) {
                    a.visit_paths(meeting, s, &mut left, &mut |prefix| {
                        b.visit_paths(meeting, t, &mut right, &mut |suffix| {
                            write!(response, "{separator}[")?;
                            let mut nodes = prefix.iter().rev().chain(&suffix[1..]);
                            write!(response, "{}", nodes.next().unwrap())?;
                            for node in nodes {
                                write!(response, ", {node}")?;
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
        if pair.len() != 2 || pair.iter().any(|&v| v as usize >= g.n) {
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
