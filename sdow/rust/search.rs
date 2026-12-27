//! Memory-mapped graph search with sparse distances and complete shortest paths.
use std::{
    collections::HashMap,
    env,
    ffi::c_void,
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
        if d.len() != 8 + 2 * (8 * (n + 1) + 4 * m) {
            return Err(io::Error::other("invalid graph length"));
        }
        Ok(Self { map, n, m })
    }
    fn u32(&self, p: usize) -> u32 {
        u32::from_le_bytes(self.map.bytes()[p..p + 4].try_into().unwrap())
    }
    fn u64(&self, p: usize) -> usize {
        u64::from_le_bytes(self.map.bytes()[p..p + 8].try_into().unwrap()) as usize
    }
    fn block(&self, d: usize) -> usize {
        8 + d * (8 * (self.n + 1) + 4 * self.m)
    }
    // Read degrees in batches. When comparing frontiers, a partial sum
    // above the other side's total already proves which side is cheaper.
    fn edge_count(&self, dir: usize, front: &[u32], limit: usize) -> usize {
        let mut count = 0;
        for batch in front.chunks(BATCH) {
            // Two adjacent u64 offsets give each vertex's degree. Defer reading
            // the actual links until we know which frontier to expand.
            if batch.len() > 1 {
                for &v in batch {
                    self.map.prefetch(self.block(dir) + 8 * v as usize, 16);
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
        let start = self.u64(b + 8 * i);
        let end = self.u64(b + 8 * (i + 1));
        assert!(start <= end && end <= self.m, "invalid graph offsets");
        (start, end, b + 8 * (self.n + 1))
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
    fn collect(&self, v: u32, root: u32, current: &mut Vec<u32>, out: &mut Vec<Vec<u32>>) {
        current.push(v);
        if v == root {
            out.push(current.clone());
        } else {
            let mut entry = *self.heads.get(&v).unwrap_or(&0);
            while entry > 0 {
                let i = entry as usize - 1;
                self.collect(self.values[i], root, current, out);
                entry = self.links[i];
            }
        }
        current.pop();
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

fn paths(g: &Graph, s: u32, t: u32) -> Vec<Vec<u32>> {
    if s == t {
        return vec![vec![s]];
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
            let mut results = Vec::new();
            for &meeting in &a.front {
                if b.dist.get(&meeting) == Some(&backward_depth) {
                    let (mut left, mut right, mut current) = (Vec::new(), Vec::new(), Vec::new());
                    a.collect(meeting, s, &mut current, &mut left);
                    b.collect(meeting, t, &mut current, &mut right);
                    for l in &left {
                        for r in &right {
                            let mut path: Vec<u32> = l.iter().rev().copied().collect();
                            path.extend_from_slice(&r[1..]);
                            results.push(path);
                        }
                    }
                }
            }
            if !results.is_empty() {
                return results;
            }
        }
    }
    Vec::new()
}
fn run() -> io::Result<()> {
    let args: Vec<_> = env::args().collect();
    if args.len() != 2 {
        return Err(io::Error::other("usage: worker graph"));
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
        writeln!(out, "{:?}", paths(&g, pair[0], pair[1]))?;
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
