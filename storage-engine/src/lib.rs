//! GhostBackup storage engine: content-defined chunking and zstd compression.
//!
//! The Python backend calls this module through PyO3. Chunking is a streaming
//! FastCDC-style gear hash: boundaries depend on file content, so small edits
//! do not shift every later chunk.

use std::fs::File;
use std::io::Read;
use std::sync::OnceLock;

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use sha2::{Digest, Sha256};

mod cloud;
mod guard;
mod offline;
mod sparse;
use cloud::S3Client;

const GEAR_SEED: u64 = 0x9E37_79B9_7F4A_7C15;
const MIN_AVG_SIZE: usize = 4096;
const MAX_AVG_SIZE: usize = 64 * 1024 * 1024;
const READ_BLOCK: usize = 1024 * 1024;

fn gear_table() -> &'static [u64; 256] {
    static TABLE: OnceLock<[u64; 256]> = OnceLock::new();
    TABLE.get_or_init(|| {
        let mut table = [0u64; 256];
        let mut state = GEAR_SEED;
        for slot in table.iter_mut() {
            state = state.wrapping_add(GEAR_SEED);
            let mut z = state;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            *slot = z ^ (z >> 31);
        }
        table
    })
}

fn sha256_hex(data: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(data);
    let digest = hasher.finalize();
    let mut out = String::with_capacity(digest.len() * 2);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{:02x}", byte);
    }
    out
}

pub struct Chunk {
    pub hash: String,
    pub data: Vec<u8>,
}

struct ChunkParams {
    min_size: usize,
    avg_size: usize,
    max_size: usize,
    mask_small: u64,
    mask_large: u64,
}

impl ChunkParams {
    fn new(avg_size: usize) -> Result<Self, String> {
        if !(MIN_AVG_SIZE..=MAX_AVG_SIZE).contains(&avg_size) {
            return Err(format!(
                "avg_size must be between {} and {} bytes",
                MIN_AVG_SIZE, MAX_AVG_SIZE
            ));
        }
        // Round down to a power of two so the mask matches the target average.
        let bits = (usize::BITS - 1 - avg_size.leading_zeros()) as u32;
        let avg = 1usize << bits;
        let min = avg / 4;
        let max = avg * 4;
        // Normalized FastCDC: stricter mask before the target size, looser after,
        // so the average lands near avg_size instead of drifting larger.
        let mask_small = if bits + 2 < 64 {
            (1u64 << (bits + 2)) - 1
        } else {
            u64::MAX
        };
        let mask_large = if bits >= 2 {
            (1u64 << (bits - 2)) - 1
        } else {
            0
        };
        Ok(Self {
            min_size: min,
            avg_size: avg,
            max_size: max,
            mask_small,
            mask_large,
        })
    }
}

fn find_cut(buffer: &[u8], eof: bool, params: &ChunkParams) -> Option<usize> {
    let limit = buffer.len().min(params.max_size);
    if limit == 0 {
        return None;
    }
    let table = gear_table();
    let mut hash = 0u64;
    for (i, &byte) in buffer[..limit].iter().enumerate() {
        let pos = i + 1;
        hash = (hash << 1).wrapping_add(table[byte as usize]);
        if pos < params.min_size {
            continue;
        }
        let mask = if pos < params.avg_size {
            params.mask_small
        } else {
            params.mask_large
        };
        if hash & mask == 0 {
            return Some(pos);
        }
    }
    if buffer.len() >= params.max_size {
        return Some(params.max_size);
    }
    if eof {
        return Some(buffer.len());
    }
    None
}

/// Streaming content-defined chunk reader. Memory stays bounded by max chunk size.
pub struct ChunkReader<R: Read> {
    reader: R,
    buffer: Vec<u8>,
    eof: bool,
    params: ChunkParams,
}

impl<R: Read> ChunkReader<R> {
    pub fn new(reader: R, avg_size: usize) -> Result<Self, String> {
        let params = ChunkParams::new(avg_size)?;
        let capacity = params.max_size + READ_BLOCK;
        Ok(Self {
            reader,
            buffer: Vec::with_capacity(capacity),
            eof: false,
            params,
        })
    }

    fn fill(&mut self) -> std::io::Result<()> {
        let mut block = [0u8; READ_BLOCK];
        while !self.eof && self.buffer.len() < self.params.max_size {
            let want = READ_BLOCK.min(self.params.max_size - self.buffer.len());
            let n = self.reader.read(&mut block[..want])?;
            if n == 0 {
                self.eof = true;
                break;
            }
            self.buffer.extend_from_slice(&block[..n]);
        }
        Ok(())
    }

