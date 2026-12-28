//! Sparse-file support: extent detection, range chunking, sparse hashing and sparse restore.

use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use sha2::{Digest, Sha256};

use crate::{ChunkParams, ChunkReader};

pub const MIN_HOLE_BYTES: u64 = 64 * 1024;
const READ_BLOCK: usize = 1024 * 1024;
const HASH_PREFIX: &str = "sparse1:";

fn os_error(err: io::Error) -> PyErr {
    PyOSError::new_err(err.to_string())
}

fn validate_ranges(ranges: &[(u64, u64)], size: u64) -> Result<(), String> {
    let mut previous_end = 0u64;
    for &(offset, length) in ranges {
        if length == 0 {
            return Err("Sparse range has zero length".into());
        }
        if offset < previous_end {
            return Err("Sparse ranges overlap or are not sorted".into());
        }
        let end = offset
            .checked_add(length)
            .ok_or_else(|| "Sparse range offset overflow".to_string())?;
        if end > size {
            return Err("Sparse range is outside the file size".into());
        }
        previous_end = end;
    }
    Ok(())
}

/// Keep only data ranges that must be read. Gaps of at least `min_hole` are holes.
pub fn data_ranges_from_allocated(
    allocated: &[(u64, u64)],
    file_size: u64,
    min_hole: u64,
) -> Vec<(u64, u64)> {
    if file_size == 0 {
        return Vec::new();
    }
    let mut raw: Vec<(u64, u64)> = Vec::new();
    for &(offset, length) in allocated {
        if offset >= file_size || length == 0 {
            continue;
        }
        let end = offset.saturating_add(length).min(file_size);
        if end > offset {
            raw.push((offset, end - offset));
        }
    }
    raw.sort_by_key(|item| item.0);
    let mut clean: Vec<(u64, u64)> = Vec::new();
    for (offset, length) in raw {
        let end = offset + length;
        if let Some(last) = clean.last_mut() {
            let last_end = last.0 + last.1;
            if offset <= last_end {
                if end > last_end {
                    last.1 = end - last.0;
                }
                continue;
            }
        }
        clean.push((offset, length));
    }

    let mut ranges: Vec<(u64, u64)> = Vec::new();
    let mut cursor = 0u64;
    let mut data_start: Option<u64> = None;

    for (start, length) in clean {
        let end = start + length;
        if start > cursor {
            let gap = start - cursor;
            if gap > 0 && gap >= min_hole {
                if let Some(begin) = data_start.take() {
                    ranges.push((begin, cursor - begin));
                }
            } else if data_start.is_none() {
                data_start = Some(cursor);
            }
        }
        if data_start.is_none() {
            data_start = Some(start);
        }
        cursor = end;
    }
    if cursor < file_size {
        let gap = file_size - cursor;
        if gap > 0 && gap >= min_hole {
            if let Some(begin) = data_start.take() {
                ranges.push((begin, cursor - begin));
            }
        } else {
            if data_start.is_none() {
                data_start = Some(cursor);
            }
            cursor = file_size;
        }
    }
    if let Some(begin) = data_start.take() {
        if cursor > begin {
            ranges.push((begin, cursor - begin));
        }
    }
    ranges
}

#[cfg(windows)]
mod win {
    use super::*;
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct FileAllocatedRangeBuffer {
        file_offset: i64,
        length: i64,
    }

    const FSCTL_QUERY_ALLOCATED_RANGES: u32 = 0x0009_40CF;
    const FSCTL_SET_SPARSE: u32 = 0x0009_00C4;
    const ERROR_MORE_DATA: i32 = 234;

    extern "system" {
        fn DeviceIoControl(
            handle: *mut c_void,
            code: u32,
            in_buffer: *mut c_void,
            in_size: u32,
            out_buffer: *mut c_void,
            out_size: u32,
            bytes_returned: *mut u32,
            overlapped: *mut c_void,
        ) -> i32;
    }

