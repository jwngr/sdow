//! Prepare page, redirect, and link-target indexes from MediaWiki SQL dumps.
//!
//! The parser intentionally accepts the dump's INSERT form and validates the
//! table schema before interpreting rows. Titles remain byte strings throughout.
use std::collections::hash_map::DefaultHasher;
use std::env;
use std::fs::{self, File};
use std::hash::{Hash, Hasher};
use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Child, Command, Stdio};

#[link(name = "sqlite3")]
unsafe extern "C" {
    fn sqlite3_open(filename: *const i8, db: *mut *mut Sqlite) -> i32;
    fn sqlite3_close(db: *mut Sqlite) -> i32;
    fn sqlite3_exec(db: *mut Sqlite, sql: *const i8, cb: *mut (), arg: *mut (), err: *mut *mut i8) -> i32;
    fn sqlite3_prepare_v2(db: *mut Sqlite, sql: *const i8, n: i32, stmt: *mut *mut Statement, tail: *mut *const i8) -> i32;
    fn sqlite3_bind_int64(stmt: *mut Statement, index: i32, value: i64) -> i32;
    fn sqlite3_bind_blob(stmt: *mut Statement, index: i32, value: *const u8, n: i32, destructor: *const ()) -> i32;
    fn sqlite3_step(stmt: *mut Statement) -> i32;
    fn sqlite3_reset(stmt: *mut Statement) -> i32;
    fn sqlite3_clear_bindings(stmt: *mut Statement) -> i32;
    fn sqlite3_finalize(stmt: *mut Statement) -> i32;
}
#[repr(C)] struct Sqlite { _opaque: [u8; 0] }
#[repr(C)] struct Statement { _opaque: [u8; 0] }
const SQLITE_OK: i32 = 0;
const SQLITE_DONE: i32 = 101;
const SQLITE_TRANSIENT: *const () = usize::MAX as *const ();