    pub fn next_chunk(&mut self) -> std::io::Result<Option<Chunk>> {
        loop {
            self.fill()?;
            if self.buffer.is_empty() {
                return Ok(None);
            }
            if let Some(cut) = find_cut(&self.buffer, self.eof, &self.params) {
                let data: Vec<u8> = self.buffer.drain(..cut).collect();
                let hash = sha256_hex(&data);
                return Ok(Some(Chunk { hash, data }));
            }
        }
    }
}

/// Chunk stream that accepts data in pieces instead of reading a file.
#[pyclass]
struct ChunkStream {
    buffer: Vec<u8>,
    params: ChunkParams,
    finished: bool,
}

impl ChunkStream {
    fn drain_chunks(
        &mut self,
        py: Python<'_>,
        eof: bool,
    ) -> PyResult<Vec<(String, Py<PyBytes>)>> {
        let mut out = Vec::new();
        loop {
            if self.buffer.is_empty() {
                break;
            }
            let cut = match find_cut(&self.buffer, eof, &self.params) {
                Some(cut) => cut,
                None => break,
            };
            let data: Vec<u8> = self.buffer.drain(..cut).collect();
            let hash = sha256_hex(&data);
            out.push((hash, PyBytes::new(py, &data).unbind()));
        }
        Ok(out)
    }
}

#[pymethods]
impl ChunkStream {
    #[new]
    #[pyo3(signature = (avg_size=524288))]
    fn new(avg_size: usize) -> PyResult<Self> {
        let params = ChunkParams::new(avg_size).map_err(PyValueError::new_err)?;
        let capacity = params.max_size;
        Ok(Self {
            buffer: Vec::with_capacity(capacity),
            params,
            finished: false,
        })
    }

