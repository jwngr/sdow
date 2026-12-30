//! Zero-dependency Rust graph packer producing sdow-packed-v3 graph.bin bit-for-bit.
use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::env;
use std::fs::{self, File};
use std::io::{self, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

const _: () = assert!(cfg!(target_endian = "little"));

const DENSE_MAGIC: &[u8; 8] = b"\0\0\0\0SDW3";
const READ_BUF_BYTES: usize = 4 * 1024 * 1024;
const DATA_FLUSH_BYTES: usize = 1024 * 1024;
const DEFAULT_CHUNK_KEYS: usize = 32 * 1024 * 1024; // 256 MiB of u64 keys
const FAN_IN: usize = 64;
const MERGE_BATCH: usize = 16;

struct KeyReader {
    file: File,
    buf: Vec<u8>,
    pos: usize,
    len: usize,
}

impl KeyReader {
    fn new(file: File, capacity: usize) -> Self {
        let cap = (capacity.max(8) / 8) * 8;
        Self {
            file,
            buf: vec![0u8; cap],
            pos: 0,
            len: 0,
        }
    }

    #[inline]
    fn next_key(&mut self) -> io::Result<Option<u64>> {
        if self.pos >= self.len {
            self.pos = 0;
            self.len = 0;
            loop {
                let n = self.file.read(&mut self.buf[self.len..])?;
                if n == 0 {
                    break;
                }
                self.len += n;
                if self.len >= self.buf.len() {
                    break;
                }
            }
            if self.len == 0 {
                return Ok(None);
            }
            if self.len % 8 != 0 {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "partial edge key",
                ));
            }
        }
        let b = &self.buf[self.pos..self.pos + 8];
        self.pos += 8;
        Ok(Some(u64::from_le_bytes([
            b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7],
        ])))
    }
}

struct DirectionWriter<'a> {
    out: &'a mut BufWriter<File>,
    header_pos: u64,
    active_len: u32,
    expected_count: u64,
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
        expected_count: u64,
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
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Encoded links must fit in 32-bit byte offsets per direction",
                ));
            }
            self.entries.extend_from_slice(&(self.start as u32).to_le_bytes());
            self.entries.extend_from_slice(&self.degree.to_le_bytes());
            self.emitted += self.degree as u64;
        }
        Ok(())
    }

    #[inline]
    fn push(&mut self, node: u32, neighbor: u32) -> io::Result<()> {
        if node >= self.active_len {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Invalid or unsorted page ID",
            ));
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
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Invalid or unsorted page ID",
                ));
            }
        }

        if neighbor >= self.active_len
            || neighbor < self.last_neighbor
            || (self.degree > 0 && neighbor == self.last_neighbor)
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Invalid or unsorted neighbor",
            ));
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

    fn finish(mut self) -> io::Result<()> {
        self.finish_node()?;
        if self.emitted != self.expected_count {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Edge count changed",
            ));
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
        Ok(())
    }
}

fn write_run(path: &Path, keys: &[u64]) -> io::Result<()> {
    let mut w = BufWriter::with_capacity(1024 * 1024, File::create(path)?);
    let bytes = unsafe { std::slice::from_raw_parts(keys.as_ptr() as *const u8, keys.len() * 8) };
    w.write_all(bytes)?;
    w.flush()?;
    Ok(())
}