    pub fn query_allocated(file: &File, size: u64) -> io::Result<Vec<(u64, u64)>> {
        if size == 0 {
            return Ok(Vec::new());
        }
        let mut offset = 0u64;
        let mut result = Vec::new();
        let mut buffer = vec![
            FileAllocatedRangeBuffer {
                file_offset: 0,
                length: 0
            };
            1024
        ];
        while offset < size {
            let remaining = size - offset;
            let query = FileAllocatedRangeBuffer {
                file_offset: offset as i64,
                length: remaining as i64,
            };
            let mut returned = 0u32;
            let ok = unsafe {
                DeviceIoControl(
                    file.as_raw_handle() as *mut c_void,
                    FSCTL_QUERY_ALLOCATED_RANGES,
                    &query as *const FileAllocatedRangeBuffer as *mut c_void,
                    std::mem::size_of::<FileAllocatedRangeBuffer>() as u32,
                    buffer.as_mut_ptr() as *mut c_void,
                    (buffer.len() * std::mem::size_of::<FileAllocatedRangeBuffer>()) as u32,
                    &mut returned,
                    std::ptr::null_mut(),
                )
            };
            let count = (returned as usize) / std::mem::size_of::<FileAllocatedRangeBuffer>();
            let mut last_end = offset;
            for item in &buffer[..count.min(buffer.len())] {
                if item.file_offset < 0 || item.length <= 0 {
                    continue;
                }
                let start = item.file_offset as u64;
                let end = start.saturating_add(item.length as u64).min(size);
                if end > start {
                    result.push((start, end - start));
                    last_end = last_end.max(end);
                }
            }
            if ok != 0 {
                break;
            }
            let error = io::Error::last_os_error();
            if error.raw_os_error() != Some(ERROR_MORE_DATA) {
                return Err(error);
            }
            if last_end <= offset {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Allocated range query made no progress",
                ));
            }
            offset = last_end;
        }
        Ok(result)
    }

    pub fn set_sparse(file: &File) -> io::Result<()> {
        let mut returned = 0u32;
        let ok = unsafe {
            DeviceIoControl(
                file.as_raw_handle() as *mut c_void,
                FSCTL_SET_SPARSE,
                std::ptr::null_mut(),
                0,
                std::ptr::null_mut(),
                0,
                &mut returned,
                std::ptr::null_mut(),
            )
        };
        if ok == 0 {
            Err(io::Error::last_os_error())
        } else {
            Ok(())
        }
    }
}

fn whole_file_range(size: u64) -> Vec<(u64, u64)> {
    if size > 0 {
        vec![(0, size)]
    } else {
        Vec::new()
    }
}

#[cfg(all(unix, any(target_os = "linux", target_os = "macos")))]
mod unix {
    use super::*;
    use std::os::unix::io::AsRawFd;

    #[cfg(target_os = "linux")]
    const SEEK_DATA: i32 = 3;
    #[cfg(target_os = "linux")]
    const SEEK_HOLE: i32 = 4;
    #[cfg(target_os = "macos")]
    const SEEK_DATA: i32 = 4;
    #[cfg(target_os = "macos")]
    const SEEK_HOLE: i32 = 3;
    const ENXIO: i32 = 6;

    extern "C" {
        fn lseek(fd: i32, offset: i64, whence: i32) -> i64;
    }

    pub fn query_allocated(file: &File, size: u64) -> io::Result<Vec<(u64, u64)>> {
        if size == 0 {
            return Ok(Vec::new());
        }
        let fd = file.as_raw_fd();
        let mut offset = 0u64;
        let mut result = Vec::new();
        while offset < size {
            let data = unsafe { lseek(fd, offset as i64, SEEK_DATA) };
            if data < 0 {
                let err = io::Error::last_os_error();
                if err.raw_os_error() == Some(ENXIO) {
                    break;
                }
                return Err(err);
            }
            let data = data as u64;
            if data >= size {
                break;
            }
            let hole = unsafe { lseek(fd, data as i64, SEEK_HOLE) };
            if hole < 0 {
                return Err(io::Error::last_os_error());
            }
            let hole = (hole as u64).min(size);
            if hole <= data {
                break;
            }
            result.push((data, hole - data));
            offset = hole;
        }
        Ok(result)
    }
}

