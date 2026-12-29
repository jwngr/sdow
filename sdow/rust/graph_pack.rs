//! Build an SDW3 graph from mapped little-endian edge keys.
//!
//! `sort TEMP_DIR` reads u64 `(source << 32) | target` keys from stdin and
//! writes sorted, unique keys to stdout. Temporary runs are delta-varint
//! encoded. `pack NODE_COUNT EDGES.bin GRAPH.bin` writes the current dense
//! indexed graph format from a sorted edge file.
#[path = "dump_prepare.rs"]
#[allow(dead_code)]
#[rustfmt::skip]
mod dump_prepare;
use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::env;
use std::ffi::CString;
use std::fs::{self, File};
use std::io::{self, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

#[link(name = "sqlite3")]
unsafe extern "C" {
    fn sqlite3_open_v2(
        filename: *const i8,
        db: *mut *mut Sqlite,
        flags: i32,
        vfs: *const i8,
    ) -> i32;
    fn sqlite3_close(db: *mut Sqlite) -> i32;
    fn sqlite3_prepare_v2(
        db: *mut Sqlite,
        sql: *const i8,
        n: i32,
        stmt: *mut *mut Statement,
        tail: *mut *const i8,
    ) -> i32;
    fn sqlite3_step(stmt: *mut Statement) -> i32;
    fn sqlite3_column_int64(stmt: *mut Statement, column: i32) -> i64;
    fn sqlite3_finalize(stmt: *mut Statement) -> i32;
}
#[repr(C)]
struct Sqlite {
    _opaque: [u8; 0],
}
#[repr(C)]
struct Statement {
    _opaque: [u8; 0],
}
const SQLITE_OK: i32 = 0;
const SQLITE_ROW: i32 = 100;
const SQLITE_DONE: i32 = 101;

const CHUNK_KEYS: usize = 8 * 1024 * 1024;
const FAN_IN: usize = 32;
const DEFAULT_REVERSE_WORDS: usize = 1 << 28;
const MAX_REVERSE_WORDS: usize = 1 << 28;

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn page_id_limit() -> io::Result<u32> {
    match env::var("SDOW_DUMP_PREPARE_MAX_PAGE_ID") {
        Ok(value) => value
            .parse()
            .map_err(|_| invalid("SDOW_DUMP_PREPARE_MAX_PAGE_ID must be a u32")),
        Err(env::VarError::NotPresent) => Ok(100_000_000),
        Err(_) => Err(invalid(
            "SDOW_DUMP_PREPARE_MAX_PAGE_ID is not valid Unicode",
        )),
    }
}

fn read_u64<R: Read>(r: &mut R) -> io::Result<Option<u64>> {
    let mut bytes = [0; 8];
    let mut used = 0;
    while used < 8 {
        let n = r.read(&mut bytes[used..])?;
        if n == 0 {
            return if used == 0 {
                Ok(None)
            } else {
                Err(invalid("partial edge key"))
            };
        }
        used += n;
    }
    Ok(Some(u64::from_le_bytes(bytes)))
}

fn write_varint<W: Write>(w: &mut W, mut value: u64) -> io::Result<()> {
    while value >= 128 {
        w.write_all(&[((value as u8) & 127) | 128])?;
        value >>= 7;
    }
    w.write_all(&[value as u8])
}

fn read_varint<R: Read>(r: &mut R) -> io::Result<Option<u64>> {
    let mut value = 0u64;
    for shift in (0..=63).step_by(7) {
        let mut byte = [0];
        if r.read(&mut byte)? == 0 {
            return if shift == 0 {
                Ok(None)
            } else {
                Err(invalid("truncated sort run"))
            };
        }
        if shift == 63 && byte[0] > 1 {
            return Err(invalid("invalid sort run varint"));
        }
        value |= u64::from(byte[0] & 127) << shift;
        if byte[0] < 128 {
            return Ok(Some(value));
        }
    }
    Err(invalid("invalid sort run varint"))
}

struct RunReader {
    input: BufReader<File>,
    previous: u64,
    first: bool,
}
impl RunReader {
    fn open(path: &Path) -> io::Result<Self> {
        Ok(Self {
            input: BufReader::with_capacity(256 * 1024, File::open(path)?),
            previous: 0,
            first: true,
        })
    }
    fn next(&mut self) -> io::Result<Option<u64>> {
        let Some(delta) = read_varint(&mut self.input)? else {
            return Ok(None);
        };
        let value = if self.first {
            delta
        } else {
            self.previous
                .checked_add(delta)
                .ok_or_else(|| invalid("sort run key overflow"))?
        };
        if !self.first && value <= self.previous {
            return Err(invalid("non-increasing sort run"));
        }
        self.previous = value;
        self.first = false;
        Ok(Some(value))
    }
}

fn write_run(path: &Path, values: &mut Vec<u64>) -> io::Result<()> {
    values.sort_unstable();
    let mut output = BufWriter::with_capacity(
        1024 * 1024,
        File::options().write(true).create_new(true).open(path)?,
    );
    let mut previous = 0;
    let mut first = true;
    values.dedup();
    for value in values.iter().copied() {
        let delta = if first { value } else { value - previous };
        write_varint(&mut output, delta)?;
        previous = value;
        first = false;
    }
    output.flush()
}

fn merge_runs(paths: &[PathBuf], output: &mut dyn Write) -> io::Result<()> {
    let mut readers: Vec<_> = paths
        .iter()
        .map(|p| RunReader::open(p))
        .collect::<io::Result<_>>()?;
    let mut heap = BinaryHeap::new();
    for (i, reader) in readers.iter_mut().enumerate() {
        if let Some(key) = reader.next()? {
            heap.push(Reverse((key, i)));
        }
    }
    let mut previous = None;
    while let Some(Reverse((key, i))) = heap.pop() {
        if previous != Some(key) {
            output.write_all(&key.to_le_bytes())?;
            previous = Some(key);
        }
        if let Some(next) = readers[i].next()? {
            heap.push(Reverse((next, i)));
        }
    }
    Ok(())
}

fn merge_to_run(paths: &[PathBuf], path: &Path) -> io::Result<()> {
    let mut readers: Vec<_> = paths
        .iter()
        .map(|p| RunReader::open(p))
        .collect::<io::Result<_>>()?;
    let mut heap = BinaryHeap::new();
    for (i, reader) in readers.iter_mut().enumerate() {
        if let Some(key) = reader.next()? {
            heap.push(Reverse((key, i)));
        }
    }
    let mut output = BufWriter::with_capacity(
        1024 * 1024,
        File::options().write(true).create_new(true).open(path)?,
    );
    let mut previous = None;
    while let Some(Reverse((key, i))) = heap.pop() {
        if previous != Some(key) {
            let delta = previous.map_or(key, |p| key - p);
            write_varint(&mut output, delta)?;
            previous = Some(key);
        }
        if let Some(next) = readers[i].next()? {
            heap.push(Reverse((next, i)));
        }
    }
    output.flush()?;
    for input in paths {
        fs::remove_file(input)?;
    }
    Ok(())
}

fn sort_stream(dir: &Path) -> io::Result<()> {
    fs::create_dir(dir)?;
    let result = (|| -> io::Result<()> {
        let chunk = env::var("SDOW_GRAPH_SORT_CHUNK_KEYS")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or(CHUNK_KEYS)
            .clamp(1, CHUNK_KEYS);
        let stdin = io::stdin();
        let mut input = BufReader::with_capacity(1024 * 1024, stdin.lock());
        let mut runs = Vec::new();
        let mut serial = 0u64;
        loop {
            let mut values = Vec::with_capacity(chunk);
            while values.len() < chunk {
                match read_u64(&mut input)? {
                    Some(value) => values.push(value),
                    None => break,
                }
            }
            if values.is_empty() {
                break;
            }
            let path = dir.join(format!("run-{serial:08}"));
            serial += 1;
            write_run(&path, &mut values)?;
            runs.push(path);
        }
        merge_passes(dir, &mut runs, &mut serial)?;
        let stdout = io::stdout();
        let mut output = BufWriter::with_capacity(1024 * 1024, stdout.lock());
        merge_runs(&runs, &mut output)?;
        output.flush()?;
        for run in runs {
            fs::remove_file(run)?;
        }
        Ok(())
    })();
    if dir.exists() {
        fs::remove_dir_all(dir)?;
    }
    result
}

fn merge_passes(dir: &Path, runs: &mut Vec<PathBuf>, serial: &mut u64) -> io::Result<()> {
    while runs.len() > FAN_IN {
        let mut next = Vec::new();
        for group in runs.chunks(FAN_IN) {
            if group.len() == 1 {
                next.push(group[0].clone());
                continue;
            }
            let path = dir.join(format!("run-{:08}", *serial));
            *serial += 1;
            merge_to_run(group, &path)?;
            next.push(path);
        }
        *runs = next;
    }
    Ok(())
}

struct GraphWriter {
    output: BufWriter<File>,
}
impl GraphWriter {
    fn new(path: &Path) -> io::Result<Self> {
        Ok(Self {
            output: BufWriter::with_capacity(
                1024 * 1024,
                File::options().write(true).create_new(true).open(path)?,
            ),
        })
    }
    fn pos(&mut self) -> io::Result<u64> {
        self.output.flush()?;
        self.output.get_ref().stream_position()
    }
    fn seek(&mut self, pos: u64) -> io::Result<()> {
        self.output.flush()?;
        self.output.get_mut().seek(SeekFrom::Start(pos))?;
        Ok(())
    }
    fn u32(&mut self, x: u32) -> io::Result<()> {
        self.output.write_all(&x.to_le_bytes())
    }
    fn u64(&mut self, x: u64) -> io::Result<()> {
        self.output.write_all(&x.to_le_bytes())
    }
    fn bytes(&mut self, bytes: &[u8]) -> io::Result<()> {
        self.output.write_all(bytes)
    }
}

struct DirectionWriter<'a> {
    out: &'a mut GraphWriter,
    header: u64,
    payload: u64,
    nodes: u32,
    masks: Vec<u64>,
    entries: Vec<(u32, u32)>,
    size: u64,
    current: Option<u32>,
    emitted: u64,
    buffer: Vec<u8>,
    row: Option<(u32, u32, u32)>,
}
impl<'a> DirectionWriter<'a> {
    fn new(out: &'a mut GraphWriter, nodes: u32) -> io::Result<Self> {
        let header = out.pos()?;
        out.u32(0)?;
        out.u32(0)?;
        Ok(Self {
            out,
            header,
            payload: header + 8,
            nodes,
            masks: vec![0; nodes.div_ceil(64) as usize],
            entries: Vec::new(),
            size: 0,
            current: None,
            emitted: 0,
            buffer: Vec::with_capacity(1024 * 1024),
            row: None,
        })
    }
    fn begin_row(&mut self, node: u32) -> io::Result<()> {
        if node >= self.nodes || self.current.is_some_and(|old| old >= node) {
            return Err(invalid("graph rows are not strictly ordered"));
        }
        self.current = Some(node);
        self.masks[(node / 64) as usize] |= 1u64 << (node % 64);
        let start = u32::try_from(self.size + self.buffer.len() as u64)
            .map_err(|_| invalid("edge payload exceeds 32-bit offsets"))?;
        self.row = Some((start, 0, 0));
        Ok(())
    }
    fn add_neighbor(&mut self, neighbor: u32) -> io::Result<()> {
        if neighbor >= self.nodes {
            return Err(invalid("neighbor exceeds graph range"));
        }
        let (start, degree, last) = self
            .row
            .ok_or_else(|| invalid("neighbor added outside row"))?;
        if degree != 0 && neighbor <= last {
            return Err(invalid("neighbors are not strictly ordered"));
        }
        let mut delta = neighbor - last;
        while delta >= 128 {
            self.buffer.push((delta as u8 & 127) | 128);
            delta >>= 7;
        }
        self.buffer.push(delta as u8);
        let degree = degree
            .checked_add(1)
            .ok_or_else(|| invalid("node degree overflow"))?;
        self.row = Some((start, degree, neighbor));
        self.emitted += 1;
        if self.buffer.len() >= 1024 * 1024 {
            self.size += self.buffer.len() as u64;
            self.out.bytes(&self.buffer)?;
            self.buffer.clear();
        }
        if !self.buffer.is_empty() && self.buffer.len() as u64 + self.size >= u32::MAX as u64 {
            return Err(invalid("edge payload exceeds 32-bit offsets"));
        }
        Ok(())
    }
    fn end_row(&mut self) -> io::Result<()> {
        let (start, degree, _) = self
            .row
            .take()
            .ok_or_else(|| invalid("row ended before it began"))?;
        self.entries.push((start, degree));
        Ok(())
    }
    fn add_row(&mut self, node: u32, neighbors: &[u32]) -> io::Result<()> {
        self.begin_row(node)?;
        for &neighbor in neighbors {
            self.add_neighbor(neighbor)?;
        }
        self.end_row()
    }
    fn finish(mut self) -> io::Result<(u64, u32)> {
        self.size += self.buffer.len() as u64;
        self.out.bytes(&self.buffer)?;
        if self.size > u32::MAX as u64 {
            return Err(invalid("edge payload exceeds 32-bit offsets"));
        }
        let mut rank = 0u32;
        for mask in &self.masks {
            self.out.u32(rank)?;
            self.out.u64(*mask)?;
            rank = rank
                .checked_add(mask.count_ones())
                .ok_or_else(|| invalid("row count overflow"))?;
        }
        if rank as usize != self.entries.len() {
            return Err(invalid("sparse index row count mismatch"));
        }
        for (start, degree) in &self.entries {
            self.out.u32(*start)?;
            self.out.u32(*degree)?;
        }
        self.out.u32(self.size as u32)?;
        let end = self.out.pos()?;
        self.out.seek(self.header)?;
        self.out.u32(self.size as u32)?;
        self.out.u32(rank)?;
        self.out.seek(end)?;
        Ok((self.payload, rank))
    }
}

