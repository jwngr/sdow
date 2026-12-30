//! Fused, zero-dependency Rust Wikipedia graph builder.
//!
//! Usage: graph_builder <dumps_dir> <work_dir>
//!
//! Produces in <work_dir>:
//!   - pages_meta.bin     (atomically renamed from pages_meta.bin.tmp before printing
//!                         "Building and packing graph")
//!   - redirects.tsv      (src\tdst\n sorted by src)
//!   - graph.bin          (sdow-packed-v3, bit-for-bit identical to pack_graph)
//!   - sampled_edges.bin  (up to 4,096 little-endian u64 original (src << 32) | dst edges)

use std::collections::{BTreeMap, HashMap};
use std::env;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Mutex};
use std::thread;

const _: () = assert!(cfg!(target_endian = "little"));

const DENSE_MAGIC: &[u8; 8] = b"\0\0\0\0SDW3";
const READ_BUF_SIZE: usize = 4 * 1024 * 1024;
const WRITE_BUF_SIZE: usize = 1024 * 1024;
const GRAPH_WRITE_BUF_SIZE: usize = 4 * 1024 * 1024;
const BUCKET_BUF_KEYS: usize = 8192;
const DATA_FLUSH_BYTES: usize = 1024 * 1024;
const DEFAULT_NUM_BUCKETS: usize = 128;
const PAGELINKS_WORKERS: usize = 8;
const SORT_WORKERS: usize = 6;
const MAX_SAMPLE_EDGES: usize = 4096;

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

struct DirGuard {
    path: PathBuf,
}

impl DirGuard {
    fn create_fresh(path: PathBuf) -> io::Result<Self> {
        if path.exists() {
            fs::remove_dir_all(&path)?;
        }
        fs::create_dir_all(&path)?;
        Ok(Self { path })
    }
}