fn sparse_data_ranges(path: &str, min_hole: u64) -> io::Result<(u64, Vec<(u64, u64)>)> {
    let file = File::open(path)?;
    let size = file.metadata()?.len();
    #[cfg(windows)]
    let allocated = win::query_allocated(&file, size).unwrap_or_else(|_| whole_file_range(size));
    #[cfg(all(unix, any(target_os = "linux", target_os = "macos")))]
    let allocated = unix::query_allocated(&file, size).unwrap_or_else(|_| whole_file_range(size));
    #[cfg(not(any(windows, all(unix, any(target_os = "linux", target_os = "macos")))))]
    let allocated = whole_file_range(size);
    Ok((size, data_ranges_from_allocated(&allocated, size, min_hole)))
}

struct SparseHasherState {
    hasher: Sha256,
    ranges: Vec<(u64, u64)>,
    range_index: usize,
    offset_in_range: u64,
    range_header_written: bool,
    finished: bool,
}

impl SparseHasherState {
    fn new(ranges: &[(u64, u64)], size: u64) -> Result<Self, String> {
        validate_ranges(ranges, size)?;
        let mut hasher = Sha256::new();
        hasher.update(b"GBSPARSE1");
        hasher.update(size.to_be_bytes());
        hasher.update((ranges.len() as u64).to_be_bytes());
        Ok(Self {
            hasher,
            ranges: ranges.to_vec(),
            range_index: 0,
            offset_in_range: 0,
            range_header_written: false,
            finished: false,
        })
    }

    fn write_range_header(&mut self) {
        if self.range_header_written || self.range_index >= self.ranges.len() {
            return;
        }
        let (offset, length) = self.ranges[self.range_index];
        self.hasher.update(offset.to_be_bytes());
        self.hasher.update(length.to_be_bytes());
        self.range_header_written = true;
    }

    fn update(&mut self, mut data: &[u8]) -> Result<(), String> {
        if self.finished {
            return Err("Sparse hasher is already finished".into());
        }
        while !data.is_empty() {
            if self.range_index >= self.ranges.len() {
                return Err("Sparse hash received more data than the ranges hold".into());
            }
            self.write_range_header();
            let length = self.ranges[self.range_index].1;
            let remaining = length - self.offset_in_range;
            let take = remaining.min(data.len() as u64) as usize;
            self.hasher.update(&data[..take]);
            self.offset_in_range += take as u64;
            data = &data[take..];
            if self.offset_in_range == length {
                self.range_index += 1;
                self.offset_in_range = 0;
                self.range_header_written = false;
            }
        }
        Ok(())
    }

    fn finish(&mut self) -> Result<String, String> {
        if self.finished {
            return Err("Sparse hasher is already finished".into());
        }
        if self.range_index != self.ranges.len() || self.offset_in_range != 0 {
            return Err("Sparse hash received less data than the ranges hold".into());
        }
        self.finished = true;
        Ok(format!("{}{}", HASH_PREFIX, hex_digest(self.hasher.clone().finalize())))
    }
}

fn hex_digest(digest: impl AsRef<[u8]>) -> String {
    let mut out = String::with_capacity(digest.as_ref().len() * 2);
    for byte in digest.as_ref() {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{:02x}", byte);
    }
    out
}

fn hash_layout(path: &str, ranges: &[(u64, u64)], size: u64) -> Result<String, String> {
    let mut file = File::open(path).map_err(|e| e.to_string())?;
    let actual_size = file.metadata().map_err(|e| e.to_string())?.len();
    if actual_size != size {
        return Err(format!(
            "File size does not match sparse recipe (expected {}, got {})",
            size, actual_size
        ));
    }
    let mut hasher = SparseHasherState::new(ranges, size)?;
    let mut buffer = vec![0u8; READ_BLOCK];
    for &(offset, length) in ranges {
        file.seek(SeekFrom::Start(offset))
            .map_err(|e| e.to_string())?;
        let mut remaining = length;
        while remaining > 0 {
            let take = remaining.min(READ_BLOCK as u64) as usize;
            file.read_exact(&mut buffer[..take])
                .map_err(|e| e.to_string())?;
            hasher.update(&buffer[..take])?;
            remaining -= take as u64;
        }
    }
    hasher.finish()
}