fn read_delta<R: Read>(r: &mut R) -> io::Result<u32> {
    let mut result = 0u64;
    for shift in (0..35).step_by(7) {
        let mut byte = [0];
        r.read_exact(&mut byte)?;
        result |= u64::from(byte[0] & 127) << shift;
        if byte[0] < 128 {
            return u32::try_from(result).map_err(|_| invalid("invalid graph delta"));
        }
    }
    Err(invalid("invalid graph delta"))
}

fn pack_graph_inner(nodes: u32, edges: &Path, graph: &Path) -> io::Result<()> {
    let limit = page_id_limit()?;
    if u64::from(nodes) > u64::from(limit) + 1 {
        return Err(invalid(&format!("page ID range {nodes} exceeds SDOW_DUMP_PREPARE_MAX_PAGE_ID ({limit}); raise the limit only after checking available memory")));
    }
    let metadata = fs::metadata(edges)?;
    let original_modified = metadata.modified().ok();
    if metadata.len() % 8 != 0 {
        return Err(invalid("edge file has a partial key"));
    }
    let edge_count = u32::try_from(metadata.len() / 8)
        .map_err(|_| invalid("too many edges for graph format"))?;
    if nodes == 0 {
        return Err(invalid("graph requires a nonempty page ID range"));
    }
    let mut present = vec![0u8; nodes as usize];
    {
        let mut input = BufReader::with_capacity(1024 * 1024, File::open(edges)?);
        let mut previous = None;
        while let Some(key) = read_u64(&mut input)? {
            if previous.is_some_and(|p| p >= key) {
                return Err(invalid("edge file must be sorted and unique"));
            }
            previous = Some(key);
            let source = (key >> 32) as u32;
            let target = key as u32;
            if source >= nodes || target >= nodes {
                return Err(invalid("invalid edge endpoint"));
            }
            present[source as usize] = 1;
            present[target as usize] = 1;
        }
    }
    let active_count = present.iter().filter(|&&x| x != 0).count();
    let active = u32::try_from(active_count).map_err(|_| invalid("too many active nodes"))?;
    if active > edge_count.saturating_mul(2) {
        return Err(invalid("active node count exceeds edge bound"));
    }
    let mut mapping = vec![0u32; nodes as usize];
    let mut ids = Vec::with_capacity(active_count);
    for (external, used) in present.into_iter().enumerate() {
        if used != 0 {
            mapping[external] = ids.len() as u32 + 1;
            ids.push(external as u32);
        }
    }
    let mut incoming = vec![0u32; active_count];
    let mut outgoing = vec![0u32; active_count];
    {
        let mut input = BufReader::with_capacity(1024 * 1024, File::open(edges)?);
        while let Some(key) = read_u64(&mut input)? {
            let source = (key >> 32) as usize;
            let target = key as u32 as usize;
            let a = mapping
                .get(source)
                .copied()
                .unwrap_or(0)
                .checked_sub(1)
                .ok_or_else(|| invalid("source missing from active map"))?
                as usize;
            let b = mapping
                .get(target)
                .copied()
                .unwrap_or(0)
                .checked_sub(1)
                .ok_or_else(|| invalid("target missing from active map"))?
                as usize;
            outgoing[a] = outgoing[a]
                .checked_add(1)
                .ok_or_else(|| invalid("node outdegree overflow"))?;
            incoming[b] = incoming[b]
                .checked_add(1)
                .ok_or_else(|| invalid("node indegree overflow"))?;
        }
    }
    let mut out = GraphWriter::new(graph)?;
    out.u32(0)?;
    out.bytes(b"SDW3")?;
    out.u32(nodes)?;
    out.u32(edge_count)?;
    out.u32(active)?;
    for id in &ids {
        out.u32(*id)?;
    }
    let forward_payload;
    {
        let input = BufReader::with_capacity(1024 * 1024, File::open(edges)?);
        struct Mapped<'a> {
            input: BufReader<File>,
            map: &'a [u32],
            previous: Option<u64>,
        }
        impl Read for Mapped<'_> {
            fn read(&mut self, output: &mut [u8]) -> io::Result<usize> {
                let mut written = 0;
                while written + 8 <= output.len() {
                    let Some(key) = read_u64(&mut self.input)? else {
                        break;
                    };
                    if self.previous.is_some_and(|p| p >= key) {
                        return Err(invalid("edge file must be sorted and unique"));
                    }
                    self.previous = Some(key);
                    let a = (key >> 32) as usize;
                    let b = key as u32 as usize;
                    let (Some(&ma), Some(&mb)) = (self.map.get(a), self.map.get(b)) else {
                        return Err(invalid("edge endpoint out of range"));
                    };
                    if ma == 0 || mb == 0 {
                        return Err(invalid("edge endpoint missing from active map"));
                    }
                    let da = ma - 1;
                    let db = mb - 1;
                    output[written..written + 8]
                        .copy_from_slice(&((u64::from(da) << 32) | u64::from(db)).to_le_bytes());
                    written += 8;
                }
                Ok(written)
            }
        }
        let mut mapped = Mapped {
            input,
            map: &mapping,
            previous: None,
        };
        let mut forward_writer = DirectionWriter::new(&mut out, active)?;
        let mut current_node = None;
        while let Some(key) = read_u64(&mut mapped)? {
            let node = (key >> 32) as u32;
            let neighbor = key as u32;
            if current_node.is_some_and(|old| old != node) {
                forward_writer.end_row()?;
            }
            if current_node != Some(node) {
                forward_writer.begin_row(node)?;
                current_node = Some(node);
            }
            forward_writer.add_neighbor(neighbor)?;
        }
        if current_node.is_some() {
            forward_writer.end_row()?;
        }
        let (payload, rows) = forward_writer.finish()?;
        if u64::from(rows) > u64::from(edge_count)
            || incoming.iter().map(|&x| u64::from(x)).sum::<u64>() != u64::from(edge_count)
        {
            return Err(invalid("graph degree totals disagree"));
        }
        forward_payload = payload;
        drop(mapped);
        let end = out.pos()?;
        out.seek(12)?;
        out.u32(edge_count)?;
        out.seek(end)?;
    }
    let mut reverse_writer = DirectionWriter::new(&mut out, active)?;
    let reverse_words = env::var("SDOW_GRAPH_REVERSE_WORDS")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(DEFAULT_REVERSE_WORDS)
        .clamp(1, MAX_REVERSE_WORDS);
    let mut lo = 0usize;
    while lo < active_count {
        let mut hi = lo;
        let mut capacity = 0usize;
        let mut offsets = Vec::new();
        while hi < active_count
            && capacity
                .checked_add(incoming[hi] as usize)
                .is_some_and(|n| n <= reverse_words)
        {
            offsets.push(capacity);
            capacity += incoming[hi] as usize;
            hi += 1;
        }
        if hi == lo {
            // One very high-degree destination exceeds the scratch slice. Read
            // the forward lists again and stream this reverse row directly.
            let target = lo;
            reverse_writer.begin_row(target as u32)?;
            let mut graph_input = BufReader::with_capacity(1024 * 1024, File::open(graph)?);
            graph_input.seek(SeekFrom::Start(forward_payload))?;
            for source in 0..active_count {
                let mut destination = 0u32;
                for _ in 0..outgoing[source] {
                    destination = destination
                        .checked_add(read_delta(&mut graph_input)?)
                        .ok_or_else(|| invalid("forward delta overflow"))?;
                    if destination as usize == target {
                        reverse_writer.add_neighbor(source as u32)?;
                    }
                }
            }
            reverse_writer.end_row()?;
            lo += 1;
            continue;
        }
        let mut from = vec![0u32; capacity];
        let mut cursor = offsets.clone();
        let mut graph_input = BufReader::with_capacity(1024 * 1024, File::open(graph)?);
        graph_input.seek(SeekFrom::Start(forward_payload))?;
        for source in 0..active_count {
            let mut target = 0u32;
            for _ in 0..outgoing[source] {
                target = target
                    .checked_add(read_delta(&mut graph_input)?)
                    .ok_or_else(|| invalid("forward delta overflow"))?;
                let target_index = target as usize;
                if target_index >= lo && target_index < hi {
                    let slot = cursor[target_index - lo];
                    from[slot] = source as u32;
                    cursor[target_index - lo] += 1;
                }
            }
        }
        for target in lo..hi {
            let begin = offsets[target - lo];
            let end = begin + incoming[target] as usize;
            if cursor[target - lo] != end {
                return Err(invalid("reverse transpose count mismatch"));
            }
            if begin != end {
                reverse_writer.add_row(target as u32, &from[begin..end])?;
            }
        }
        lo = hi;
    }
    let (_, reverse_rows) = reverse_writer.finish()?;
    if u64::from(reverse_rows) > u64::from(edge_count) {
        return Err(invalid("reverse row count exceeds edges"));
    }
    let final_metadata = fs::metadata(edges)?;
    if final_metadata.len() != metadata.len()
        || (original_modified.is_some() && final_metadata.modified().ok() != original_modified)
    {
        return Err(invalid("edge file changed while packing"));
    }
    out.output.flush()?;
    out.output.get_ref().sync_all()?;
    Ok(())
}