impl Drop for DirGuard {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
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

#[inline]
fn is_ws(b: u8) -> bool {
    b == b' ' || b == b'\t' || b == b'\r' || b == b'\n'
}

fn find_subslice(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() {
        return Some(0);
    }
    haystack.windows(needle.len()).position(|w| w == needle)
}

#[inline]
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

/// Stream validated pagelinks INSERT ... VALUES chunks (up to 2 MiB each, split on `)`)
/// directly to worker threads via recycled buffers.
fn stream_pagelinks_chunks(
    path: &Path,
    expected_schema: &[&[u8]],
    free_rx: &mpsc::Receiver<Vec<u8>>,
    work_tx: &mpsc::SyncSender<Vec<u8>>,
    abort: &AtomicBool,
) -> io::Result<()> {
    const CHUNK_BYTES: usize = 2 * 1024 * 1024;

    let mut gz = GzipReader::open(path)?;
    let mut line_buf = Vec::with_capacity(64 * 1024);
    let mut carry: Vec<u8> = Vec::new();
    let mut in_values = false;
    let mut in_schema = false;
    let mut columns: Vec<Vec<u8>> = Vec::new();

    while gz.read_line_bytes(&mut line_buf)? > 0 {
        let line = trim_leading_ws(&line_buf);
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
            let after = &line[pos + 6..];
            if let Some(semi) = after.iter().position(|&b| b == b';') {
                if !trim_trailing_ws(&after[semi + 1..]).is_empty() {
                    return Err(err(format!(
                        "Unrecognized pagelinks row in {}; refusing to omit data",
                        path.display()
                    )));
                }
                if abort.load(Ordering::Relaxed) {
                    return Err(err("pagelinks worker aborted"));
                }
                let mut buf = free_rx
                    .recv()
                    .map_err(|_| err("pagelinks workers exited"))?;
                buf.clear();
                buf.extend_from_slice(&after[..=semi]);
                if work_tx.send(buf).is_err() {
                    return Err(err("pagelinks workers exited"));
                }
                continue;
            }
            carry.clear();
            carry.extend_from_slice(after);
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
        while in_values {
            if abort.load(Ordering::Relaxed) {
                return Err(err("pagelinks worker aborted"));
            }
            let mut buf = free_rx
                .recv()
                .map_err(|_| err("pagelinks workers exited"))?;
            buf.clear();
            if !carry.is_empty() {
                buf.extend_from_slice(&carry);
                carry.clear();
            }

            while buf.len() < CHUNK_BYTES {
                let avail = gz.reader.fill_buf()?;
                if avail.is_empty() {
                    return Err(err(format!("Unterminated SQL INSERT in {}", path.display())));
                }
                if let Some(semi) = avail.iter().position(|&b| b == b';') {
                    buf.extend_from_slice(&avail[..=semi]);
                    gz.reader.consume(semi + 1);
                    in_values = false;
                    break;
                }
                let take = avail.len().min(CHUNK_BYTES - buf.len());
                buf.extend_from_slice(&avail[..take]);
                gz.reader.consume(take);
            }

            if in_values {
                let mut last_rparen = buf.iter().rposition(|&b| b == b')');
                while last_rparen.is_none() {
                    let avail = gz.reader.fill_buf()?;
                    if avail.is_empty() {
                        return Err(err(format!("Unterminated SQL INSERT in {}", path.display())));
                    }
                    if let Some(semi) = avail.iter().position(|&b| b == b';') {
                        buf.extend_from_slice(&avail[..=semi]);
                        gz.reader.consume(semi + 1);
                        in_values = false;
                        break;
                    }
                    if let Some(rp) = avail.iter().position(|&b| b == b')') {
                        buf.extend_from_slice(&avail[..=rp]);
                        gz.reader.consume(rp + 1);
                        last_rparen = Some(buf.len() - 1);
                        break;
                    }
                    let len = avail.len();
                    buf.extend_from_slice(avail);
                    gz.reader.consume(len);
                }
                if in_values {
                    if let Some(pos) = last_rparen {
                        if pos + 1 < buf.len() {
                            carry.extend_from_slice(&buf[pos + 1..]);
                            buf.truncate(pos + 1);
                        }
                    }
                }
            }

            if !buf.is_empty() {
                if work_tx.send(buf).is_err() {
                    return Err(err("pagelinks workers exited"));
                }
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
/// Stops allocating/copying fields once `field_idx >= max_cols`, while still
/// validating full tuple syntax and the closing `)`.
fn for_each_row<F>(
    values: &[u8],
    path: &Path,
    max_cols: usize,
    field_bufs: &mut Vec<Option<Vec<u8>>>,
    mut on_row: F,
) -> io::Result<()>
where
    F: FnMut(&[Option<Vec<u8>>]) -> io::Result<()>,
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

            let store = field_idx < max_cols;
            if store && field_idx >= field_bufs.len() {
                field_bufs.push(Some(Vec::new()));
            }

            if values[i] == b'\'' {
                i += 1; // skip opening quote
                let mut closed = false;
                if store {
                    let buf = field_bufs[field_idx].get_or_insert_with(Vec::new);
                    buf.clear();
                    while i < n {
                        let b = values[i];
                        if b == b'\\' {
                            if i + 1 >= n {
                                return Err(err(format!(
                                    "Malformed SQL tuple in {}",
                                    path.display()
                                )));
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
                } else {
                    while i < n {
                        let b = values[i];
                        if b == b'\\' {
                            if i + 1 >= n {
                                return Err(err(format!(
                                    "Malformed SQL tuple in {}",
                                    path.display()
                                )));
                            }
                            i += 2;
                        } else if b == b'\'' {
                            i += 1;
                            closed = true;
                            break;
                        } else {
                            i += 1;
                        }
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
                if store {
                    if raw == b"NULL" {
                        field_bufs[field_idx] = None;
                    } else {
                        let buf = field_bufs[field_idx].get_or_insert_with(Vec::new);
                        buf.clear();
                        buf.extend_from_slice(raw);
                    }
                }
            }

            field_idx += 1;
            expect_field = false;
        }

        if field_idx == 0 {
            return Err(err(format!("Malformed SQL tuple in {}", path.display())));
        }
        let kept = field_idx.min(max_cols);
        on_row(&field_bufs[..kept])?;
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

#[inline]
fn fnv1a_hash(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

/// Open-addressed hash table storing `(hash32, page_idx + 1)` (0 = empty).
/// Checks `slot.0 == hash32` before touching `pages` or `title_arena` to avoid cache misses.
struct TitleIndex {
    slots: Vec<(u32, u32)>,
    mask: usize,
}

impl TitleIndex {
    fn build(pages: &[PageRec], arena: &[u8]) -> Self {
        let cap = (pages.len().saturating_mul(2)).max(16).next_power_of_two();
        let mask = cap - 1;
        let mut slots = vec![(0u32, 0u32); cap];
        for (idx, p) in pages.iter().enumerate() {
            let start = p.title_off as usize;
            let title = &arena[start..start + p.title_len as usize];
            let h = fnv1a_hash(title);
            let h32 = (h >> 32) as u32;
            let mut pos = (h as usize) & mask;
            while slots[pos].1 != 0 {
                pos = (pos + 1) & mask;
            }
            slots[pos] = (h32, (idx as u32) + 1);
        }
        Self { slots, mask }
    }

    #[inline]
    fn get_page_id(&self, key: &[u8], pages: &[PageRec], arena: &[u8]) -> Option<u32> {
        let h = fnv1a_hash(key);
        let h32 = (h >> 32) as u32;
        let mut pos = (h as usize) & self.mask;
        loop {
            let (slot_h32, slot_idx) = self.slots[pos];
            if slot_idx == 0 {
                return None;
            }
            if slot_h32 == h32 {
                let p = &pages[(slot_idx - 1) as usize];
                let start = p.title_off as usize;
                let title = &arena[start..start + p.title_len as usize];
                if title == key {
                    return Some(p.id);
                }
            }
            pos = (pos + 1) & self.mask;
        }
    }
}

fn read_bucket_u64(path: &Path) -> io::Result<Vec<u64>> {
    let mut file = File::open(path)?;
    let len = file.metadata()?.len();
    if len % 8 != 0 {
        return Err(err(format!("partial edge key in {}", path.display())));
    }
    let count = (len / 8) as usize;
    let mut data = vec![0u64; count];
    if count > 0 {
        let bytes = unsafe {
            std::slice::from_raw_parts_mut(data.as_mut_ptr() as *mut u8, count * 8)
        };
        file.read_exact(bytes)?;
    }
    Ok(data)
}

struct BucketWriter {
    file: File,
    buf: Vec<u64>,
}

impl BucketWriter {
    fn create(path: PathBuf) -> io::Result<Self> {
        Ok(Self {
            file: File::create(path)?,
            buf: Vec::with_capacity(BUCKET_BUF_KEYS),
        })
    }

    #[inline(always)]
    fn push(&mut self, key: u64) -> io::Result<()> {
        self.buf.push(key);
        if self.buf.len() == self.buf.capacity() {
            self.flush()?;
        }
        Ok(())
    }

    fn flush(&mut self) -> io::Result<()> {
        if !self.buf.is_empty() {
            let bytes = unsafe {
                std::slice::from_raw_parts(self.buf.as_ptr() as *const u8, self.buf.len() * 8)
            };
            self.file.write_all(bytes)?;
            self.buf.clear();
        }
        Ok(())
    }
}

/// Single-scan multi-histogram LSD radix sort on `u64` keys, skipping constant bytes.
fn radix_sort_u64(data: &mut Vec<u64>) {
    let n = data.len();
    if n <= 1 {
        return;
    }
    let first = data[0];
    let mut diff = 0u64;
    let mut hist = [[0usize; 256]; 8];
    for &x in data.iter() {
        diff |= x ^ first;
        hist[0][(x & 0xff) as usize] += 1;
        hist[1][((x >> 8) & 0xff) as usize] += 1;
        hist[2][((x >> 16) & 0xff) as usize] += 1;
        hist[3][((x >> 24) & 0xff) as usize] += 1;
        hist[4][((x >> 32) & 0xff) as usize] += 1;
        hist[5][((x >> 40) & 0xff) as usize] += 1;
        hist[6][((x >> 48) & 0xff) as usize] += 1;
        hist[7][((x >> 56) & 0xff) as usize] += 1;
    }
    if diff == 0 {
        return;
    }

    let mut scratch = vec![0u64; n];
    let mut in_data = true;
    for pass in 0..8 {
        let shift = pass * 8;
        if (diff >> shift) & 0xff == 0 {
            continue;
        }
        let (src, dst) = if in_data {
            (&data[..], &mut scratch[..])
        } else {
            (&scratch[..], &mut data[..])
        };
        let counts = &mut hist[pass];
        let mut sum = 0usize;
        for c in counts.iter_mut() {
            let cur = *c;
            *c = sum;
            sum += cur;
        }
        for &v in src {
            let b = ((v >> shift) & 0xff) as usize;
            let pos = counts[b];
            dst[pos] = v;
            counts[b] = pos + 1;
        }
        in_data = !in_data;
    }
    if !in_data {
        *data = scratch;
    }
}

struct DirectionWriter<'a> {
    out: &'a mut BufWriter<File>,
    header_pos: u64,
    active_len: u32,
    expected_count: Option<u64>,
    groups: Vec<u8>,
    entries: Vec<u8>,
    data: Vec<u8>,
    size: u64,
    emitted: u64,
    mask: u64,
    rank: u32,
    group: usize,
    current_node: Option<u32>,
    start: u64,
    last_neighbor: u32,
    degree: u32,
}

impl<'a> DirectionWriter<'a> {
    fn new(
        out: &'a mut BufWriter<File>,
        active_len: u32,
        expected_count: Option<u64>,
    ) -> io::Result<Self> {
        let header_pos = out.stream_position()?;
        out.write_all(&[0u8; 8])?;
        let num_groups = ((active_len as usize) + 63) / 64;
        Ok(Self {
            out,
            header_pos,
            active_len,
            expected_count,
            groups: vec![0u8; 12 * num_groups],
            entries: Vec::new(),
            data: Vec::with_capacity(DATA_FLUSH_BYTES + 16),
            size: 0,
            emitted: 0,
            mask: 0,
            rank: 0,
            group: 0,
            current_node: None,
            start: 0,
            last_neighbor: 0,
            degree: 0,
        })
    }

    #[inline]
    fn finish_node(&mut self) -> io::Result<()> {
        if self.current_node.is_some() {
            if self.size + (self.data.len() as u64) >= (1u64 << 32) {
                return Err(err(
                    "Encoded links must fit in 32-bit byte offsets per direction",
                ));
            }
            self.entries
                .extend_from_slice(&(self.start as u32).to_le_bytes());
            self.entries.extend_from_slice(&self.degree.to_le_bytes());
            self.emitted += self.degree as u64;
        }
        Ok(())
    }

    #[inline]
    fn push(&mut self, node: u32, neighbor: u32) -> io::Result<()> {
        if node >= self.active_len {
            return Err(err("Invalid or unsorted page ID"));
        }
        match self.current_node {
            Some(prev) if prev == node => {}
            Some(prev) if node > prev => {
                self.finish_node()?;
                self.start_node(node);
            }
            None => {
                self.start_node(node);
            }
            Some(_) => {
                return Err(err("Invalid or unsorted page ID"));
            }
        }

        if neighbor >= self.active_len
            || neighbor < self.last_neighbor
            || (self.degree > 0 && neighbor == self.last_neighbor)
        {
            return Err(err("Invalid or unsorted neighbor"));
        }
        let mut delta = neighbor - self.last_neighbor;
        while delta >= 128 {
            self.data.push(128 | ((delta & 127) as u8));
            delta >>= 7;
        }
        self.data.push(delta as u8);
        self.last_neighbor = neighbor;
        self.degree += 1;
        if self.data.len() >= DATA_FLUSH_BYTES {
            self.out.write_all(&self.data)?;
            self.size += self.data.len() as u64;
            self.data.clear();
        }
        Ok(())
    }

    #[inline]
    fn start_node(&mut self, node: u32) {
        let target_group = (node as usize) / 64;
        while self.group < target_group {
            let off = self.group * 12;
            self.groups[off..off + 4].copy_from_slice(&self.rank.to_le_bytes());
            self.groups[off + 4..off + 12].copy_from_slice(&self.mask.to_le_bytes());
            self.group += 1;
            self.rank = (self.entries.len() / 8) as u32;
            self.mask = 0;
        }
        self.mask |= 1u64 << (node % 64);
        self.start = self.size + (self.data.len() as u64);
        self.last_neighbor = 0;
        self.degree = 0;
        self.current_node = Some(node);
    }

    fn finish(mut self) -> io::Result<u64> {
        self.finish_node()?;
        if let Some(expected) = self.expected_count {
            if self.emitted != expected {
                return Err(err("Edge count changed"));
            }
        }
        if !self.data.is_empty() {
            self.out.write_all(&self.data)?;
            self.size += self.data.len() as u64;
            self.data.clear();
        }
        if self.active_len > 0 {
            let off = self.group * 12;
            self.groups[off..off + 4].copy_from_slice(&self.rank.to_le_bytes());
            self.groups[off + 4..off + 12].copy_from_slice(&self.mask.to_le_bytes());
        }
        let rows = (self.entries.len() / 8) as u32;
        let total_groups = self.groups.len() / 12;
        for empty in (self.group + 1)..total_groups {
            let off = empty * 12;
            self.groups[off..off + 4].copy_from_slice(&rows.to_le_bytes());
        }
        self.out.write_all(&self.groups)?;
        self.out.write_all(&self.entries)?;
        let size32 = self.size as u32;
        self.out.write_all(&size32.to_le_bytes())?;
        let end_pos = self.out.stream_position()?;
        self.out.seek(SeekFrom::Start(self.header_pos))?;
        self.out.write_all(&size32.to_le_bytes())?;
        self.out.write_all(&rows.to_le_bytes())?;
        self.out.seek(SeekFrom::Start(end_pos))?;
        Ok(self.emitted)
    }
}

fn run(dumps_dir: &Path, work_dir: &Path) -> io::Result<()> {
    fs::create_dir_all(work_dir)?;

    let num_buckets = env::var("SDOW_GRAPH_BUCKETS")
        .ok()
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(DEFAULT_NUM_BUCKETS)
        .clamp(1, 256);

    // Stage 1: Parse page.sql.gz
    println!("Indexing pages");
    io::stdout().flush()?;

    let page_path = dumps_dir.join("page.sql.gz");
    let mut title_arena: Vec<u8> = Vec::new();
    let mut pages: Vec<PageRec> = Vec::new();
    let mut max_page_id: u32 = 0;
    let mut field_bufs: Vec<Option<Vec<u8>>> = Vec::with_capacity(4);

    for_each_insert_values_line(&page_path, PAGE_SCHEMA, |values| {
        for_each_row(values, &page_path, 4, &mut field_bufs, |row| {
            if row.len() < 4 {
                return Err(err("page row has fewer than 4 columns"));
            }
            if row[1].as_deref() != Some(b"0") {
                return Ok(());
            }
            let id_bytes = row[0].as_deref().ok_or_else(|| err("NULL page_id"))?;
            let id = parse_u32_bytes(id_bytes)?;
            if id == 0 || id == u32::MAX {
                return Err(err("Page IDs must be in 1..u32::MAX"));
            }
            let title = row[2].as_deref().ok_or_else(|| err("NULL page_title"))?;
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

    // Stage 2: Parse linktarget.sql.gz and redirect.sql.gz in parallel
    println!("Indexing link targets and resolving redirects");
    io::stdout().flush()?;

    let lt_path = dumps_dir.join("linktarget.sql.gz");
    let rd_path = dumps_dir.join("redirect.sql.gz");

    let (mut original_map, redirects, excluded_redirects, has_interwiki) = thread::scope(|s| {
        let lt_handle = s.spawn(|| -> io::Result<Vec<u32>> {
            let mut local_bufs: Vec<Option<Vec<u8>>> = Vec::with_capacity(3);
            let mut original_map: Vec<u32> = Vec::new();
            for_each_insert_values_line(&lt_path, LINKTARGET_SCHEMA, |values| {
                for_each_row(values, &lt_path, 3, &mut local_bufs, |row| {
                    if row.len() < 3 {
                        return Err(err("linktarget row has fewer than 3 columns"));
                    }
                    if row[1].as_deref() != Some(b"0") {
                        return Ok(());
                    }
                    let lt_id_bytes = row[0].as_deref().ok_or_else(|| err("NULL lt_id"))?;
                    let lt_id = parse_u64_bytes(lt_id_bytes)?;
                    if lt_id >= u32::MAX as u64 {
                        return Err(err("Linktarget ID exceeds 32-bit lookup format"));
                    }
                    if let Some(title) = row[2].as_deref() {
                        if let Some(page_id) =
                            title_index.get_page_id(title, &pages, &title_arena)
                        {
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
            Ok(original_map)
        });

        let rd_handle = s.spawn(|| -> io::Result<(HashMap<u32, u32>, Vec<bool>, bool)> {
            let mut local_bufs: Vec<Option<Vec<u8>>> = Vec::with_capacity(4);
            let mut direct: HashMap<u32, u32> = HashMap::new();
            let mut excluded_redirects = vec![false; page_map_len];
            let mut has_interwiki = false;

            for_each_insert_values_line(&rd_path, REDIRECT_SCHEMA, |values| {
                for_each_row(values, &rd_path, 4, &mut local_bufs, |row| {
                    if row.len() < 4 {
                        return Err(err("Redirect row is missing rd_interwiki"));
                    }
                    if row[1].as_deref() != Some(b"0") {
                        return Ok(());
                    }
                    let rd_from_bytes = row[0].as_deref().ok_or_else(|| err("NULL rd_from"))?;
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

            // Atomically write pages_meta.bin via pages_meta.bin.tmp
            let meta_tmp = work_dir.join("pages_meta.bin.tmp");
            let meta_final = work_dir.join("pages_meta.bin");
            {
                let mut out = BufWriter::with_capacity(WRITE_BUF_SIZE, File::create(&meta_tmp)?);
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
            fs::rename(&meta_tmp, &meta_final)?;

            Ok((redirects, excluded_redirects, has_interwiki))
        });

        let original_map = lt_handle
            .join()
            .map_err(|_| err("linktarget thread panicked"))??;
        let (redirects, excluded_redirects, has_interwiki) = rd_handle
            .join()
            .map_err(|_| err("redirect thread panicked"))??;
        Ok::<_, io::Error>((original_map, redirects, excluded_redirects, has_interwiki))
    })?;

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

    // Free memory before Stage 3
    drop(redirects);
    drop(excluded_redirects);
    drop(page_exists);
    drop(title_index);
    drop(pages);
    drop(title_arena);

    // Printed ONLY after pages_meta.bin is atomically renamed and closed
    println!("Building and packing graph");
    io::stdout().flush()?;

    // Stage 3: Stream pagelinks.sql.gz into range-ordered forward buckets
    let fwd_guard = DirGuard::create_fresh(work_dir.join(".fwd-buckets"))?;
    let rev_guard = DirGuard::create_fresh(work_dir.join(".rev-buckets"))?;

    let fwd_files: Vec<Mutex<File>> = (0..num_buckets)
        .map(|b| {
            let p = fwd_guard.path.join(format!("b-{b:03}"));
            Ok(Mutex::new(File::create(p)?))
        })
        .collect::<io::Result<Vec<_>>>()?;

    let nodes = page_map_len as u32;
    let nodes_u64 = nodes as u64;
    let num_buckets_u64 = num_buckets as u64;
    let is_pow2 = num_buckets.is_power_of_two();
    let bits = num_buckets.trailing_zeros();
    let fwd_shift = (32 - nodes.leading_zeros()).saturating_sub(bits);
    let max_bucket = num_buckets - 1;
    let active_flags_len = (page_map_len + 7) / 8;
    let mut active_flags = vec![0u8; active_flags_len];
    let src_len = source_map.len();
    let orig_len = original_map.len();
    let pl_path = dumps_dir.join("pagelinks.sql.gz");

    const POOL_SIZE: usize = 24;
    const LINE_BUF_CAP: usize = 2 * 1024 * 1024;
    const WORKER_BUCKET_KEYS: usize = 4096;

    let (free_tx, free_rx) = mpsc::channel::<Vec<u8>>();
    for _ in 0..POOL_SIZE {
        let _ = free_tx.send(Vec::with_capacity(LINE_BUF_CAP));
    }
    let (work_tx, work_rx) = mpsc::sync_channel::<Vec<u8>>(POOL_SIZE);
    let work_rx = Mutex::new(work_rx);
    let work_rx_ref = &work_rx;
    let fwd_files_ref = &fwd_files;
    let source_map_ref = &source_map;
    let original_map_ref = &original_map;
    let pl_path_ref = &pl_path;
    let abort = AtomicBool::new(false);
    let abort_ref = &abort;

    thread::scope(|s| -> io::Result<()> {
        let mut handles = Vec::with_capacity(PAGELINKS_WORKERS);
        for _ in 0..PAGELINKS_WORKERS {
            let free_tx_w = free_tx.clone();
            handles.push(s.spawn(move || -> io::Result<Vec<u8>> {
                let mut local_active_flags = vec![0u8; active_flags_len];
                let mut local_bufs: Vec<Vec<u64>> = (0..num_buckets)
                    .map(|_| Vec::with_capacity(WORKER_BUCKET_KEYS))
                    .collect();

                loop {
                    if abort_ref.load(Ordering::Relaxed) {
                        break;
                    }
                    let mut buf = match work_rx_ref.lock().ok().and_then(|rx| rx.recv().ok()) {
                        Some(b) => b,
                        None => break,
                    };
                    let parse_res =
                        for_each_pagelink_row(&buf, pl_path_ref, |pl_from, ns, pl_target_id| {
                            if ns != 0 {
                                return Ok(());
                            }
                            let sf = pl_from as usize;
                            let ot = pl_target_id as usize;
                            if sf >= src_len || ot >= orig_len {
                                return Ok(());
                            }
                            let source = source_map_ref[sf];
                            let original = original_map_ref[ot];
                            if source != 0 && original != 0 && source != original {
                                let dest = source_map_ref[original as usize];
                                local_active_flags[(source as usize) >> 3] |= 1u8 << (source & 7);
                                local_active_flags[(dest as usize) >> 3] |= 1u8 << (dest & 7);
                                let bucket = if is_pow2 {
                                    ((source >> fwd_shift) as usize).min(max_bucket)
                                } else {
                                    ((source as u64) * num_buckets_u64 / nodes_u64) as usize
                                };
                                let key = ((source as u64) << 32) | (dest as u64);
                                let lbuf = &mut local_bufs[bucket];
                                lbuf.push(key);
                                if lbuf.len() == WORKER_BUCKET_KEYS {
                                    let bytes = unsafe {
                                        std::slice::from_raw_parts(
                                            lbuf.as_ptr() as *const u8,
                                            lbuf.len() * 8,
                                        )
                                    };
                                    fwd_files_ref[bucket]
                                        .lock()
                                        .map_err(|_| err("bucket file mutex poisoned"))?
                                        .write_all(bytes)?;
                                    lbuf.clear();
                                }
                            }
                            Ok(())
                        });
                    buf.clear();
                    let _ = free_tx_w.send(buf);
                    if let Err(e) = parse_res {
                        abort_ref.store(true, Ordering::Relaxed);
                        return Err(e);
                    }
                }

                for (b, lbuf) in local_bufs.iter_mut().enumerate() {
                    if !lbuf.is_empty() {
                        let bytes = unsafe {
                            std::slice::from_raw_parts(
                                lbuf.as_ptr() as *const u8,
                                lbuf.len() * 8,
                            )
                        };
                        if let Err(e) = fwd_files_ref[b]
                            .lock()
                            .map_err(|_| err("bucket file mutex poisoned"))
                            .and_then(|mut f| f.write_all(bytes))
                        {
                            abort_ref.store(true, Ordering::Relaxed);
                            return Err(e);
                        }
                        lbuf.clear();
                    }
                }

                Ok(local_active_flags)
            }));
        }
        drop(free_tx);

        let reader_res =
            stream_pagelinks_chunks(&pl_path, PAGELINKS_SCHEMA, &free_rx, &work_tx, abort_ref);
        drop(work_tx);

        let mut worker_err: Option<io::Error> = None;
        for h in handles {
            match h.join() {
                Ok(Ok(local_flags)) => {
                    for (dst, src) in active_flags.iter_mut().zip(local_flags.iter()) {
                        *dst |= *src;
                    }
                }
                Ok(Err(e)) => {
                    if worker_err.is_none() {
                        worker_err = Some(e);
                    }
                }
                Err(_) => {
                    if worker_err.is_none() {
                        worker_err = Some(err("pagelinks worker panicked"));
                    }
                }
            }
        }

        if let Some(e) = worker_err {
            return Err(e);
        }
        reader_res
    })?;

    drop(fwd_files);
    drop(source_map);
    drop(original_map);

    // Stage 4: Build dense mapping and write graph.bin header + active table
    let mut mapping = vec![0u32; page_map_len];
    let mut active: Vec<u32> = Vec::new();
    for page_id in 0..page_map_len {
        if (active_flags[page_id >> 3] & (1u8 << (page_id & 7))) != 0 {
            mapping[page_id] = active.len() as u32;
            active.push(page_id as u32);
        }
    }
    drop(active_flags);

    let active_len = active.len() as u32;
    let graph_path = work_dir.join("graph.bin");
    let mut out = BufWriter::with_capacity(GRAPH_WRITE_BUF_SIZE, File::create(&graph_path)?);
    out.write_all(DENSE_MAGIC)?;
    out.write_all(&nodes.to_le_bytes())?;
    out.write_all(&0u32.to_le_bytes())?; // placeholder edge count at offset 12
    out.write_all(&active_len.to_le_bytes())?;
    if !active.is_empty() {
        let active_bytes = unsafe {
            std::slice::from_raw_parts(active.as_ptr() as *const u8, active.len() * 4)
        };
        out.write_all(active_bytes)?;
    }

    if active.is_empty() {
        let fwd_dw = DirectionWriter::new(&mut out, 0, None)?;
        let _ = fwd_dw.finish()?;
        let rev_dw = DirectionWriter::new(&mut out, 0, Some(0))?;
        let _ = rev_dw.finish()?;
        out.flush()?;
        File::create(work_dir.join("sampled_edges.bin"))?;
        let graph_bytes = fs::metadata(&graph_path)?.len();
        println!(
            "{{\"nodes_in_id_range\":{},\"edges\":0,\"graph_bytes\":{}}}",
            nodes, graph_bytes
        );
        io::stdout().flush()?;
        return Ok(());
    }

    // Stage 5: Forward block + reverse bucket scatter (pipelined producer-consumer)
    let mut rev_writers: Vec<BucketWriter> = Vec::with_capacity(num_buckets);
    for b in 0..num_buckets {
        let p = rev_guard.path.join(format!("b-{b:03}"));
        rev_writers.push(BucketWriter::create(p)?);
    }

    let active_len_u64 = active_len as u64;
    let rev_shift = (32 - active_len.leading_zeros()).saturating_sub(bits);
    let mut fwd_dw = DirectionWriter::new(&mut out, active_len, None)?;
    let mut sampled_edges: Vec<u64> = Vec::with_capacity(MAX_SAMPLE_EDGES + 64);
    let mut seen_edges: u64 = 0;

    let fwd_dir = &fwd_guard.path;
    let mapping_ref = &mapping;
    let max_in_flight = (SORT_WORKERS + 2).min(num_buckets);
    let (work_tx, work_rx) = mpsc::channel::<usize>();
    let work_rx = Mutex::new(work_rx);
    let work_rx_ref = &work_rx;
    thread::scope(|s| -> io::Result<()> {
        let (res_tx, res_rx) = mpsc::channel::<(usize, io::Result<Vec<u64>>)>();

        for _ in 0..SORT_WORKERS.min(num_buckets) {
            let tx = res_tx.clone();
            s.spawn(move || {
                loop {
                    let b = match work_rx_ref.lock().ok().and_then(|rx| rx.recv().ok()) {
                        Some(b) => b,
                        None => break,
                    };
                    let p = fwd_dir.join(format!("b-{b:03}"));
                    let res = (|| -> io::Result<Vec<u64>> {
                        let mut keys = read_bucket_u64(&p)?;
                        let _ = fs::remove_file(&p);
                        for k in &mut keys {
                            let a = (*k >> 32) as usize;
                            let d = (*k & 0xffff_ffff) as usize;
                            *k = ((mapping_ref[a] as u64) << 32) | (mapping_ref[d] as u64);
                        }
                        radix_sort_u64(&mut keys);
                        keys.dedup();
                        Ok(keys)
                    })();
                    if tx.send((b, res)).is_err() {
                        break;
                    }
                }
            });
        }
        drop(res_tx);

        let mut next_to_send = 0usize;
        while next_to_send < max_in_flight {
            let _ = work_tx.send(next_to_send);
            next_to_send += 1;
        }

        let mut next_to_encode = 0usize;
        let mut reorder: BTreeMap<usize, Vec<u64>> = BTreeMap::new();
        while next_to_encode < num_buckets {
            let (b, res) = res_rx
                .recv()
                .map_err(|_| err("forward sort worker exited unexpectedly"))?;
            let keys = match res {
                Ok(k) => k,
                Err(e) => {
                    drop(work_tx);
                    return Err(e);
                }
            };
            reorder.insert(b, keys);
            while let Some(keys) = reorder.remove(&next_to_encode) {
                for key in keys {
                    let dense_a = (key >> 32) as u32;
                    let dense_d = (key & 0xffff_ffff) as u32;
                    fwd_dw.push(dense_a, dense_d)?;

                    let rev_bucket = if is_pow2 {
                        ((dense_d >> rev_shift) as usize).min(max_bucket)
                    } else {
                        ((dense_d as u64) * num_buckets_u64 / active_len_u64) as usize
                    };
                    let rev_key = ((dense_d as u64) << 32) | (dense_a as u64);
                    rev_writers[rev_bucket].push(rev_key)?;

                    if seen_edges < MAX_SAMPLE_EDGES as u64 || (seen_edges & 0x1ffff) == 0 {
                        let orig_key = ((active[dense_a as usize] as u64) << 32)
                            | (active[dense_d as usize] as u64);
                        sampled_edges.push(orig_key);
                    }
                    seen_edges += 1;
                }
                next_to_encode += 1;
                if next_to_send < num_buckets {
                    let _ = work_tx.send(next_to_send);
                    next_to_send += 1;
                }
            }
        }
        drop(work_tx);
        Ok(())
    })?;

    if sampled_edges.len() > MAX_SAMPLE_EDGES {
        let len = sampled_edges.len();
        sampled_edges = (0..MAX_SAMPLE_EDGES)
            .map(|i| sampled_edges[i * len / MAX_SAMPLE_EDGES])
            .collect();
    }

    drop(mapping);
    drop(active);

    let total_edges = fwd_dw.finish()?;
    if total_edges >= (1u64 << 32) {
        return Err(err("Packed format requires fewer than 2^32 edges"));
    }

    for mut w in rev_writers {
        w.flush()?;
    }

    // Write sampled_edges.bin
    {
        let mut s_out = BufWriter::with_capacity(
            64 * 1024,
            File::create(work_dir.join("sampled_edges.bin"))?,
        );
        for key in &sampled_edges {
            s_out.write_all(&key.to_le_bytes())?;
        }
        s_out.flush()?;
    }
    drop(sampled_edges);

    // Stage 6: Reverse block (pipelined producer-consumer, no dedup needed)
    let mut rev_dw = DirectionWriter::new(&mut out, active_len, Some(total_edges))?;
    let rev_dir = &rev_guard.path;
    let (work_tx, work_rx) = mpsc::channel::<usize>();
    let work_rx = Mutex::new(work_rx);
    let work_rx_ref = &work_rx;
    thread::scope(|s| -> io::Result<()> {
        let (res_tx, res_rx) = mpsc::channel::<(usize, io::Result<Vec<u64>>)>();

        for _ in 0..SORT_WORKERS.min(num_buckets) {
            let tx = res_tx.clone();
            s.spawn(move || {
                loop {
                    let b = match work_rx_ref.lock().ok().and_then(|rx| rx.recv().ok()) {
                        Some(b) => b,
                        None => break,
                    };
                    let p = rev_dir.join(format!("b-{b:03}"));
                    let res = (|| -> io::Result<Vec<u64>> {
                        let mut keys = read_bucket_u64(&p)?;
                        let _ = fs::remove_file(&p);
                        radix_sort_u64(&mut keys);
                        Ok(keys)
                    })();
                    if tx.send((b, res)).is_err() {
                        break;
                    }
                }
            });
        }
        drop(res_tx);

        let mut next_to_send = 0usize;
        while next_to_send < max_in_flight {
            let _ = work_tx.send(next_to_send);
            next_to_send += 1;
        }

        let mut next_to_encode = 0usize;
        let mut reorder: BTreeMap<usize, Vec<u64>> = BTreeMap::new();
        while next_to_encode < num_buckets {
            let (b, res) = res_rx
                .recv()
                .map_err(|_| err("reverse sort worker exited unexpectedly"))?;
            let keys = match res {
                Ok(k) => k,
                Err(e) => {
                    drop(work_tx);
                    return Err(e);
                }
            };
            reorder.insert(b, keys);
            while let Some(keys) = reorder.remove(&next_to_encode) {
                for key in keys {
                    rev_dw.push((key >> 32) as u32, (key & 0xffff_ffff) as u32)?;
                }
                next_to_encode += 1;
                if next_to_send < num_buckets {
                    let _ = work_tx.send(next_to_send);
                    next_to_send += 1;
                }
            }
        }
        drop(work_tx);
        Ok(())
    })?;

    let _ = rev_dw.finish()?;

    // Patch total edge count at offset 12 in graph.bin
    out.seek(SeekFrom::Start(12))?;
    out.write_all(&(total_edges as u32).to_le_bytes())?;
    out.flush()?;

    let graph_bytes = fs::metadata(&graph_path)?.len();
    println!(
        "{{\"nodes_in_id_range\":{},\"edges\":{},\"graph_bytes\":{}}}",
        nodes, total_edges, graph_bytes
    );
    io::stdout().flush()?;
    Ok(())
}

fn main() {
    let args: Vec<_> = env::args_os().collect();
    if args.len() != 3 {
        eprintln!("usage: graph_builder <dumps_dir> <work_dir>");
        std::process::exit(2);
    }
    if let Err(e) = run(Path::new(&args[1]), Path::new(&args[2])) {
        eprintln!("graph_builder: {e}");
        std::process::exit(1);
    }
}