#[pyfunction]
#[pyo3(signature = (path, min_hole=MIN_HOLE_BYTES))]
pub fn sparse_ranges(path: String, min_hole: u64) -> PyResult<Vec<(u64, u64)>> {
    if min_hole == 0 {
        return Err(PyValueError::new_err("min_hole must be at least 1 byte"));
    }
    let (_size, ranges) = sparse_data_ranges(&path, min_hole).map_err(os_error)?;
    Ok(ranges)
}

#[pyfunction]
pub fn sparse_hash_layout(path: String, ranges: Vec<(u64, u64)>, size: u64) -> PyResult<String> {
    hash_layout(&path, &ranges, size).map_err(PyOSError::new_err)
}

#[pyclass]
pub struct SparseHasher {
    state: Option<SparseHasherState>,
}

#[pymethods]
impl SparseHasher {
    #[new]
    fn new(ranges: Vec<(u64, u64)>, size: u64) -> PyResult<Self> {
        let state = SparseHasherState::new(&ranges, size).map_err(PyValueError::new_err)?;
        Ok(Self { state: Some(state) })
    }

    fn update(&mut self, data: &[u8]) -> PyResult<()> {
        let state = self
            .state
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("Sparse hasher is already finished"))?;
        state.update(data).map_err(PyValueError::new_err)
    }

    fn finish(&mut self) -> PyResult<String> {
        let mut state = self
            .state
            .take()
            .ok_or_else(|| PyValueError::new_err("Sparse hasher is already finished"))?;
        state.finish().map_err(PyValueError::new_err)
    }
}

#[pyclass]
pub struct SparseFileChunker {
    path: String,
    ranges: Vec<(u64, u64)>,
    index: usize,
    avg_size: usize,
    current: Option<(ChunkReader<std::io::Take<File>>, u64)>,
}

#[pymethods]
impl SparseFileChunker {
    #[new]
    #[pyo3(signature = (path, avg_size=524288, min_hole=MIN_HOLE_BYTES))]
    fn new(path: String, avg_size: usize, min_hole: u64) -> PyResult<Self> {
        ChunkParams::new(avg_size).map_err(PyValueError::new_err)?;
        if min_hole == 0 {
            return Err(PyValueError::new_err("min_hole must be at least 1 byte"));
        }
        let (_size, ranges) = sparse_data_ranges(&path, min_hole).map_err(os_error)?;
        Ok(Self {
            path,
            ranges,
            index: 0,
            avg_size,
            current: None,
        })
    }

    #[getter]
    fn ranges(&self) -> Vec<(u64, u64)> {
        self.ranges.clone()
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&mut self, py: Python<'_>) -> PyResult<Option<(u64, String, Py<PyBytes>)>> {
        loop {
            if self.current.is_none() {
                if self.index >= self.ranges.len() {
                    return Ok(None);
                }
                let (offset, length) = self.ranges[self.index];
                let mut file = File::open(&self.path).map_err(os_error)?;
                file.seek(SeekFrom::Start(offset)).map_err(os_error)?;
                let reader = ChunkReader::new(file.take(length), self.avg_size)
                    .map_err(PyValueError::new_err)?;
                self.current = Some((reader, offset));
                self.index += 1;
            }
            let outcome = {
                let (reader, _) = self.current.as_mut().unwrap();
                reader.next_chunk()
            };
            match outcome {
                Ok(Some(chunk)) => {
                    let (_, offset) = self.current.as_mut().unwrap();
                    let chunk_offset = *offset;
                    *offset += chunk.data.len() as u64;
                    return Ok(Some((
                        chunk_offset,
                        chunk.hash,
                        PyBytes::new(py, &chunk.data).unbind(),
                    )));
                }
                Ok(None) => {
                    self.current = None;
                }
                Err(error) => return Err(os_error(error)),
            }
        }
    }
}