fn pack_graph(nodes: u32, edges: &Path, graph: &Path) -> io::Result<()> {
    if graph.exists() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            format!("graph output already exists: {}", graph.display()),
        ));
    }
    let name = graph
        .file_name()
        .ok_or_else(|| invalid("graph output has no file name"))?
        .to_string_lossy();
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let temporary = graph.with_file_name(format!(".{name}.tmp-{}-{nonce}", std::process::id()));
    let result = pack_graph_inner(nodes, edges, &temporary);
    if let Err(error) = result {
        let _ = fs::remove_file(&temporary);
        return Err(error);
    }
    // A hard link publishes atomically and fails if another writer created the
    // destination after the initial existence check.
    if let Err(error) = fs::hard_link(&temporary, graph) {
        let _ = fs::remove_file(&temporary);
        return Err(error);
    }
    fs::remove_file(&temporary)?;
    let parent = graph
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    File::open(parent)?.sync_all()?;
    Ok(())
}

struct Database(*mut Sqlite);
impl Database {
    fn open(path: &Path) -> io::Result<Self> {
        let path = CString::new(path.to_string_lossy().as_bytes())
            .map_err(|_| invalid("SQLite path contains NUL"))?;
        let mut db = std::ptr::null_mut();
        let rc = unsafe { sqlite3_open_v2(path.as_ptr(), &mut db, 1, std::ptr::null()) };
        if rc == SQLITE_OK {
            Ok(Self(db))
        } else {
            if !db.is_null() {
                unsafe {
                    sqlite3_close(db);
                }
            }
            Err(io::Error::other(format!(
                "could not open stage database (SQLite {rc})"
            )))
        }
    }
    fn query(&self, sql: &str, mut row: impl FnMut(&[i64]) -> io::Result<()>) -> io::Result<()> {
        let sql = CString::new(sql).map_err(|_| invalid("SQLite query contains NUL"))?;
        let mut statement = std::ptr::null_mut();
        let rc = unsafe {
            sqlite3_prepare_v2(
                self.0,
                sql.as_ptr(),
                -1,
                &mut statement,
                std::ptr::null_mut(),
            )
        };
        if rc != SQLITE_OK {
            return Err(io::Error::other(format!(
                "could not prepare stage query (SQLite {rc})"
            )));
        }
        let mut result = Ok(());
        loop {
            let step = unsafe { sqlite3_step(statement) };
            if step == SQLITE_DONE {
                break;
            }
            if step != SQLITE_ROW {
                result = Err(io::Error::other(format!(
                    "stage query failed (SQLite {step})"
                )));
                break;
            }
            let values = [unsafe { sqlite3_column_int64(statement, 0) }, unsafe {
                sqlite3_column_int64(statement, 1)
            }];
            if let Err(error) = row(&values) {
                result = Err(error);
                break;
            }
        }
        unsafe {
            sqlite3_finalize(statement);
        }
        result
    }
    fn scalar(&self, sql: &str) -> io::Result<u32> {
        let mut value = None;
        self.query(sql, |row| {
            value = Some(row[0]);
            Ok(())
        })?;
        u32::try_from(value.unwrap_or(0)).map_err(|_| invalid("stage identifier exceeds u32"))
    }
}
impl Drop for Database {
    fn drop(&mut self) {
        unsafe {
            sqlite3_close(self.0);
        }
    }
}

