//! Bounded-memory external sort for little-endian u64 edge keys.
use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::env;
use std::fs::{self, File};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::{Path, PathBuf};

const CHUNK: usize = 8 * 1024 * 1024; // 64 MiB of u64 values
const FAN_IN: usize = 64;
const MERGE_BATCH: usize = 16;

fn next<R: Read>(r: &mut R) -> io::Result<Option<u64>> {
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
fn merge(paths: &[PathBuf], writer: &mut dyn Write) -> io::Result<()> {
    let mut readers: Vec<_> = paths
        .iter()
        .map(|p| File::open(p).map(|f| BufReader::with_capacity(256 * 1024, f)))
        .collect::<io::Result<_>>()?;
    let mut heap = BinaryHeap::new();
    for (i, r) in readers.iter_mut().enumerate() {
        if let Some(v) = next(r)? {
            heap.push(Reverse((v, i)));
        }
    }
    let mut previous = None;
    while let Some(Reverse((value, i))) = heap.pop() {
        if previous != Some(value) {
            writer.write_all(&value.to_le_bytes())?;
            previous = Some(value);
        }
        if let Some(v) = next(&mut readers[i])? {
            heap.push(Reverse((v, i)));
        }
    }
    Ok(())
}
fn run(dir: &Path, swap: bool) -> io::Result<()> {
    fs::create_dir(dir)?;
    let chunk = env::var("SDOW_EDGE_SORT_CHUNK_KEYS")
        .ok()
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(CHUNK)
        .clamp(1, CHUNK);
    let fan_in = env::var("SDOW_EDGE_SORT_FAN_IN")
        .ok()
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(FAN_IN)
        .clamp(2, FAN_IN);
    let stdin = io::stdin();
    let mut input = BufReader::with_capacity(1024 * 1024, stdin.lock());
    let mut paths = Vec::new();
    let mut serial = 0u64;
    loop {
        let mut values = Vec::with_capacity(chunk);
        while values.len() < chunk {
            match next(&mut input)? {
                Some(v) => values.push(if swap { v.rotate_left(32) } else { v }),
                None => break,
            }
        }
        if values.is_empty() {
            break;
        }
        values.sort_unstable();
        values.dedup();
        let path = dir.join(format!("run-{serial:08}"));
        serial += 1;
        let mut out = BufWriter::with_capacity(1024 * 1024, File::create(&path)?);
        for v in values {
            out.write_all(&v.to_le_bytes())?;
        }
        out.flush()?;
        paths.push(path);
    }
    while paths.len() > fan_in {
        let mut merged = Vec::new();
        for group in paths.chunks(fan_in.min(MERGE_BATCH)) {
            if group.len() == 1 {
                merged.push(group[0].clone());
                continue;
            }
            let path = dir.join(format!("run-{serial:08}"));
            serial += 1;
            let mut out = BufWriter::with_capacity(1024 * 1024, File::create(&path)?);
            merge(group, &mut out)?;
            out.flush()?;
            for p in group {
                fs::remove_file(p)?;
            }
            merged.push(path);
        }
        paths = merged;
    }
    let stdout = io::stdout();
    let mut output = BufWriter::with_capacity(1024 * 1024, stdout.lock());
    merge(&paths, &mut output)?;
    output.flush()?;
    for p in paths {
        fs::remove_file(p)?;
    }
    fs::remove_dir(dir)?;
    Ok(())
}
fn main() {
    let args: Vec<_> = env::args_os().collect();
    if args.len() != 3 || !(args[2] == "forward" || args[2] == "reverse") {
        eprintln!("usage: edge_sort TEMP_DIR forward|reverse");
        std::process::exit(2);
    }
    if let Err(e) = run(Path::new(&args[1]), args[2] == "reverse") {
        eprintln!("edge sort: {e}");
        std::process::exit(1);
    }
}
