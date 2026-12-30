//! High-performance, zero-dependency Wikipedia SQL dump parser and edge builder.
//!
//! Usage: dump_builder <dumps_dir> <work_dir>
//!
//! Produces in <work_dir>:
//!   - redirects.tsv   (src\tdst\n sorted by src)
//!   - pages_meta.bin  ([max_page_id+1: u32][page_count: u32] followed by records:
//!                      [id: u32][is_redirect: u8][target_id: u32][title_len: u32][title_bytes])
//!   - edges.bin       (sorted, deduplicated little-endian u64 keys: (src << 32) | dst)

use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap};
use std::env;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, BufWriter, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread::{self, JoinHandle};

const DEFAULT_CHUNK_KEYS: usize = 32 * 1024 * 1024; // 256 MiB of u64 values
const DEFAULT_FAN_IN: usize = 64;
const MERGE_BATCH: usize = 16;
const MAX_SORT_THREADS: usize = 4;
const READ_BUF_SIZE: usize = 1024 * 1024;
const WRITE_BUF_SIZE: usize = 1024 * 1024;
const EMPTY_SLOT: u32 = u32::MAX;

const PAGE_SCHEMA: &[&[u8]] = &[
    b"page_id",
    b"page_namespace",
    b"page_title",
    b"page_is_redirect",
];
const REDIRECT_SCHEMA: &[&[u8]] = &[b"rd_from", b"rd_namespace", b"rd_title", b"rd_interwiki"];
const LINKTARGET_SCHEMA: &[&[u8]] = &[b"lt_id", b"lt_namespace", b"lt_title"];
const PAGELINKS_SCHEMA: &[&[u8]] = &[b"pl_from", b"pl_from_namespace", b"pl_target_id"];

fn err(msg: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg.into())
}

struct GzipReader {
    child: Child,
    reader: BufReader<std::process::ChildStdout>,
    finished: bool,
}

impl GzipReader {
    fn open(path: &Path) -> io::Result<Self> {
        let mut child = Command::new("gzip")
            .arg("-dc")
            .arg(path)
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| err("failed to capture gzip stdout"))?;
        Ok(Self {
            child,
            reader: BufReader::with_capacity(READ_BUF_SIZE, stdout),
            finished: false,
        })
    }

    fn read_line_bytes(&mut self, buf: &mut Vec<u8>) -> io::Result<usize> {
        buf.clear();
        self.reader.read_until(b'\n', buf)
    }

    fn finish(mut self, path: &Path) -> io::Result<()> {
        self.finished = true;
        let status = self.child.wait()?;
        if !status.success() {
            return Err(io::Error::new(
                io::ErrorKind::Other,
                format!("gzip -dc {} failed with status {status}", path.display()),
            ));
        }
        Ok(())
    }
}