    fn feed(&mut self, py: Python<'_>, data: &Bound<'_, PyBytes>) -> PyResult<Vec<(String, Py<PyBytes>)>> {
        if self.finished {
            return Err(PyValueError::new_err("Chunk stream is already finished"));
        }
        self.buffer.extend_from_slice(data.as_bytes());
        self.drain_chunks(py, false)
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<Vec<(String, Py<PyBytes>)>> {
        if self.finished {
            return Ok(Vec::new());
        }
        self.finished = true;
        self.drain_chunks(py, true)
    }
}

#[pyclass]
struct FileChunker {
    inner: ChunkReader<File>,
}

#[pymethods]
impl FileChunker {
    #[new]
    #[pyo3(signature = (path, avg_size=524288))]
    fn new(path: String, avg_size: usize) -> PyResult<Self> {
        let file = File::open(&path)
            .map_err(|e| PyOSError::new_err(format!("Could not open {}: {}", path, e)))?;
        let inner = ChunkReader::new(file, avg_size).map_err(PyValueError::new_err)?;
        Ok(Self { inner })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&mut self, py: Python<'_>) -> PyResult<Option<(String, Py<PyBytes>)>> {
        match self.inner.next_chunk() {
            Ok(Some(chunk)) => Ok(Some((chunk.hash, PyBytes::new(py, &chunk.data).unbind()))),
            Ok(None) => Ok(None),
            Err(e) => Err(PyOSError::new_err(e.to_string())),
        }
    }
}

#[pyfunction]
#[pyo3(signature = (data, level=3))]
fn compress_zstd(py: Python<'_>, data: &Bound<'_, PyBytes>, level: i32) -> PyResult<Py<PyBytes>> {
    if !(1..=22).contains(&level) {
        return Err(PyValueError::new_err("zstd level must be between 1 and 22"));
    }
    let compressed = zstd::bulk::compress(data.as_bytes(), level)
        .map_err(|e| PyOSError::new_err(format!("zstd compression failed: {e}")))?;
    Ok(PyBytes::new(py, &compressed).unbind())
}

#[pyfunction]
#[pyo3(signature = (data, expected_size))]
fn decompress_zstd(
    py: Python<'_>,
    data: &Bound<'_, PyBytes>,
    expected_size: usize,
) -> PyResult<Py<PyBytes>> {
    if expected_size > MAX_AVG_SIZE * 4 {
        return Err(PyValueError::new_err("expected chunk size is too large"));
    }
    let capacity = expected_size.max(1);
    let decompressed = zstd::bulk::decompress(data.as_bytes(), capacity)
        .map_err(|e| PyValueError::new_err(format!("zstd decompression failed: {e}")))?;
    if decompressed.len() != expected_size {
        return Err(PyValueError::new_err(format!(
            "chunk size mismatch after decompression: expected {}, got {}",
            expected_size,
            decompressed.len()
        )));
    }
    Ok(PyBytes::new(py, &decompressed).unbind())
}

#[pymodule]
fn ghostbackup_storage(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<FileChunker>()?;
    m.add_class::<ChunkStream>()?;
    m.add_class::<S3Client>()?;
    m.add_class::<sparse::SparseHasher>()?;
    m.add_class::<sparse::SparseFileChunker>()?;
    m.add_class::<sparse::SparseWriter>()?;
    m.add_function(wrap_pyfunction!(compress_zstd, m)?)?;
    m.add_function(wrap_pyfunction!(decompress_zstd, m)?)?;
    m.add_function(wrap_pyfunction!(guard::evaluate_guard, m)?)?;
    m.add_function(wrap_pyfunction!(guard::canary_create, m)?)?;
    m.add_function(wrap_pyfunction!(guard::canary_check, m)?)?;
    m.add_function(wrap_pyfunction!(offline::sync_tree, m)?)?;
    m.add_function(wrap_pyfunction!(offline::eject_drive, m)?)?;
    m.add_function(wrap_pyfunction!(sparse::sparse_ranges, m)?)?;
    m.add_function(wrap_pyfunction!(sparse::sparse_hash_layout, m)?)?;
    m.add("__version__", "1")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn sample_data(len: usize) -> Vec<u8> {
        let mut out = vec![0u8; len];
        let mut state = 0x1234_5678_9ABC_DEF0u64;
        for byte in out.iter_mut() {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            *byte = (state >> 24) as u8;
        }
        out
    }

    #[test]
    fn chunks_cover_file_and_hash_matches() {
        let data = sample_data(300_000);
        let mut reader = ChunkReader::new(Cursor::new(data.clone()), 8192).unwrap();
        let mut rebuilt = Vec::new();
        let mut hashes = Vec::new();
        let mut count = 0;
        while let Some(chunk) = reader.next_chunk().unwrap() {
            assert!(chunk.data.len() <= 8192 * 4);
            assert_eq!(chunk.hash, sha256_hex(&chunk.data));
            rebuilt.extend_from_slice(&chunk.data);
            hashes.push(chunk.hash);
            count += 1;
        }
        assert_eq!(rebuilt, data);
        assert!(count > 1, "expected several chunks, got {count}");

        let mut again = ChunkReader::new(Cursor::new(data), 8192).unwrap();
        let mut again_hashes = Vec::new();
        while let Some(chunk) = again.next_chunk().unwrap() {
            again_hashes.push(chunk.hash);
        }
        assert_eq!(hashes, again_hashes);
    }

    #[test]
    fn small_and_empty_files() {
        let mut empty = ChunkReader::new(Cursor::new(Vec::new()), 4096).unwrap();
        assert!(empty.next_chunk().unwrap().is_none());

        let data = b"hello accounting".to_vec();
        let mut small = ChunkReader::new(Cursor::new(data.clone()), 4096).unwrap();
        let chunk = small.next_chunk().unwrap().unwrap();
        assert_eq!(chunk.data, data);
        assert!(small.next_chunk().unwrap().is_none());
    }

    #[test]
    fn rejects_bad_average_size() {
        assert!(ChunkReader::new(Cursor::new(Vec::<u8>::new()), 100).is_err());
        assert!(ChunkReader::new(Cursor::new(Vec::<u8>::new()), MAX_AVG_SIZE * 2).is_err());
    }

    #[test]
    fn chunk_stream_matches_reader_across_uneven_feeds() {
        let data = sample_data(300_000);
        let mut reader = ChunkReader::new(Cursor::new(data.clone()), 8192).unwrap();
        let mut expected = Vec::new();
        while let Some(chunk) = reader.next_chunk().unwrap() {
            expected.push((chunk.hash, chunk.data));
        }

        let params = ChunkParams::new(8192).unwrap();
        let mut stream = ChunkStream {
            buffer: Vec::new(),
            params,
            finished: false,
        };
        let mut actual: Vec<(String, Vec<u8>)> = Vec::new();
        for piece in data.chunks(7777) {
            let mut buffer = vec![0u8; piece.len()];
            buffer.copy_from_slice(piece);
            while let Some(cut) = find_cut(&stream.buffer, false, &stream.params) {
                // Simulate feed without Python: pull complete chunks out.
                let bytes: Vec<u8> = stream.buffer.drain(..cut).collect();
                actual.push((sha256_hex(&bytes), bytes));
            }
            stream.buffer.extend_from_slice(&buffer);
            while let Some(cut) = find_cut(&stream.buffer, false, &stream.params) {
                let bytes: Vec<u8> = stream.buffer.drain(..cut).collect();
                actual.push((sha256_hex(&bytes), bytes));
            }
        }
        while !stream.buffer.is_empty() {
            let cut = find_cut(&stream.buffer, true, &stream.params).unwrap();
            let bytes: Vec<u8> = stream.buffer.drain(..cut).collect();
            actual.push((sha256_hex(&bytes), bytes));
        }
        assert_eq!(actual, expected);
    }

    #[test]
    fn zstd_round_trip() {
        let data = sample_data(10_000);
        let compressed = zstd::bulk::compress(&data, 3).unwrap();
        let out = zstd::bulk::decompress(&compressed, data.len().max(1)).unwrap();
        assert_eq!(out, data);
    }
}
