//! S3-compatible cloud object storage, exposed to Python through PyO3.
//!
//! The Rust side owns all network calls so the Python backend stays simple and
//! uploads/downloads run without holding the GIL.

use std::sync::Arc;
use std::time::Duration;

use futures::StreamExt;
use object_store::aws::AmazonS3Builder;
use object_store::buffered::BufWriter;
use object_store::client::ClientOptions;
use object_store::path::Path as StorePath;
use object_store::{ObjectStore, ObjectStoreExt};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use tokio::io::AsyncWriteExt;
use tokio::runtime::Runtime;

/// Files up to this size use a single PUT. Larger files switch to multipart
/// through `BufWriter`, so uploads never hold a whole file in memory.
const STREAM_UPLOAD_CAPACITY: usize = 8 * 1024 * 1024;

fn validate_key(key: &str) -> Result<StorePath, String> {
    if key.is_empty() {
        return Err("Cloud object key must not be empty".to_string());
    }
    if key.starts_with('/') || key.contains('\\') || key.contains('\0') {
        return Err("Invalid cloud object key".to_string());
    }
    if key.len() > 1024 {
        return Err("Cloud object key is too long".to_string());
    }
    if key
        .split('/')
        .any(|part| part.is_empty() || part == "." || part == "..")
    {
        return Err("Invalid cloud object key".to_string());
    }
    Ok(StorePath::from(key))
}

fn validate_prefix(prefix: &str) -> Result<Option<StorePath>, String> {
    if prefix.is_empty() {
        return Ok(None);
    }
    if prefix.starts_with('/') || prefix.contains('\\') || prefix.contains('\0') {
        return Err("Invalid cloud object prefix".to_string());
    }
    let trimmed = prefix.trim_end_matches('/');
    if trimmed.is_empty() {
        return Ok(None);
    }
    if trimmed
        .split('/')
        .any(|part| part.is_empty() || part == "." || part == "..")
    {
        return Err("Invalid cloud object prefix".to_string());
    }
    Ok(Some(StorePath::from(trimmed)))
}

fn map_store_error(error: object_store::Error) -> PyErr {
    match error {
        object_store::Error::NotFound { .. } => {
            PyFileNotFoundError::new_err("Cloud object not found")
        }
        other => PyOSError::new_err(format!("Cloud storage error: {other}")),
    }
}

#[pyclass]
pub struct S3Client {
    store: Arc<dyn ObjectStore>,
    runtime: Arc<Runtime>,
}

#[pymethods]
impl S3Client {
    #[new]
    #[pyo3(signature = (endpoint, region, bucket, access_key_id, secret_access_key, allow_http=false, path_style=true))]
    fn new(
        endpoint: String,
        region: String,
        bucket: String,
        access_key_id: String,
        secret_access_key: String,
        allow_http: bool,
        path_style: bool,
    ) -> PyResult<Self> {
        if bucket.trim().is_empty() {
            return Err(PyValueError::new_err("Cloud bucket name is required"));
        }
        if access_key_id.is_empty() || secret_access_key.is_empty() {
            return Err(PyValueError::new_err("Cloud access key and secret key are required"));
        }
        let endpoint = endpoint.trim().to_string();
        if !endpoint.is_empty() {
            let lower = endpoint.to_lowercase();
            if !(lower.starts_with("https://") || lower.starts_with("http://")) {
                return Err(PyValueError::new_err(
                    "Cloud endpoint must start with https:// or http://",
                ));
            }
            if lower.starts_with("http://") && !allow_http {
                return Err(PyValueError::new_err(
                    "Plain HTTP cloud endpoint is blocked; enable allow_http only for local tests",
                ));
            }
        }
        let region = if region.trim().is_empty() {
            "us-east-1".to_string()
        } else {
            region
        };
        let mut builder = AmazonS3Builder::new()
            .with_bucket_name(bucket)
            .with_region(region)
            .with_access_key_id(access_key_id)
            .with_secret_access_key(secret_access_key)
            .with_allow_http(allow_http)
            .with_virtual_hosted_style_request(!path_style)
            .with_client_options(
                ClientOptions::new()
                    .with_allow_http(allow_http)
                    .with_connect_timeout(Duration::from_secs(15))
                    .with_timeout(Duration::from_secs(300)),
            );
        if !endpoint.is_empty() {
            builder = builder.with_endpoint(endpoint);
        }
        let store = builder.build().map_err(|e| {
            PyValueError::new_err(format!("Could not create cloud client: {e}"))
        })?;
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_all()
            .build()
            .map_err(|e| PyOSError::new_err(format!("Could not start cloud runtime: {e}")))?;
        Ok(Self {
            store: Arc::new(store),
            runtime: Arc::new(runtime),
        })
    }

    fn put(&self, py: Python<'_>, key: String, data: &Bound<'_, PyBytes>) -> PyResult<()> {
        let path = validate_key(&key).map_err(PyValueError::new_err)?;
        let payload = object_store::PutPayload::from(data.as_bytes().to_vec());
        py.allow_threads(|| {
            self.runtime
                .block_on(async { self.store.put(&path, payload).await })
                .map_err(map_store_error)
        })?;
        Ok(())
    }