fn mark_sparse(file: &File) -> bool {
    #[cfg(windows)]
    {
        win::set_sparse(file).is_ok()
    }
    #[cfg(not(windows))]
    {
        let _ = file;
        true
    }
}

#[pyclass]
pub struct SparseWriter {
    file: File,
    size: u64,
    sparse: bool,
    finished: bool,
}

impl SparseWriter {
    fn ensure_open(&self) -> PyResult<()> {
        if self.finished {
            Err(PyValueError::new_err("Sparse writer is already finished"))
        } else {
            Ok(())
        }
    }
}

#[pymethods]
impl SparseWriter {
    #[new]
    fn new(path: String, size: u64) -> PyResult<Self> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(true)
            .open(&path)
            .map_err(os_error)?;
        let sparse = mark_sparse(&file);
        Ok(Self {
            file,
            size,
            sparse,
            finished: false,
        })
    }

    #[getter]
    fn sparse(&self) -> bool {
        self.sparse
    }

    fn write(&mut self, offset: u64, data: &[u8]) -> PyResult<()> {
        self.ensure_open()?;
        let end = offset
            .checked_add(data.len() as u64)
            .ok_or_else(|| PyValueError::new_err("Sparse write offset overflow"))?;
        if end > self.size {
            return Err(PyValueError::new_err("Sparse write is outside the file size"));
        }
        self.file
            .seek(SeekFrom::Start(offset))
            .map_err(os_error)?;
        self.file.write_all(data).map_err(os_error)?;
        Ok(())
    }

    fn hole(&mut self, offset: u64, length: u64) -> PyResult<()> {
        self.ensure_open()?;
        let end = offset
            .checked_add(length)
            .ok_or_else(|| PyValueError::new_err("Sparse hole offset overflow"))?;
        if end > self.size {
            return Err(PyValueError::new_err("Sparse hole is outside the file size"));
        }
        if length == 0 || self.sparse {
            return Ok(());
        }
        self.file
            .seek(SeekFrom::Start(offset))
            .map_err(os_error)?;
        let zeros = vec![0u8; READ_BLOCK];
        let mut remaining = length;
        while remaining > 0 {
            let take = remaining.min(zeros.len() as u64) as usize;
            self.file.write_all(&zeros[..take]).map_err(os_error)?;
            remaining -= take as u64;
        }
        Ok(())
    }

    fn finish(&mut self) -> PyResult<()> {
        if self.finished {
            return Ok(());
        }
        self.file.set_len(self.size).map_err(os_error)?;
        self.file.flush().map_err(os_error)?;
        self.finished = true;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_hash(ranges: &[(u64, u64)], size: u64, chunks: &[&[u8]]) -> String {
        let mut state = SparseHasherState::new(ranges, size).unwrap();
        for chunk in chunks {
            state.update(chunk).unwrap();
        }
        state.finish().unwrap()
    }

    #[test]
    fn data_ranges_skip_large_holes_and_merge_small_gaps() {
        assert_eq!(
            data_ranges_from_allocated(&[(0, 1024)], 1024, MIN_HOLE_BYTES),
            vec![(0, 1024)]
        );
        let mib = 1024 * 1024u64;
        let ranges = data_ranges_from_allocated(
            &[(0, 4096), (mib, 4096)],
            16 * mib,
            MIN_HOLE_BYTES,
        );
        assert_eq!(ranges, vec![(0, 4096), (mib, 4096)]);

        // Gap smaller than 64 KB is kept as data; trailing large hole is skipped.
        let ranges = data_ranges_from_allocated(&[(0, 4096), (8192, 4096)], mib, MIN_HOLE_BYTES);
        assert_eq!(ranges, vec![(0, 12288)]);

        // Leading and trailing large holes, no allocated data at all.
        assert!(data_ranges_from_allocated(&[], mib, MIN_HOLE_BYTES).is_empty());
        assert_eq!(
            data_ranges_from_allocated(&[], 4096, MIN_HOLE_BYTES),
            vec![(0, 4096)]
        );
    }

    #[test]
    fn data_ranges_handle_overlap_and_clamp() {
        let ranges = data_ranges_from_allocated(
            &[(500, 1000), (0, 600), (2000, 5000)],
            4096,
            MIN_HOLE_BYTES,
        );
        assert!(ranges.iter().all(|&(offset, len)| offset + len <= 4096));
        assert_eq!(ranges.first().unwrap().0, 0);
    }

    #[test]
    fn sparse_hash_depends_on_layout_and_data_and_streams() {
        let mib = 1024 * 1024u64;
        let a = sample_hash(&[(0, 4), (mib, 4)], 4 * mib, &[b"abcd", b"efgh"]);
        let b = sample_hash(&[(0, 4), (mib, 4)], 4 * mib, &[b"ab", b"cd", b"ef", b"gh"]);
        assert_eq!(a, b);
        assert!(a.starts_with(HASH_PREFIX));
        assert_ne!(a, sample_hash(&[(0, 4), (mib, 4)], 4 * mib, &[b"abcd", b"efgx"]));
        assert_ne!(a, sample_hash(&[(0, 4), (mib + 1, 3)], 4 * mib, &[b"abcd", b"efg"]));
        assert_ne!(a, sample_hash(&[(0, 4), (mib, 4)], 4 * mib + 1, &[b"abcd", b"efgh"]));
    }

    #[test]
    fn sparse_hash_rejects_bad_layout_or_data() {
        assert!(SparseHasherState::new(&[(0, 4)], 3).is_err());
        assert!(SparseHasherState::new(&[(5, 4), (0, 4)], 100).is_err());
        let mut state = SparseHasherState::new(&[(0, 4)], 8).unwrap();
        assert!(state.update(b"too long").is_err());
        let mut state = SparseHasherState::new(&[(0, 4)], 8).unwrap();
        state.update(b"ab").unwrap();
        assert!(state.finish().is_err());
        assert!(state.update(b"cd").is_err());
    }

    #[test]
    fn writer_round_trips_a_sparse_layout() {
        let unique = format!(
            "ghostbackup-sparse-test-{}-{}.bin",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let path = std::env::temp_dir().join(unique);
        let path_string = path.to_string_lossy().to_string();
        let size = 1024 * 1024u64;
        let ranges = vec![(0, 4), (512 * 1024, 4)];
        {
            let mut writer = SparseWriter::new(path_string.clone(), size).unwrap();
            writer.write(0, b"abcd").unwrap();
            writer.hole(4, 512 * 1024 - 4).unwrap();
            writer.write(512 * 1024, b"efgh").unwrap();
            writer.hole(512 * 1024 + 4, size - 512 * 1024 - 4).unwrap();
            writer.finish().unwrap();
        }
        assert_eq!(std::fs::metadata(&path).unwrap().len(), size);
        let expected = sample_hash(&ranges, size, &[b"abcd", b"efgh"]);
        assert_eq!(hash_layout(&path_string, &ranges, size).unwrap(), expected);
        let mut data = Vec::new();
        let mut file = File::open(&path).unwrap();
        file.seek(SeekFrom::Start(512 * 1024)).unwrap();
        let mut four = [0u8; 4];
        file.read_exact(&mut four).unwrap();
        data.extend_from_slice(&four);
        assert_eq!(data, b"efgh");
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn writer_writes_zeros_for_holes_when_sparse_is_unavailable() {
        let unique = format!(
            "ghostbackup-sparse-fallback-{}-{}.bin",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let path = std::env::temp_dir().join(unique);
        let size = 128 * 1024u64;
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(true)
            .open(&path)
            .unwrap();
        let mut writer = SparseWriter {
            file,
            size,
            sparse: false,
            finished: false,
        };
        writer.write(0, b"X").unwrap();
        writer.hole(1, size - 1).unwrap();
        writer.finish().unwrap();
        let bytes = std::fs::read(&path).unwrap();
        assert_eq!(bytes.len() as u64, size);
        assert_eq!(bytes[0], b'X');
        assert!(bytes[1..].iter().all(|&byte| byte == 0));
        let _ = std::fs::remove_file(&path);
    }
}