fn stage_maps(stage: &Path) -> io::Result<(u32, Vec<u32>, Vec<u32>)> {
    let db = Database::open(stage)?;
    let max_page = db.scalar("SELECT COALESCE(MAX(id),0) FROM pages")?;
    if max_page == 0 {
        return Err(invalid("stage has no pages"));
    }
    let max_target = db.scalar("SELECT COALESCE(MAX(id),0) FROM target")?;
    let page_limit = page_id_limit()?;
    if max_page > page_limit {
        return Err(invalid(&format!("page ID {max_page} exceeds SDOW_DUMP_PREPARE_MAX_PAGE_ID ({page_limit}); raise the limit only after checking available memory")));
    }
    let target_limit = env::var("SDOW_GRAPH_MAX_TARGET_ID")
        .ok()
        .map(|value| {
            value
                .parse::<u32>()
                .map_err(|_| invalid("SDOW_GRAPH_MAX_TARGET_ID must be a u32"))
        })
        .transpose()?
        .unwrap_or(150_000_000);
    if max_target > target_limit {
        return Err(invalid(&format!("linktarget ID {max_target} exceeds SDOW_GRAPH_MAX_TARGET_ID ({target_limit}); raise the limit only after checking available memory")));
    }
    let page_len = (max_page as usize)
        .checked_add(1)
        .ok_or_else(|| invalid("page map size overflow"))?;
    let target_len = (max_target as usize)
        .checked_add(1)
        .ok_or_else(|| invalid("target map size overflow"))?;
    let mut source = Vec::new();
    source
        .try_reserve_exact(page_len)
        .map_err(|e| io::Error::other(format!("cannot allocate page map: {e}")))?;
    source.resize(page_len, 0u32);
    let mut target = Vec::new();
    target
        .try_reserve_exact(target_len)
        .map_err(|e| io::Error::other(format!("cannot allocate target map: {e}")))?;
    target.resize(target_len, 0u32);
    db.query("SELECT p.id, COALESCE(r.dst,p.id) FROM pages p LEFT JOIN redirects r ON r.src=p.id WHERE NOT EXISTS (SELECT 1 FROM excluded_redirects e WHERE e.id=p.id) ORDER BY p.id", |row| {
        let id = usize::try_from(row[0]).map_err(|_| invalid("invalid page ID in stage"))?;
        let dst = u32::try_from(row[1]).map_err(|_| invalid("invalid redirect target in stage"))?;
        let slot = source.get_mut(id).ok_or_else(|| invalid("page ID exceeds stage map"))?;
        if *slot != 0 { return Err(invalid("duplicate page ID in stage")); }
        *slot = dst;
        Ok(())
    })?;
    db.query("SELECT t.id,t.page FROM target t WHERE NOT EXISTS (SELECT 1 FROM excluded_redirects e WHERE e.id=t.page) ORDER BY t.id", |row| {
        let id = usize::try_from(row[0]).map_err(|_| invalid("invalid target ID in stage"))?;
        let page = u32::try_from(row[1]).map_err(|_| invalid("invalid target page in stage"))?;
        let slot = target.get_mut(id).ok_or_else(|| invalid("target ID exceeds stage map"))?;
        if *slot != 0 { return Err(invalid("duplicate target ID in stage")); }
        *slot = page;
        Ok(())
    })?;
    Ok((
        max_page
            .checked_add(1)
            .ok_or_else(|| invalid("page range exceeds u32"))?,
        source,
        target,
    ))
}