impl Drop for GzipReader {
    fn drop(&mut self) {
        if !self.finished {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

fn trim_leading_ws(mut s: &[u8]) -> &[u8] {
    while let Some(&b) = s.first() {
        if b == b' ' || b == b'\t' || b == b'\r' || b == b'\n' || b == 0x0b || b == 0x0c {
            s = &s[1..];
        } else {
            break;
        }
    }
    s
}

fn trim_trailing_ws(mut s: &[u8]) -> &[u8] {
    while let Some(&b) = s.last() {
        if b == b' ' || b == b'\t' || b == b'\r' || b == b'\n' || b == 0x0b || b == 0x0c {
            s = &s[..s.len() - 1];
        } else {
            break;
        }
    }
    s
}

fn is_ws(b: u8) -> bool {
    b == b' ' || b == b'\t' || b == b'\r' || b == b'\n'
}

fn find_subslice(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() {
        return Some(0);
    }
    haystack
        .windows(needle.len())
        .position(|w| w == needle)
}

fn unescape_mysql(b: u8) -> u8 {
    match b {
        b'0' => 0x00,
        b'n' => 0x0a,
        b'r' => 0x0d,
        b't' => 0x09,
        b'b' => 0x08,
        b'Z' => 0x1a,
        other => other,
    }
}

fn parse_u32_bytes(b: &[u8]) -> io::Result<u32> {
    if b.is_empty() {
        return Err(err("empty integer field"));
    }
    let mut val: u64 = 0;
    for &ch in b {
        if !ch.is_ascii_digit() {
            return Err(err(format!(
                "invalid unsigned integer: {}",
                String::from_utf8_lossy(b)
            )));
        }
        val = val
            .checked_mul(10)
            .and_then(|v| v.checked_add((ch - b'0') as u64))
            .ok_or_else(|| err("integer overflow"))?;
        if val > u32::MAX as u64 {
            return Err(err("integer exceeds u32::MAX"));
        }
    }
    Ok(val as u32)
}

fn parse_u64_bytes(b: &[u8]) -> io::Result<u64> {
    if b.is_empty() {
        return Err(err("empty integer field"));
    }
    let mut val: u64 = 0;
    for &ch in b {
        if !ch.is_ascii_digit() {
            return Err(err(format!(
                "invalid unsigned integer: {}",
                String::from_utf8_lossy(b)
            )));
        }
        val = val
            .checked_mul(10)
            .and_then(|v| v.checked_add((ch - b'0') as u64))
            .ok_or_else(|| err("integer overflow"))?;
    }
    Ok(val)
}

/// Stream validated INSERT ... VALUES lines from a gzipped MediaWiki SQL dump.
fn for_each_insert_values_line<F>(path: &Path, expected_schema: &[&[u8]], mut f: F) -> io::Result<()>
where
    F: FnMut(&[u8]) -> io::Result<()>,
{
    let mut gz = GzipReader::open(path)?;
    let mut line_buf = Vec::with_capacity(64 * 1024);
    let mut in_values = false;
    let mut in_schema = false;
    let mut columns: Vec<Vec<u8>> = Vec::new();

    while gz.read_line_bytes(&mut line_buf)? > 0 {
        let mut line = trim_leading_ws(&line_buf);
        if line.starts_with(b"CREATE TABLE ") {
            if in_values {
                return Err(err(format!("Unterminated SQL INSERT in {}", path.display())));
            }
            if in_schema {
                return Err(err(format!(
                    "Unterminated SQL CREATE TABLE in {}",
                    path.display()
                )));
            }
            in_schema = true;
            columns.clear();
            continue;
        }
        if line.starts_with(b"INSERT INTO ") {
            if in_values {
                return Err(err(format!("Unterminated SQL INSERT in {}", path.display())));
            }
            if in_schema {
                return Err(err(format!(
                    "Unterminated SQL CREATE TABLE in {}",
                    path.display()
                )));
            }
            let schema_ok = columns.len() >= expected_schema.len()
                && expected_schema
                    .iter()
                    .zip(columns.iter())
                    .all(|(exp, got)| *exp == got.as_slice());
            if !schema_ok {
                return Err(err(format!("Unexpected schema in {}", path.display())));
            }
            let pos = find_subslice(line, b"VALUES").ok_or_else(|| {
                err(format!(
                    "Missing VALUES in SQL INSERT in {}",
                    path.display()
                ))
            })?;
            line = &line[pos + 6..];
            in_values = true;
        }
        if in_schema {
            if line.starts_with(b"`") {
                if let Some(end) = line[1..].iter().position(|&b| b == b'`') {
                    columns.push(line[1..1 + end].to_vec());
                }
            } else if line.starts_with(b")") {
                in_schema = false;
                let schema_ok = columns.len() >= expected_schema.len()
                    && expected_schema
                        .iter()
                        .zip(columns.iter())
                        .all(|(exp, got)| *exp == got.as_slice());
                if !schema_ok {
                    return Err(err(format!("Unexpected schema in {}", path.display())));
                }
            }
            continue;
        }
        if in_values {
            f(line)?;
            if trim_trailing_ws(line).ends_with(b";") {
                in_values = false;
            }
        }
    }

    if in_values {
        return Err(err(format!("Unterminated SQL INSERT in {}", path.display())));
    }
    if in_schema {
        return Err(err(format!(
            "Unterminated SQL CREATE TABLE in {}",
            path.display()
        )));
    }
    gz.finish(path)
}

/// Parse one SQL values line into tuples of optional byte slices (None = NULL).
/// Reuses `field_bufs` to avoid allocations per row.
fn for_each_row<F>(
    values: &[u8],
    path: &Path,
    field_bufs: &mut Vec<Option<Vec<u8>>>,
    mut on_row: F,
) -> io::Result<()>
where
    F: FnMut(&[Option<Vec<u8>>]) -> io::Result<()>,
{
    let mut i = 0;
    let n = values.len();
    while i < n {
        // Skip only comma, semicolon, and whitespace between tuples.
        while i < n && (values[i] == b',' || values[i] == b';' || is_ws(values[i])) {
            i += 1;
        }
        if i >= n {
            break;
        }
        if values[i] != b'(' {
            return Err(err(format!("Malformed SQL values in {}", path.display())));
        }
        i += 1; // skip '('

        let mut field_idx = 0usize;
        let mut expect_field = true;
        loop {
            if i >= n {
                return Err(err(format!("Malformed SQL tuple in {}", path.display())));
            }
            if !expect_field {
                if values[i] == b')' {
                    i += 1;
                    break;
                } else if values[i] == b',' {
                    i += 1;
                    expect_field = true;
                    continue;
                } else {
                    return Err(err(format!("Malformed SQL tuple in {}", path.display())));
                }
            }
            if values[i] == b')' || values[i] == b',' {
                return Err(err(format!("Malformed SQL tuple in {}", path.display())));
            }

            if field_idx >= field_bufs.len() {
                field_bufs.push(Some(Vec::new()));
            }

            if values[i] == b'\'' {
                i += 1; // skip opening quote
                let buf = field_bufs[field_idx].get_or_insert_with(Vec::new);
                buf.clear();
                let mut closed = false;
                while i < n {
                    let b = values[i];
                    if b == b'\\' {
                        if i + 1 >= n {
                            return Err(err(format!("Malformed SQL tuple in {}", path.display())));
                        }
                        buf.push(unescape_mysql(values[i + 1]));
                        i += 2;
                    } else if b == b'\'' {
                        i += 1;
                        closed = true;
                        break;
                    } else {
                        buf.push(b);
                        i += 1;
                    }
                }
                if !closed {
                    return Err(err(format!("Malformed SQL tuple in {}", path.display())));
                }
            } else {
                let start = i;
                while i < n && values[i] != b',' && values[i] != b')' {
                    i += 1;
                }
                let raw = &values[start..i];
                if raw.is_empty() {
                    return Err(err(format!("Malformed SQL tuple in {}", path.display())));
                }
                if raw == b"NULL" {
                    field_bufs[field_idx] = None;
                } else {
                    let buf = field_bufs[field_idx].get_or_insert_with(Vec::new);
                    buf.clear();
                    buf.extend_from_slice(raw);
                }
            }

            field_idx += 1;
            expect_field = false;
        }

        if field_idx == 0 {
            return Err(err(format!("Malformed SQL tuple in {}", path.display())));
        }
        on_row(&field_bufs[..field_idx])?;
    }
    Ok(())
}

/// Fast strict byte-level parser for pagelinks tuples `(pl_from,pl_from_namespace,pl_target_id)`.
fn for_each_pagelink_row<F>(values: &[u8], path: &Path, mut on_row: F) -> io::Result<()>
where
    F: FnMut(u32, i32, u32) -> io::Result<()>,
{
    let mut i = 0;
    let n = values.len();
    while i < n {
        while i < n && (values[i] == b',' || values[i] == b';' || is_ws(values[i])) {
            i += 1;
        }
        if i >= n {
            break;
        }
        if values[i] != b'(' {
            return Err(err(format!(
                "Unrecognized pagelinks row in {}; refusing to omit data",
                path.display()
            )));
        }
        i += 1;

        // Parse pl_from: unsigned integer
        let start = i;
        let mut pl_from: u64 = 0;
        while i < n && values[i].is_ascii_digit() {
            pl_from = pl_from
                .checked_mul(10)
                .and_then(|v| v.checked_add((values[i] - b'0') as u64))
                .ok_or_else(|| {
                    err(format!(
                        "Unrecognized pagelinks row in {}; integer overflow",
                        path.display()
                    ))
                })?;
            i += 1;
        }
        if i == start || i >= n || values[i] != b',' {
            return Err(err(format!(
                "Unrecognized pagelinks row in {}; refusing to omit data",
                path.display()
            )));
        }
        i += 1;

        // Parse pl_from_namespace: signed integer
        let neg = if i < n && values[i] == b'-' {
            i += 1;
            true
        } else {
            false
        };
        let ns_start = i;
        let mut ns: i32 = 0;
        while i < n && values[i].is_ascii_digit() {
            ns = ns.saturating_mul(10).saturating_add((values[i] - b'0') as i32);
            i += 1;
        }
        if i == ns_start || i >= n || values[i] != b',' {
            return Err(err(format!(
                "Unrecognized pagelinks row in {}; refusing to omit data",
                path.display()
            )));
        }
        if neg {
            ns = -ns;
        }
        i += 1;

        // Parse pl_target_id: unsigned integer
        let t_start = i;
        let mut pl_target_id: u64 = 0;
        while i < n && values[i].is_ascii_digit() {
            pl_target_id = pl_target_id
                .checked_mul(10)
                .and_then(|v| v.checked_add((values[i] - b'0') as u64))
                .ok_or_else(|| {
                    err(format!(
                        "Unrecognized pagelinks row in {}; integer overflow",
                        path.display()
                    ))
                })?;
            i += 1;
        }
        if i == t_start || i >= n || values[i] != b')' {
            return Err(err(format!(
                "Unrecognized pagelinks row in {}; refusing to omit data",
                path.display()
            )));
        }
        i += 1;

        if pl_from <= u32::MAX as u64 && pl_target_id <= u32::MAX as u64 {
            on_row(pl_from as u32, ns, pl_target_id as u32)?;
        }
    }
    Ok(())
}

#[derive(Clone, Copy)]
struct PageRec {
    id: u32,
    is_redirect: u8,
    title_off: u64,
    title_len: u32,
}

fn fnv1a_hash(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

struct TitleIndex {
    slots: Vec<u32>,
    mask: usize,
}

impl TitleIndex {
    fn build(pages: &[PageRec], arena: &[u8]) -> Self {
        let cap = (pages.len().saturating_mul(2)).max(16).next_power_of_two();
        let mask = cap - 1;
        let mut slots = vec![EMPTY_SLOT; cap];
        for (idx, p) in pages.iter().enumerate() {
            let start = p.title_off as usize;
            let title = &arena[start..start + p.title_len as usize];
            let mut pos = (fnv1a_hash(title) as usize) & mask;
            while slots[pos] != EMPTY_SLOT {
                pos = (pos + 1) & mask;
            }
            slots[pos] = idx as u32;
        }
        Self { slots, mask }
    }

    fn get_page_id(&self, key: &[u8], pages: &[PageRec], arena: &[u8]) -> Option<u32> {
        let mut pos = (fnv1a_hash(key) as usize) & self.mask;
        loop {
            let slot = self.slots[pos];
            if slot == EMPTY_SLOT {
                return None;
            }
            let p = &pages[slot as usize];
            let start = p.title_off as usize;
            let title = &arena[start..start + p.title_len as usize];
            if title == key {
                return Some(p.id);
            }
            pos = (pos + 1) & self.mask;
        }
    }
}

fn read_u64<R: Read>(r: &mut R) -> io::Result<Option<u64>> {
    let mut x = [0u8; 8];
    let mut n = 0;
    while n < 8 {
        let got = r.read(&mut x[n..])?;
        if got == 0 {
            return if n == 0 {
                Ok(None)
            } else {
                Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "partial edge key",
                ))
            };
        }
        n += got;
    }
    Ok(Some(u64::from_le_bytes(x)))
}

fn merge_runs(paths: &[PathBuf], writer: &mut dyn Write) -> io::Result<()> {
    let mut readers: Vec<_> = paths
        .iter()
        .map(|p| File::open(p).map(|f| BufReader::with_capacity(256 * 1024, f)))
        .collect::<io::Result<_>>()?;
    let mut heap = BinaryHeap::new();
    for (i, r) in readers.iter_mut().enumerate() {
        if let Some(v) = read_u64(r)? {
            heap.push(Reverse((v, i)));
        }
    }
    let mut previous = None;
    while let Some(Reverse((value, i))) = heap.pop() {
        if previous != Some(value) {
            writer.write_all(&value.to_le_bytes())?;
            previous = Some(value);
        }
        if let Some(v) = read_u64(&mut readers[i])? {
            heap.push(Reverse((v, i)));
        }
    }
    Ok(())
}

fn spawn_sort_run(mut chunk: Vec<u64>, run_path: PathBuf) -> JoinHandle<io::Result<PathBuf>> {
    thread::spawn(move || {
        chunk.sort_unstable();
        chunk.dedup();
        let mut out = BufWriter::with_capacity(WRITE_BUF_SIZE, File::create(&run_path)?);
        for v in chunk {
            out.write_all(&v.to_le_bytes())?;
        }
        out.flush()?;
        Ok(run_path)
    })
}

fn run(dumps_dir: &Path, work_dir: &Path) -> io::Result<()> {
    fs::create_dir_all(work_dir)?;

    let mut field_bufs: Vec<Option<Vec<u8>>> = Vec::with_capacity(8);

    // Stage 1: Parse page.sql.gz
    println!("Indexing pages");
    let page_path = dumps_dir.join("page.sql.gz");
    let mut title_arena: Vec<u8> = Vec::new();
    let mut pages: Vec<PageRec> = Vec::new();
    let mut max_page_id: u32 = 0;

    for_each_insert_values_line(&page_path, PAGE_SCHEMA, |values| {
        for_each_row(values, &page_path, &mut field_bufs, |row| {
            if row.len() < 4 {
                return Err(err("page row has fewer than 4 columns"));
            }
            if row[1].as_deref() != Some(b"0") {
                return Ok(());
            }
            let id_bytes = row[0]
                .as_deref()
                .ok_or_else(|| err("NULL page_id"))?;
            let id = parse_u32_bytes(id_bytes)?;
            if id == 0 || id == u32::MAX {
                return Err(err("Page IDs must be in 1..u32::MAX"));
            }
            let title = row[2]
                .as_deref()
                .ok_or_else(|| err("NULL page_title"))?;
            let is_redirect_bytes = row[3]
                .as_deref()
                .ok_or_else(|| err("NULL page_is_redirect"))?;
            let is_redirect = if is_redirect_bytes == b"0" { 0u8 } else { 1u8 };
            let off = title_arena.len() as u64;
            title_arena.extend_from_slice(title);
            if id > max_page_id {
                max_page_id = id;
            }
            pages.push(PageRec {
                id,
                is_redirect,
                title_off: off,
                title_len: title.len() as u32,
            });
            Ok(())
        })
    })?;

    if pages.is_empty() {
        return Err(err("No namespace-zero pages found; check dump format"));
    }

    let title_index = TitleIndex::build(&pages, &title_arena);
    let page_map_len = (max_page_id as usize) + 1;
    let mut page_exists = vec![false; page_map_len];
    for p in &pages {
        page_exists[p.id as usize] = true;
    }

    // Stage 2: Parse linktarget.sql.gz
    println!("Indexing link targets");
    let lt_path = dumps_dir.join("linktarget.sql.gz");
    let mut original_map: Vec<u32> = Vec::new();
    for_each_insert_values_line(&lt_path, LINKTARGET_SCHEMA, |values| {
        for_each_row(values, &lt_path, &mut field_bufs, |row| {
            if row.len() < 3 {
                return Err(err("linktarget row has fewer than 3 columns"));
            }
            if row[1].as_deref() != Some(b"0") {
                return Ok(());
            }
            let lt_id_bytes = row[0]
                .as_deref()
                .ok_or_else(|| err("NULL lt_id"))?;
            let lt_id = parse_u64_bytes(lt_id_bytes)?;
            if lt_id >= u32::MAX as u64 {
                return Err(err("Linktarget ID exceeds 32-bit lookup format"));
            }
            if let Some(title) = row[2].as_deref() {
                if let Some(page_id) = title_index.get_page_id(title, &pages, &title_arena) {
                    let idx = lt_id as usize;
                    if idx >= original_map.len() {
                        original_map.resize(idx + 1, 0);
                    }
                    original_map[idx] = page_id;
                }
            }
            Ok(())
        })
    })?;

    // Stage 3: Parse redirect.sql.gz
    println!("Resolving redirects");
    let rd_path = dumps_dir.join("redirect.sql.gz");
    let mut direct: HashMap<u32, u32> = HashMap::new();
    let mut excluded_redirects = vec![false; page_map_len];
    let mut has_interwiki = false;

    for_each_insert_values_line(&rd_path, REDIRECT_SCHEMA, |values| {
        for_each_row(values, &rd_path, &mut field_bufs, |row| {
            if row.len() < 4 {
                return Err(err("Redirect row is missing rd_interwiki"));
            }
            if row[1].as_deref() != Some(b"0") {
                return Ok(());
            }
            let rd_from_bytes = row[0]
                .as_deref()
                .ok_or_else(|| err("NULL rd_from"))?;
            let rd_from = parse_u32_bytes(rd_from_bytes)?;
            let exists = (rd_from as usize) < page_map_len && page_exists[rd_from as usize];
            if !exists {
                return Ok(());
            }
            if let Some(interwiki) = row[3].as_deref() {
                if !interwiki.is_empty() {
                    excluded_redirects[rd_from as usize] = true;
                    has_interwiki = true;
                    return Ok(());
                }
            }
            if let Some(title) = row[2].as_deref() {
                if let Some(dst) = title_index.get_page_id(title, &pages, &title_arena) {
                    direct.insert(rd_from, dst);
                }
            }
            Ok(())
        })
    })?;

    // Propagate excluded_redirects backwards along direct
    if has_interwiki {
        let mut rev: HashMap<u32, Vec<u32>> = HashMap::new();
        for (&src, &dst) in &direct {
            rev.entry(dst).or_default().push(src);
        }
        let mut stack: Vec<u32> = Vec::new();
        for (id, &excl) in excluded_redirects.iter().enumerate() {
            if excl {
                stack.push(id as u32);
            }
        }
        while let Some(cur) = stack.pop() {
            if let Some(parents) = rev.get(&cur) {
                for &p in parents {
                    if !excluded_redirects[p as usize] {
                        excluded_redirects[p as usize] = true;
                        stack.push(p);
                    }
                }
            }
        }
    }

    // Resolve redirect chains (up to 100 steps, cycle-safe)
    let mut direct_srcs: Vec<u32> = direct.keys().copied().collect();
    direct_srcs.sort_unstable();
    let mut redirects: HashMap<u32, u32> = HashMap::new();
    let mut resolved_pairs: Vec<(u32, u32)> = Vec::new();

    for source in direct_srcs {
        if has_interwiki && excluded_redirects[source as usize] {
            continue;
        }
        let initial = direct[&source];
        let mut target = initial;
        let mut steps = 0u32;
        let mut valid = true;
        while let Some(&nxt) = direct.get(&target) {
            target = nxt;
            steps += 1;
            if target == initial || steps > 100 {
                valid = false;
                break;
            }
        }
        if valid {
            redirects.insert(source, target);
            resolved_pairs.push((source, target));
        }
    }

    // Write redirects.tsv
    {
        let mut out = BufWriter::with_capacity(
            WRITE_BUF_SIZE,
            File::create(work_dir.join("redirects.tsv"))?,
        );
        for &(a, b) in &resolved_pairs {
            writeln!(out, "{a}\t{b}")?;
        }
        out.flush()?;
    }

    // Write pages_meta.bin
    {
        let mut out = BufWriter::with_capacity(
            WRITE_BUF_SIZE,
            File::create(work_dir.join("pages_meta.bin"))?,
        );
        out.write_all(&(page_map_len as u32).to_le_bytes())?;
        out.write_all(&(pages.len() as u32).to_le_bytes())?;
        for p in &pages {
            let target_id = redirects.get(&p.id).copied().unwrap_or(0);
            let start = p.title_off as usize;
            let title = &title_arena[start..start + p.title_len as usize];
            out.write_all(&p.id.to_le_bytes())?;
            out.write_all(&[p.is_redirect])?;
            out.write_all(&target_id.to_le_bytes())?;
            out.write_all(&p.title_len.to_le_bytes())?;
            out.write_all(title)?;
        }
        out.flush()?;
    }

    // Build source_map
    let mut source_map = vec![0u32; page_map_len];
    for p in &pages {
        if !has_interwiki || !excluded_redirects[p.id as usize] {
            source_map[p.id as usize] = redirects.get(&p.id).copied().unwrap_or(p.id);
        }
    }

    // Zero out original_map entries pointing to excluded redirects
    if has_interwiki {
        for slot in &mut original_map {
            let page_id = *slot;
            if page_id != 0 && excluded_redirects[page_id as usize] {
                *slot = 0;
            }
        }
    }

    // Free memory before Stage 4
    drop(resolved_pairs);
    drop(redirects);
    drop(direct);
    drop(excluded_redirects);
    drop(page_exists);
    drop(title_index);
    drop(pages);
    drop(title_arena);

    // Stage 4: Parse pagelinks.sql.gz & external sort to edges.bin
    println!("Building and sorting edges");
    let chunk_keys = env::var("SDOW_EDGE_SORT_CHUNK_KEYS")
        .ok()
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(DEFAULT_CHUNK_KEYS)
        .max(1);
    let sort_dir = work_dir.join(".dump-edge-sort");
    if sort_dir.exists() {
        fs::remove_dir_all(&sort_dir)?;
    }
    fs::create_dir_all(&sort_dir)?;

    let pl_path = dumps_dir.join("pagelinks.sql.gz");
    let mut chunk: Vec<u64> = Vec::with_capacity(chunk_keys);
    let mut handles: Vec<JoinHandle<io::Result<PathBuf>>> = Vec::new();
    let mut run_paths: Vec<PathBuf> = Vec::new();
    let mut serial: u64 = 0;
    let src_len = source_map.len();
    let orig_len = original_map.len();

    for_each_insert_values_line(&pl_path, PAGELINKS_SCHEMA, |values| {
        for_each_pagelink_row(values, &pl_path, |pl_from, ns, pl_target_id| {
            if ns != 0 {
                return Ok(());
            }
            let sf = pl_from as usize;
            let ot = pl_target_id as usize;
            if sf >= src_len || ot >= orig_len {
                return Ok(());
            }
            let source = source_map[sf];
            let original = original_map[ot];
            if source != 0 && original != 0 && source != original {
                let dest = source_map[original as usize];
                chunk.push(((source as u64) << 32) | (dest as u64));
                if chunk.len() >= chunk_keys {
                    if handles.len() >= MAX_SORT_THREADS {
                        let h = handles.remove(0);
                        run_paths.push(h.join().map_err(|_| err("sort thread panicked"))??);
                    }
                    let full = std::mem::replace(&mut chunk, Vec::with_capacity(chunk_keys));
                    let run_path = sort_dir.join(format!("run-{serial:08}"));
                    serial += 1;
                    handles.push(spawn_sort_run(full, run_path));
                }
            }
            Ok(())
        })
    })?;

    if !chunk.is_empty() {
        let run_path = sort_dir.join(format!("run-{serial:08}"));
        serial += 1;
        handles.push(spawn_sort_run(chunk, run_path));
    }

    for h in handles {
        run_paths.push(h.join().map_err(|_| err("sort thread panicked"))??);
    }

    drop(source_map);
    drop(original_map);

    // Multi-pass merge if needed
    let fan_in = env::var("SDOW_EDGE_SORT_FAN_IN")
        .ok()
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(DEFAULT_FAN_IN)
        .clamp(2, DEFAULT_FAN_IN);

    while run_paths.len() > fan_in {
        let mut merged = Vec::new();
        for group in run_paths.chunks(fan_in.min(MERGE_BATCH)) {
            if group.len() == 1 {
                merged.push(group[0].clone());
                continue;
            }
            let path = sort_dir.join(format!("run-{serial:08}"));
            serial += 1;
            let mut out = BufWriter::with_capacity(WRITE_BUF_SIZE, File::create(&path)?);
            merge_runs(group, &mut out)?;
            out.flush()?;
            for p in group {
                fs::remove_file(p)?;
            }
            merged.push(path);
        }
        run_paths = merged;
    }

    let mut out = BufWriter::with_capacity(
        WRITE_BUF_SIZE,
        File::create(work_dir.join("edges.bin"))?,
    );
    merge_runs(&run_paths, &mut out)?;
    out.flush()?;

    for p in run_paths {
        fs::remove_file(p)?;
    }
    fs::remove_dir(&sort_dir)?;

    Ok(())
}

fn main() {
    let args: Vec<_> = env::args_os().collect();
    if args.len() != 3 {
        eprintln!("usage: dump_builder <dumps_dir> <work_dir>");
        std::process::exit(2);
    }
    if let Err(e) = run(Path::new(&args[1]), Path::new(&args[2])) {
        eprintln!("dump_builder: {e}");
        std::process::exit(1);
    }
}