struct ChildCleanup(Child);
impl Drop for ChildCleanup {
    fn drop(&mut self) {
        if self.0.try_wait().ok().flatten().is_none() {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

fn sql_exec(db: *mut Sqlite, sql: &str) -> Result<(), String> {
    let c = std::ffi::CString::new(sql).map_err(|e| e.to_string())?;
    let rc = unsafe { sqlite3_exec(db, c.as_ptr(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut()) };
    if rc == SQLITE_OK { Ok(()) } else { Err(format!("SQLite statement failed ({rc}): {sql}")) }
}
struct Insert(*mut Statement);
impl Insert {
    fn new(db: *mut Sqlite, sql: &str) -> Result<Self, String> {
        let c = std::ffi::CString::new(sql).map_err(|e| e.to_string())?;
        let mut stmt = std::ptr::null_mut();
        let rc = unsafe { sqlite3_prepare_v2(db, c.as_ptr(), -1, &mut stmt, std::ptr::null_mut()) };
        if rc == SQLITE_OK { Ok(Self(stmt)) } else { Err(format!("could not prepare SQLite insert ({rc})")) }
    }
    fn run(&mut self, values: &[i64], blob: Option<(usize, &[u8])>) -> Result<(), String> {
        for (i, value) in values.iter().enumerate() {
            let index = i + 1 + usize::from(blob.is_some_and(|(blob_index, _)| i + 1 >= blob_index));
            let rc = unsafe { sqlite3_bind_int64(self.0, index as i32, *value) };
            if rc != SQLITE_OK { return Err(format!("SQLite bind failed ({rc})")); }
        }
        if let Some((index, bytes)) = blob {
            let rc = unsafe { sqlite3_bind_blob(self.0, index as i32, bytes.as_ptr(), bytes.len() as i32, SQLITE_TRANSIENT) };
            if rc != SQLITE_OK { return Err(format!("SQLite blob bind failed ({rc})")); }
        }
        let rc = unsafe { sqlite3_step(self.0) };
        unsafe { sqlite3_reset(self.0); sqlite3_clear_bindings(self.0); }
        if rc == SQLITE_DONE { Ok(()) } else { Err(format!("SQLite insert failed ({rc})")) }
    }
}
impl Drop for Insert { fn drop(&mut self) { unsafe { sqlite3_finalize(self.0); } } }

struct Titles { slots: Vec<(u32, u32)>, bytes: Vec<u8>, used: usize }
impl Titles {
    fn new() -> Self { Self { slots: vec![(0, 0); 1 << 20], bytes: Vec::new(), used: 0 } }
    fn hash(title: &[u8]) -> usize { let mut h = DefaultHasher::new(); title.hash(&mut h); h.finish() as usize }
    fn resize(&mut self) {
        let old_len = self.slots.len();
        let old = std::mem::replace(&mut self.slots, vec![(0, 0); old_len * 2]);
        for (offset, id) in old.into_iter().filter(|x| x.1 != 0) {
            let len = u16::from_le_bytes([self.bytes[offset as usize], self.bytes[offset as usize + 1]]) as usize;
            let title = &self.bytes[offset as usize + 2..offset as usize + 2 + len];
            let mut slot = Self::hash(title) & (self.slots.len() - 1);
            while self.slots[slot].1 != 0 { slot = (slot + 1) & (self.slots.len() - 1); }
            self.slots[slot] = (offset, id);
        }
    }
    fn get(&self, title: &[u8]) -> u32 {
        let mut slot = Self::hash(title) & (self.slots.len() - 1);
        loop {
            let (offset, id) = self.slots[slot];
            if id == 0 { return 0; }
            let at = offset as usize;
            let len = u16::from_le_bytes([self.bytes[at], self.bytes[at + 1]]) as usize;
            if len == title.len() && self.bytes[at + 2..at + 2 + len] == *title { return id; }
            slot = (slot + 1) & (self.slots.len() - 1);
        }
    }
    fn add(&mut self, title: &[u8], id: u32) -> Result<(), String> {
        if title.len() >= u16::MAX as usize { return Err("title exceeds supported 65534-byte length".into()); }
        if self.get(title) != 0 { return Err(format!("duplicate page title for page ID {id}")); }
        if (self.bytes.len() + 2 + title.len()) > u32::MAX as usize { return Err("title index exceeds 4 GiB".into()); }
        if self.used * 10 >= self.slots.len() * 7 { self.resize(); }
        let offset = self.bytes.len() as u32;
        self.bytes.extend_from_slice(&(title.len() as u16).to_le_bytes());
        self.bytes.extend_from_slice(title);
        let mut slot = Self::hash(title) & (self.slots.len() - 1);
        while self.slots[slot].1 != 0 { slot = (slot + 1) & (self.slots.len() - 1); }
        self.slots[slot] = (offset, id);
        self.used += 1;
        Ok(())
    }
}

fn unescape(raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(raw.len()); let mut i = 0;
    while i < raw.len() {
        if raw[i] == b'\\' && i + 1 < raw.len() {
            i += 1;
            out.push(match raw[i] { b'0'=>0, b'n'=>b'\n', b'r'=>b'\r', b't'=>b'\t', b'b'=>8, b'Z'=>26, x=>x });
        } else { out.push(raw[i]); }
        i += 1;
    }
    out
}
pub fn fields(row: &[u8]) -> Result<Vec<Option<Vec<u8>>>, String> {
    if row.len() < 2 || row[0] != b'(' || *row.last().unwrap() != b')' { return Err("malformed SQL tuple".into()); }
    let b = &row[1..row.len()-1]; let mut out = Vec::new(); let mut i = 0;
    loop {
        if i >= b.len() { return Err("missing SQL tuple field".into()); }
        if b[i] == b'\'' {
            i += 1; let mut raw = Vec::new();
            loop {
                if i >= b.len() { return Err("unterminated quoted SQL field".into()); }
                if b[i] == b'\\' {
                    if i + 1 >= b.len() { return Err("trailing SQL escape".into()); }
                    raw.push(b'\\'); raw.push(b[i + 1]); i += 2;
                } else if b[i] == b'\'' { i += 1; break; }
                else { raw.push(b[i]); i += 1; }
            }
            out.push(Some(unescape(&raw)));
        } else {
            let start = i; while i < b.len() && b[i] != b',' { i += 1; }
            let raw = &b[start..i];
            if raw.is_empty() { return Err("empty unquoted SQL field".into()); }
            out.push(if raw == b"NULL" { None } else { Some(raw.to_vec()) });
        }
        if i == b.len() { break; }
        if b[i] != b',' { return Err("unexpected SQL tuple delimiter".into()); }
        i += 1;
    }
    Ok(out)
}
fn number(field: &Option<Vec<u8>>, name: &str) -> Result<u32, String> {
    let raw = field.as_ref().ok_or_else(|| format!("NULL {name}"))?;
    let s = std::str::from_utf8(raw).map_err(|_| format!("invalid {name}"))?;
    let n: u64 = s.parse().map_err(|_| format!("invalid {name}: {s}"))?;
    u32::try_from(n).map_err(|_| format!("{name} exceeds u32"))
}
fn target_number(field: &Option<Vec<u8>>) -> Result<i64, String> {
    let raw = field.as_ref().ok_or("NULL lt_id")?;
    let s = std::str::from_utf8(raw).map_err(|_| "invalid lt_id")?;
    let n = s.parse::<u64>().map_err(|_| format!("invalid lt_id: {s}"))?;
    i64::try_from(n).map_err(|_| format!("lt_id exceeds SQLite's signed 64-bit range: {s}"))
}
fn is_main_namespace(field: &Option<Vec<u8>>) -> bool { field.as_deref() == Some(b"0") }
fn read_line_bounded(input: &mut impl BufRead, line: &mut Vec<u8>, max: usize) -> Result<usize, String> {
    loop {
        let available = input.fill_buf().map_err(|e| e.to_string())?;
        if available.is_empty() { return Ok(line.len()); }
        let take = available.iter().position(|&b| b == b'\n').map_or(available.len(), |i| i + 1);
        if take > max.saturating_sub(line.len()) { return Err(format!("SQL line exceeds SDOW_DUMP_MAX_LINE_BYTES ({max}); check the dump or raise the limit")); }
        let done = available[take - 1] == b'\n';
        line.extend_from_slice(&available[..take]);
        input.consume(take);
        if done { return Ok(line.len()); }
    }
}
pub fn table_rows(path: &Path, table: &str, expected: &[&[u8]], mut row: impl FnMut(Vec<Option<Vec<u8>>>) -> Result<(), String>) -> Result<(), String> {
    let mut child = ChildCleanup(Command::new("gzip").arg("-dc").arg(path).stdout(Stdio::piped()).stderr(Stdio::inherit()).spawn().map_err(|e| format!("cannot start gzip for {}: {e}", path.display()))?);
    let stdout = child.0.stdout.take().unwrap(); let mut input = BufReader::with_capacity(1024*1024, stdout);
    let max_line = match env::var("SDOW_DUMP_MAX_LINE_BYTES") {
        Ok(raw) => raw.parse::<usize>().ok().filter(|&n| n > 0).ok_or_else(|| "SDOW_DUMP_MAX_LINE_BYTES must be a positive integer".to_string())?,
        Err(env::VarError::NotPresent) => 64 * 1024 * 1024,
        Err(e) => return Err(format!("cannot read SDOW_DUMP_MAX_LINE_BYTES: {e}")),
    };
    let mut line = Vec::new(); let mut in_schema = false; let mut columns: Vec<Vec<u8>> = Vec::new(); let mut in_values = false; let mut records=0u64; let mut seen_schema=false;
    loop {
        line.clear(); let n=read_line_bounded(&mut input, &mut line, max_line).map_err(|e| format!("read {}: {e}", path.display()))?; if n==0 { break; }
        let trimmed = line.iter().position(|x| !x.is_ascii_whitespace()).map(|i| &line[i..]).unwrap_or(&[]);
        if trimmed.starts_with(b"CREATE TABLE ") { if in_values || in_schema { return Err(format!("unterminated SQL statement in {}",path.display())); }
            let prefix=format!("CREATE TABLE `{table}`");
            if !trimmed.starts_with(prefix.as_bytes()) || !trimmed.get(prefix.len()).is_some_and(|c| c.is_ascii_whitespace() || *c==b'(') { return Err(format!("unexpected table in {}: expected {table}",path.display())); }
            in_schema=true; columns.clear(); continue; }
        if trimmed.starts_with(b"INSERT INTO ") { if in_values || in_schema { return Err(format!("unterminated SQL statement in {}",path.display())); }
            let prefix=format!("INSERT INTO `{table}`");
            if !trimmed.starts_with(prefix.as_bytes()) || !trimmed.get(prefix.len()).is_some_and(|c| c.is_ascii_whitespace() || *c==b'(') { return Err(format!("unexpected table in {}: expected {table}",path.display())); }
            if columns.len()<expected.len() || columns.iter().take(expected.len()).map(Vec::as_slice).ne(expected.iter().copied()) { return Err(format!("unexpected {table} schema in {}",path.display())); }
            let rest=&trimmed[prefix.len()..];
            let rest=rest.iter().position(|c| !c.is_ascii_whitespace()).map(|i| &rest[i..]).unwrap_or(&[]);
            let values=rest.strip_prefix(b"VALUES").ok_or_else(||format!("unsupported {table} INSERT: expected VALUES in {}",path.display()))?;
            in_values=true; parse_values(values,path,table,&mut row,&mut records,&mut in_values)?; continue;
        }
        if in_schema { if trimmed.starts_with(b"`") { if let Some(end)=trimmed[1..].iter().position(|x|*x==b'`') { columns.push(trimmed[1..1+end].to_vec()); } }
            else if trimmed.starts_with(b")") {
                if columns.len()<expected.len() || columns.iter().take(expected.len()).map(Vec::as_slice).ne(expected.iter().copied()) { return Err(format!("unexpected {table} schema in {}",path.display())); }
                seen_schema=true; in_schema=false;
            } continue; }
        if in_values { parse_values(trimmed,path,table,&mut row,&mut records,&mut in_values)?; }
    }
    drop(input); let status=child.0.wait().map_err(|e|e.to_string())?;
    if !status.success() { return Err(format!("gzip failed for {}",path.display())); }
    if in_schema || in_values { return Err(format!("unterminated SQL statement in {}",path.display())); }
    if !seen_schema { return Err(format!("missing {table} schema in {}",path.display())); }
    Ok(())
}
fn parse_values(path: &[u8], file: &Path, table: &str, row: &mut impl FnMut(Vec<Option<Vec<u8>>>) -> Result<(),String>, records:&mut u64, in_values:&mut bool) -> Result<(),String> {
    let mut i=0;
    while i<path.len() {
        while i<path.len() && (path[i].is_ascii_whitespace() || path[i]==b',') { i+=1; }
        if i==path.len() { break; }
        if path[i]==b';' { *in_values=false; i+=1; if path[i..].iter().any(|x| !x.is_ascii_whitespace()) { return Err(format!("trailing SQL after INSERT in {}",file.display())); } break; }
        if path[i]!=b'(' { return Err(format!("malformed {table} INSERT in {}",file.display())); }
        let start=i; i+=1; let mut quoted=false;
        while i<path.len() { let x=path[i]; if x==b'\\' && quoted { i+=2; continue; } if x==b'\'' { quoted=!quoted; } else if x==b')' && !quoted { break; } i+=1; }
        if i>=path.len() { return Err(format!("tuple spans lines in {}",file.display())); }
        let tuple=&path[start..=i];
        if table=="pagelinks" {
            let mut values = tuple[1..tuple.len()-1].split(|&b| b==b',');
            let digits = |s: &[u8]| !s.is_empty() && s.iter().all(u8::is_ascii_digit);
            let valid = match (values.next(), values.next(), values.next(), values.next()) {
                (Some(a), Some(b), Some(c), None) => digits(a) && digits(b.strip_prefix(b"-").unwrap_or(b)) && digits(c),
                _ => false,
            };
            if !valid {
                return Err(format!("malformed pagelinks numeric tuple in {}",file.display()));
            }
        }
        row(fields(tuple).map_err(|e|format!("{}: {e}",file.display()))?)?; *records+=1; i+=1;
    }
    Ok(())
}
fn page_slot<T: Clone>(v: &mut Vec<T>, id: u32, empty: T) -> Result<usize, String> {
    let at = id as usize;
    if at >= v.len() {
        let max_id = match env::var("SDOW_DUMP_PREPARE_MAX_PAGE_ID") {
            Ok(raw) => raw.parse::<u32>().map_err(|_|format!("SDOW_DUMP_PREPARE_MAX_PAGE_ID must be an unsigned 32-bit integer, got {raw:?}"))?,
            Err(env::VarError::NotPresent) => 100_000_000,
            Err(error) => return Err(format!("cannot read SDOW_DUMP_PREPARE_MAX_PAGE_ID: {error}")),
        };
        if id > max_id { return Err(format!("page ID {id} exceeds SDOW_DUMP_PREPARE_MAX_PAGE_ID ({max_id}); raise the limit only after checking available memory")); }
        let additional=at+1-v.len();
        v.try_reserve(additional).map_err(|e|format!("cannot allocate lookup through page ID {id}: {e}"))?;
        v.resize(at + 1, empty);
    }
    Ok(at)
}
fn open_db(path: &Path) -> Result<*mut Sqlite, String> {
    let c = std::ffi::CString::new(path.to_string_lossy().as_bytes()).map_err(|e|e.to_string())?;
    let mut db=std::ptr::null_mut(); let rc=unsafe{sqlite3_open(c.as_ptr(),&mut db)};
    if rc==SQLITE_OK { Ok(db) } else { Err(format!("cannot open stage database ({rc})")) }
}
fn prepare(dumps: &Path, work: &Path) -> Result<(), String> {
    fs::create_dir_all(work).map_err(|e|e.to_string())?;
    let db_path=work.join("stage.sqlite");
    let temp_db=work.join("stage.sqlite.partial");
    if db_path.exists() || temp_db.exists() || work.join("redirects.tsv").exists() || work.join("redirects.tsv.partial").exists() {
        return Err(format!("preparation outputs already exist in {}; inspect or remove the partial outputs and choose an empty work directory",work.display()));
    }
    let db=open_db(&temp_db)?;
    sql_exec(db,"PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=FILE; PRAGMA cache_size=-32768; CREATE TABLE pages(id INTEGER PRIMARY KEY, title BLOB UNIQUE, is_redirect INTEGER NOT NULL); CREATE TABLE target(id INTEGER PRIMARY KEY, page INTEGER); CREATE TABLE direct(src INTEGER PRIMARY KEY, dst INTEGER); CREATE TABLE redirects(src INTEGER PRIMARY KEY, dst INTEGER); CREATE TABLE excluded_redirects(id INTEGER PRIMARY KEY); BEGIN;")?;
    let mut page_insert=Insert::new(db,"INSERT INTO pages VALUES (?, ?, ?)")?;
    let mut titles=Titles::new(); let mut pages=vec![0u8]; let mut direct=vec![0u32];
    table_rows(&dumps.join("page.sql.gz"),"page",&[b"page_id",b"page_namespace",b"page_title",b"page_is_redirect"],|r|{
        if r.len()<4 {return Err("page row is missing required fields".into());}
        if !is_main_namespace(&r[1]) {return Ok(());}
        let id=number(&r[0],"page_id")?; if id==0 {return Err("page IDs must be positive".into());}
        let title=r[2].as_ref().ok_or("NULL page_title")?; let flag=number(&r[3],"page_is_redirect")?;
        if flag>1 {return Err(format!("invalid page_is_redirect value {flag}"));}
        let at=page_slot(&mut pages,id,0u8)?; if pages[at]!=0 {return Err(format!("duplicate page ID {id}"));}
        titles.add(title,id)?; pages[at]=(flag+1) as u8;
        page_insert.run(&[id as i64,flag as i64],Some((2,title)))
    })?;
    if pages.iter().all(|x|*x==0) {return Err("No namespace-zero pages found; check dump format".into());}
    drop(page_insert);
    sql_exec(db,"COMMIT; BEGIN;")?;

    let mut direct_insert=Insert::new(db,"INSERT INTO direct VALUES (?, ?)")?;
    let mut excluded_insert=Insert::new(db,"INSERT OR IGNORE INTO excluded_redirects VALUES (?)")?;
    table_rows(&dumps.join("redirect.sql.gz"),"redirect",&[b"rd_from",b"rd_namespace",b"rd_title",b"rd_interwiki"],|r|{
        if r.len()<4 {return Err("Redirect row is missing rd_interwiki".into());}
        if !is_main_namespace(&r[1]) {return Ok(());}
        let src=number(&r[0],"rd_from")?; let interwiki=r[3].as_deref().unwrap_or(&[]);
        let at=src as usize;
        if !interwiki.is_empty() { if at<pages.len()&&pages[at]!=0 {excluded_insert.run(&[src as i64],None)?;} return Ok(()); }
        let Some(title)=&r[2] else {return Err("NULL rd_title".into());}; let dst=titles.get(title);
        if dst!=0 && at<pages.len()&&pages[at]!=0 {
            let at=page_slot(&mut direct,src,0u32)?; if direct[at]!=0 {return Err(format!("duplicate redirect source {src}"));}
            direct[at]=dst; direct_insert.run(&[src as i64,dst as i64],None)?;
        }
        Ok(())
    })?;
    drop(direct_insert); drop(excluded_insert);
    sql_exec(db,"COMMIT; BEGIN;")?;

    // A redirect is excluded when it eventually reaches an interwiki row.
    let mut excluded=vec![false;pages.len()];
    let mut external=Vec::new();
    table_rows(&dumps.join("redirect.sql.gz"),"redirect",&[b"rd_from",b"rd_namespace",b"rd_title",b"rd_interwiki"],|r|{
        if r.len()>=4 && is_main_namespace(&r[1]) && r[3].as_ref().is_some_and(|x|!x.is_empty()) {
            let id=number(&r[0],"rd_from")? as usize; if id<pages.len()&&pages[id]!=0 {external.push(id);}
        } Ok(())
    })?;
    let mut state=Vec::new();
    state.try_reserve(pages.len()).map_err(|e|format!("cannot allocate redirect state for {} page IDs: {e}",pages.len()))?;
    state.resize(pages.len(),0u8);
    for id in external {state[id]=3;excluded[id]=true;}
    let mut chain=Vec::<usize>::new();
    for start in 1..direct.len() {if direct[start]==0||state[start]!=0 {continue;} chain.clear();let mut y=start;
        while y<direct.len()&&direct[y]!=0&&state[y]==0 {chain.push(y);state[y]=1;y=direct[y] as usize;}
        let blocked=y<state.len()&&state[y]==3;
        for &id in &chain {state[id]=if blocked {3} else {2};if blocked {excluded[id]=true;}}
    }
    let mut redirect_insert=Insert::new(db,"INSERT INTO redirects VALUES (?, ?)")?;
    for (src,&dst) in direct.iter().enumerate().skip(1) {if dst!=0 {if !excluded[src] {
        let initial=dst; let mut target=initial; let mut steps=0u32;
        loop {let next=if (target as usize)<direct.len(){direct[target as usize]}else{0}; if next==0 {break;} target=next;steps+=1;if target==initial||steps>100{target=0;break;}}
        if target!=0 {redirect_insert.run(&[src as i64,target as i64],None)?;}
    }}}
    drop(redirect_insert);
    let mut excluded_insert=Insert::new(db,"INSERT OR IGNORE INTO excluded_redirects VALUES (?)")?;
    for (id,yes) in excluded.iter().enumerate().skip(1) {if *yes {excluded_insert.run(&[id as i64],None)?;}}
    drop(excluded_insert);
    let temp_redirects=work.join("redirects.tsv.partial");
    let mut out=File::create(&temp_redirects).map_err(|e|e.to_string())?;
    // Keep output ordered by source without retaining the full mapping.
    for src in 1..direct.len() { let dst=direct[src]; if dst==0||excluded[src]{continue;} let initial=dst;let mut target=initial;let mut steps=0;
        loop {let next=if (target as usize)<direct.len(){direct[target as usize]}else{0};if next==0{break;}target=next;steps+=1;if target==initial||steps>100{target=0;break;}}
        if target!=0 {writeln!(out,"{src}\t{target}").map_err(|e|e.to_string())?;}
    }
    out.flush().map_err(|e|e.to_string())?;

    let mut target_insert=Insert::new(db,"INSERT INTO target VALUES (?, ?)")?;
    table_rows(&dumps.join("linktarget.sql.gz"),"linktarget",&[b"lt_id",b"lt_namespace",b"lt_title"],|r|{
        if r.len()<3 {return Err("linktarget row is missing required fields".into());}
        if !is_main_namespace(&r[1]){return Ok(());}
        let title=r[2].as_ref().ok_or("NULL lt_title")?;let page=titles.get(title);
        if page!=0 {let id=target_number(&r[0])?;target_insert.run(&[id,page as i64],None)?;} Ok(())
    })?;
    drop(target_insert);
    sql_exec(db,"COMMIT;")?;
    let rc=unsafe{sqlite3_close(db)};if rc!=SQLITE_OK{return Err(format!("SQLite close failed ({rc})"));}
    // Publish the database last: consumers must never see a partially prepared stage.
    fs::hard_link(&temp_redirects,work.join("redirects.tsv")).map_err(|e|format!("cannot publish redirects.tsv: {e}"))?;
    fs::remove_file(temp_redirects).map_err(|e|e.to_string())?;
    fs::hard_link(&temp_db,&db_path).map_err(|e|format!("cannot publish stage.sqlite: {e}"))?;
    fs::remove_file(temp_db).map_err(|e|e.to_string())?;
    Ok(())
}
fn main() {
    let args:Vec<_>=env::args_os().collect();
    if args.len()!=3 {eprintln!("usage: dump_prepare DUMP_DIRECTORY WORK_DIRECTORY");std::process::exit(2);}
    if let Err(e)=prepare(Path::new(&args[1]),Path::new(&args[2])) {eprintln!("dump preparation failed: {e}");std::process::exit(1);}
}