fn pack_graph(work_dir: &Path, nodes: u32) -> io::Result<()> {
    if nodes == 0 || nodes == u32::MAX {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Packed format requires a nonempty page set and fewer than 2^32 IDs",
        ));
    }

    let edges_path = work_dir.join("edges.bin");
    let edges_meta = fs::metadata(&edges_path)?;
    if edges_meta.len() % 8 != 0 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Packed edge input has a partial key",
        ));
    }
    let count_u64 = edges_meta.len() / 8;
    if count_u64 >= (1u64 << 32) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Packed format requires fewer than 2^32 edges",
        ));
    }
    let count = count_u64 as u32;

    // Pass 1: discover active page IDs and build mapping
    let mut mapping = vec![0u32; nodes as usize];
    {
        let mut reader = KeyReader::new(File::open(&edges_path)?, READ_BUF_BYTES);
        while let Some(key) = reader.next_key()? {
            let a = (key >> 32) as u32;
            let b = (key & 0xffff_ffff) as u32;
            if a >= nodes || b >= nodes {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Invalid edge endpoint",
                ));
            }
            mapping[a as usize] = 1;
            mapping[b as usize] = 1;
        }
    }

    let mut active = Vec::<u32>::new();
    for (page_id, used) in mapping.iter_mut().enumerate() {
        if *used != 0 {
            *used = active.len() as u32;
            active.push(page_id as u32);
        }
    }
    let active_len = active.len() as u32;

    // Write header + active table
    let graph_path = work_dir.join("graph.bin");
    let mut out = BufWriter::with_capacity(1024 * 1024, File::create(&graph_path)?);
    out.write_all(DENSE_MAGIC)?;
    out.write_all(&nodes.to_le_bytes())?;
    out.write_all(&count.to_le_bytes())?;
    out.write_all(&active_len.to_le_bytes())?;
    if !active.is_empty() {
        let active_bytes = unsafe {
            std::slice::from_raw_parts(active.as_ptr() as *const u8, active.len() * 4)
        };
        out.write_all(active_bytes)?;
    }
    drop(active);

    // Pass 2: Forward block
    {
        let mut dw = DirectionWriter::new(&mut out, active_len, count_u64)?;
        let mut reader = KeyReader::new(File::open(&edges_path)?, READ_BUF_BYTES);
        while let Some(key) = reader.next_key()? {
            let a = (key >> 32) as usize;
            let b = (key & 0xffff_ffff) as usize;
            dw.push(mapping[a], mapping[b])?;
        }
        dw.finish()?;
    }

    // Pass 3: Reverse block (in-memory sort if 1 chunk, else external merge sort)
    let chunk_keys = env::var("SDOW_PACK_CHUNK_KEYS")
        .ok()
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(DEFAULT_CHUNK_KEYS)
        .max(1);

    let sort_dir = work_dir.join(".pack-rev-sort");
    let mut runs: Vec<PathBuf> = Vec::new();
    let mut buf: Vec<u64> = Vec::new();
    let mut reader = KeyReader::new(File::open(&edges_path)?, READ_BUF_BYTES);

    while let Some(key) = reader.next_key()? {
        let a = (key >> 32) as usize;
        let b = (key & 0xffff_ffff) as usize;
        let rev_key = ((mapping[b] as u64) << 32) | (mapping[a] as u64);
        buf.push(rev_key);
        if buf.len() >= chunk_keys {
            buf.sort_unstable();
            if runs.is_empty() {
                if sort_dir.exists() {
                    fs::remove_dir_all(&sort_dir)?;
                }
                fs::create_dir(&sort_dir)?;
            }
            let run_path = sort_dir.join(format!("run-{:08}", runs.len()));
            write_run(&run_path, &buf)?;
            runs.push(run_path);
            buf.clear();
        }
    }

    if runs.is_empty() {
        buf.sort_unstable();
        let mut dw = DirectionWriter::new(&mut out, active_len, count_u64)?;
        for key in buf {
            dw.push((key >> 32) as u32, (key & 0xffff_ffff) as u32)?;
        }
        dw.finish()?;
    } else {
        if !buf.is_empty() {
            buf.sort_unstable();
            let run_path = sort_dir.join(format!("run-{:08}", runs.len()));
            write_run(&run_path, &buf)?;
            runs.push(run_path);
            buf.clear();
        }
        drop(buf);

        let mut serial = runs.len();
        while runs.len() > FAN_IN {
            let mut next_runs: Vec<PathBuf> = Vec::new();
            for group in runs.chunks(MERGE_BATCH) {
                if group.len() == 1 {
                    next_runs.push(group[0].clone());
                    continue;
                }
                let merged_path = sort_dir.join(format!("run-{serial:08}"));
                serial += 1;
                let mut g_readers: Vec<KeyReader> = Vec::with_capacity(group.len());
                let mut g_heap: BinaryHeap<Reverse<(u64, usize)>> = BinaryHeap::new();
                for (i, p) in group.iter().enumerate() {
                    let mut r = KeyReader::new(File::open(p)?, 256 * 1024);
                    if let Some(v) = r.next_key()? {
                        g_heap.push(Reverse((v, i)));
                    }
                    g_readers.push(r);
                }
                {
                    let mut merged_out =
                        BufWriter::with_capacity(1024 * 1024, File::create(&merged_path)?);
                    while let Some(Reverse((key, i))) = g_heap.pop() {
                        merged_out.write_all(&key.to_le_bytes())?;
                        if let Some(v) = g_readers[i].next_key()? {
                            g_heap.push(Reverse((v, i)));
                        }
                    }
                    merged_out.flush()?;
                }
                drop(g_readers);
                for p in group {
                    fs::remove_file(p)?;
                }
                next_runs.push(merged_path);
            }
            runs = next_runs;
        }

        let mut readers: Vec<KeyReader> = Vec::with_capacity(runs.len());
        let mut heap: BinaryHeap<Reverse<(u64, usize)>> = BinaryHeap::new();
        for (i, p) in runs.iter().enumerate() {
            let mut r = KeyReader::new(File::open(p)?, 256 * 1024);
            if let Some(v) = r.next_key()? {
                heap.push(Reverse((v, i)));
            }
            readers.push(r);
        }

        let mut dw = DirectionWriter::new(&mut out, active_len, count_u64)?;
        while let Some(Reverse((key, i))) = heap.pop() {
            dw.push((key >> 32) as u32, (key & 0xffff_ffff) as u32)?;
            if let Some(v) = readers[i].next_key()? {
                heap.push(Reverse((v, i)));
            }
        }
        dw.finish()?;
        drop(readers);

        for p in &runs {
            let _ = fs::remove_file(p);
        }
        let _ = fs::remove_dir(&sort_dir);
    }

    out.flush()?;
    let graph_bytes = fs::metadata(&graph_path)?.len();
    println!(
        "{{\"nodes_in_id_range\":{},\"edges\":{},\"active\":{},\"graph_bytes\":{}}}",
        nodes, count, active_len, graph_bytes
    );
    Ok(())
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() != 3 {
        eprintln!("usage: pack_graph <work_dir> <nodes>");
        std::process::exit(2);
    }
    let work_dir = Path::new(&args[1]);
    let nodes: u32 = match args[2].parse() {
        Ok(n) => n,
        Err(_) => {
            eprintln!("invalid nodes value: {}", args[2]);
            std::process::exit(2);
        }
    };
    if let Err(e) = pack_graph(work_dir, nodes) {
        eprintln!("pack_graph: {e}");
        std::process::exit(1);
    }
}