    fn put_file(&self, py: Python<'_>, key: String, path: String) -> PyResult<()> {
        let object_path = validate_key(&key).map_err(PyValueError::new_err)?;
        py.allow_threads(|| {
            self.runtime.block_on(async {
                let mut reader = tokio::fs::File::open(&path).await.map_err(|e| {
                    PyOSError::new_err(format!("Could not read {path}: {e}"))
                })?;
                let mut writer = BufWriter::with_capacity(
                    self.store.clone(),
                    object_path,
                    STREAM_UPLOAD_CAPACITY,
                );
                tokio::io::copy(&mut reader, &mut writer).await.map_err(|e| {
                    PyOSError::new_err(format!("Cloud upload failed for {path}: {e}"))
                })?;
                writer.shutdown().await.map_err(|e| {
                    PyOSError::new_err(format!("Cloud upload failed for {path}: {e}"))
                })?;
                Ok::<(), PyErr>(())
            })
        })?;
        Ok(())
    }

    fn get(&self, py: Python<'_>, key: String) -> PyResult<Py<PyBytes>> {
        let path = validate_key(&key).map_err(PyValueError::new_err)?;
        let bytes = py.allow_threads(|| {
            self.runtime.block_on(async {
                let result = self.store.get(&path).await.map_err(map_store_error)?;
                result.bytes().await.map_err(map_store_error)
            })
        })?;
        Ok(PyBytes::new(py, &bytes).unbind())
    }

    fn get_to_file(&self, py: Python<'_>, key: String, file_path: String) -> PyResult<()> {
        let path = validate_key(&key).map_err(PyValueError::new_err)?;
        py.allow_threads(|| {
            self.runtime.block_on(async {
                let result = self.store.get(&path).await.map_err(map_store_error)?;
                if let Some(parent) = std::path::Path::new(&file_path).parent() {
                    tokio::fs::create_dir_all(parent).await.map_err(|e| {
                        PyOSError::new_err(format!("Could not create folder for {file_path}: {e}"))
                    })?;
                }
                let tmp_path = format!("{file_path}.part");
                let mut file = tokio::fs::File::create(&tmp_path).await.map_err(|e| {
                    PyOSError::new_err(format!("Could not write {tmp_path}: {e}"))
                })?;
                let mut stream = result.into_stream();
                while let Some(chunk) = stream.next().await {
                    let chunk = chunk.map_err(map_store_error)?;
                    file.write_all(&chunk).await.map_err(|e| {
                        PyOSError::new_err(format!("Could not write {tmp_path}: {e}"))
                    })?;
                }
                file.flush().await.map_err(|e| {
                    PyOSError::new_err(format!("Could not flush {tmp_path}: {e}"))
                })?;
                file.sync_all().await.map_err(|e| {
                    PyOSError::new_err(format!("Could not sync {tmp_path}: {e}"))
                })?;
                drop(file);
                tokio::fs::rename(&tmp_path, &file_path).await.map_err(|e| {
                    PyOSError::new_err(format!("Could not move {tmp_path}: {e}"))
                })?;
                Ok::<(), PyErr>(())
            })
        })?;
        Ok(())
    }

    fn delete(&self, py: Python<'_>, key: String) -> PyResult<()> {
        let path = validate_key(&key).map_err(PyValueError::new_err)?;
        py.allow_threads(|| {
            self.runtime
                .block_on(async {
                    match self.store.delete(&path).await {
                        Ok(()) => Ok(()),
                        Err(object_store::Error::NotFound { .. }) => Ok(()),
                        Err(other) => Err(map_store_error(other)),
                    }
                })
        })?;
        Ok(())
    }

    fn list(&self, py: Python<'_>, prefix: String) -> PyResult<Vec<String>> {
        let prefix = validate_prefix(&prefix).map_err(PyValueError::new_err)?;
        let keys = py.allow_threads(|| {
            self.runtime.block_on(async {
                let mut stream = self.store.list(prefix.as_ref());
                let mut keys = Vec::new();
                while let Some(item) = stream.next().await {
                    let meta = item.map_err(map_store_error)?;
                    keys.push(meta.location.to_string());
                }
                Ok::<Vec<String>, PyErr>(keys)
            })
        })?;
        Ok(keys)
    }

    fn list_details(&self, py: Python<'_>, prefix: String) -> PyResult<Vec<(String, i64)>> {
        let prefix = validate_prefix(&prefix).map_err(PyValueError::new_err)?;
        let items = py.allow_threads(|| {
            self.runtime.block_on(async {
                let mut stream = self.store.list(prefix.as_ref());
                let mut out = Vec::new();
                while let Some(item) = stream.next().await {
                    let meta = item.map_err(map_store_error)?;
                    out.push((meta.location.to_string(), meta.last_modified.timestamp()));
                }
                Ok::<Vec<(String, i64)>, PyErr>(out)
            })
        })?;
        Ok(items)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn key_validation_blocks_unsafe_paths() {
        assert!(validate_key("ghostbackup/chunks/plain/ab/file.gbc").is_ok());
        assert!(validate_key("").is_err());
        assert!(validate_key("/absolute").is_err());
        assert!(validate_key("../escape").is_err());
        assert!(validate_key("a/../b").is_err());
        assert!(validate_key("a//b").is_err());
        assert!(validate_key("a\\b").is_err());
        assert!(validate_key("a\0b").is_err());
    }

    #[test]
    fn prefix_validation_accepts_empty_and_trims_slash() {
        assert!(validate_prefix("").unwrap().is_none());
        assert!(validate_prefix("ghostbackup/").is_ok());
        assert!(validate_prefix("ghostbackup/chunks").is_ok());
        assert!(validate_prefix("../bad").is_err());
        assert!(validate_prefix("/leading").is_err());
    }
}