fn field_u64(field: &Option<Vec<u8>>, name: &str) -> io::Result<u64> {
    let bytes = field
        .as_ref()
        .ok_or_else(|| invalid(&format!("NULL {name} in pagelinks")))?;
    let text =
        std::str::from_utf8(bytes).map_err(|_| invalid(&format!("invalid {name} in pagelinks")))?;
    text.parse()
        .map_err(|_| invalid(&format!("invalid {name} in pagelinks")))
}

fn build_graph(stage: &Path, pagelinks: &Path, work: &Path, graph: &Path) -> io::Result<()> {
    if graph.exists() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            format!("graph output already exists: {}", graph.display()),
        ));
    }
    fs::create_dir_all(work)?;
    let edge_path = work.join("edges.bin");
    if edge_path.exists() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            format!("edge output already exists: {}", edge_path.display()),
        ));
    }
    let run_dir = work.join(format!(".graph-sort-runs-{}", std::process::id()));
    fs::create_dir(&run_dir)?;
    let mut edge_created = false;
    let result = (|| -> io::Result<()> {
        let (nodes, source_map, target_map) = stage_maps(stage)?;
        if nodes == 0 {
            return Err(invalid("stage has no pages"));
        }
        let chunk_size = env::var("SDOW_GRAPH_SORT_CHUNK_KEYS")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or(CHUNK_KEYS)
            .clamp(1, CHUNK_KEYS);
        let mut chunk = Vec::with_capacity(chunk_size);
        let mut runs = Vec::<PathBuf>::new();
        let mut serial = 0u64;
        dump_prepare::table_rows(
            pagelinks,
            "pagelinks",
            &[b"pl_from", b"pl_from_namespace", b"pl_target_id"],
            |row| {
                if row.len() != 3 {
                    return Err(format!(
                        "pagelinks row has {} fields; expected 3",
                        row.len()
                    ));
                }
                if row[1].as_deref() != Some(b"0") {
                    return Ok(());
                }
                let original_source = field_u64(&row[0], "pl_from").map_err(|e| e.to_string())?;
                let linktarget = field_u64(&row[2], "pl_target_id").map_err(|e| e.to_string())?;
                let Ok(original_source) = usize::try_from(original_source) else {
                    return Ok(());
                };
                let Ok(linktarget) = usize::try_from(linktarget) else {
                    return Ok(());
                };
                let Some(&source) = source_map.get(original_source) else {
                    return Ok(());
                };
                let Some(&original_target) = target_map.get(linktarget) else {
                    return Ok(());
                };
                if source == 0 || original_target == 0 {
                    return Ok(());
                }
                let Some(&destination) = source_map.get(original_target as usize) else {
                    return Ok(());
                };
                if destination == 0 || source == original_target {
                    return Ok(());
                }
                chunk.push((u64::from(source) << 32) | u64::from(destination));
                if chunk.len() == chunk_size {
                    let path = run_dir.join(format!("run-{serial:08}"));
                    serial += 1;
                    write_run(&path, &mut chunk).map_err(|e| e.to_string())?;
                    runs.push(path);
                    chunk.clear();
                }
                Ok(())
            },
        )
        .map_err(|e| invalid(&e))?;
        drop(source_map);
        drop(target_map);
        if !chunk.is_empty() {
            let path = run_dir.join(format!("run-{serial:08}"));
            serial += 1;
            write_run(&path, &mut chunk)?;
            runs.push(path);
        }
        drop(chunk);
        merge_passes(&run_dir, &mut runs, &mut serial)?;
        let edge_temp = run_dir.join("edges.bin.tmp");
        let edge_file = File::options()
            .write(true)
            .create_new(true)
            .open(&edge_temp)?;
        let mut edges_out = BufWriter::with_capacity(1024 * 1024, edge_file);
        merge_runs(&runs, &mut edges_out)?;
        edges_out.flush()?;
        edges_out.get_ref().sync_all()?;
        for run in runs {
            fs::remove_file(run)?;
        }
        fs::hard_link(&edge_temp, &edge_path)?;
        edge_created = true;
        fs::remove_file(&edge_temp)?;
        pack_graph(nodes, &edge_path, graph)
    })();
    if run_dir.exists() {
        fs::remove_dir_all(&run_dir)?;
    }
    if result.is_err() && edge_created {
        fs::remove_file(&edge_path)?;
    }
    result
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().collect();
    match args.get(1).and_then(|s| s.to_str()) {
        Some("sort") if args.len() == 3 => sort_stream(Path::new(&args[2])),
        Some("pack") if args.len() == 5 => {
            let nodes: u32 = args[2]
                .to_str()
                .ok_or_else(|| invalid("invalid node count"))?
                .parse()
                .map_err(|_| invalid("invalid node count"))?;
            pack_graph(nodes, Path::new(&args[3]), Path::new(&args[4]))
        }
        Some("build") if args.len() == 6 => build_graph(
            Path::new(&args[2]),
            Path::new(&args[3]),
            Path::new(&args[4]),
            Path::new(&args[5]),
        ),
        _ => {
            eprintln!("usage: graph_pack sort TEMP_DIR | graph_pack pack NODE_COUNT SORTED_EDGES.bin GRAPH.bin | graph_pack build STAGE.sqlite pagelinks.sql.gz WORK_DIR GRAPH.bin");
            std::process::exit(2);
        }
    }
}
