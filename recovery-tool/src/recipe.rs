//! Image recipe parsing and validation for offline restore.
//!
//! The format matches `backend/images.py` (`gbimage1`). A recipe maps disk
//! extents to a stream of content-defined chunks stored in the chunk store.

use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

pub const RECIPE_FORMAT: &str = "gbimage1";
pub const DEFAULT_HKDF_SALT: &[u8] = b"ghostbackup-stream-v1";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Extent {
    pub disk_offset: u64,
    pub length: u64,
    pub stream_offset: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RecipeChunk {
    pub hash: String,
    pub key_fingerprint: String,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Recipe {
    pub format: String,
    pub disk_size: u64,
    #[serde(default = "default_sector_size")]
    pub sector_size: u64,
    #[serde(default)]
    pub disk_model: Option<String>,
    #[serde(default)]
    pub disk_serial: Option<String>,
    #[serde(default)]
    pub created_at: Option<String>,
    #[serde(default)]
    pub hkdf_salt: Option<String>,
    pub extents: Vec<Extent>,
    pub chunks: Vec<RecipeChunk>,
}

fn default_sector_size() -> u64 {
    512
}

fn is_hex(text: &str, len: usize) -> bool {
    text.len() == len
        && text
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

impl Recipe {
    pub fn parse_bytes(raw: &[u8]) -> Result<Self, String> {
        let recipe: Recipe =
            serde_json::from_slice(raw).map_err(|e| format!("Could not read the image recipe: {e}"))?;
        recipe.validate()?;
        Ok(recipe)
    }

    pub fn load(path: &Path) -> Result<Self, String> {
        let raw = fs::read(path)
            .map_err(|e| format!("Could not read the image recipe {}: {e}", path.display()))?;
        Self::parse_bytes(&raw)
    }

    pub fn validate(&self) -> Result<(), String> {
        if self.format != RECIPE_FORMAT {
            return Err("Invalid image recipe format".into());
        }
        if self.disk_size == 0 {
            return Err("Invalid image disk size".into());
        }
        if self.sector_size != 512 && self.sector_size != 4096 {
            return Err("Invalid image sector size".into());
        }

        let mut previous_end = 0u64;
        let mut stream_cursor = 0u64;
        for extent in &self.extents {
            if extent.length == 0 {
                return Err("Invalid image extent value".into());
            }
            let disk_end = extent
                .disk_offset
                .checked_add(extent.length)
                .ok_or_else(|| "Image extent is outside the disk".to_string())?;
            if disk_end > self.disk_size {
                return Err("Image extent is outside the disk".into());
            }
            if extent.disk_offset < previous_end {
                return Err("Image extents overlap or are out of order".into());
            }
            if extent.stream_offset != stream_cursor {
                return Err("Image extent stream offsets do not line up".into());
            }
            previous_end = disk_end;
            stream_cursor = stream_cursor
                .checked_add(extent.length)
                .ok_or_else(|| "Image extent value is too large".to_string())?;
        }

        let mut chunk_bytes = 0u64;
        for chunk in &self.chunks {
            if !is_hex(&chunk.hash, 64) {
                return Err("Invalid image chunk hash".into());
            }
            if chunk.key_fingerprint != "plain" && !is_hex(&chunk.key_fingerprint, 16) {
                return Err("Invalid image chunk key fingerprint".into());
            }
            if chunk.size == 0 {
                return Err("Invalid image chunk size".into());
            }
            chunk_bytes = chunk_bytes
                .checked_add(chunk.size)
                .ok_or_else(|| "Image chunk size is too large".to_string())?;
        }
        if chunk_bytes != stream_cursor {
            return Err("Image chunks do not match the image data length".into());
        }
        Ok(())
    }

    pub fn salt_bytes(&self) -> Result<Vec<u8>, String> {
        let Some(text) = self.hkdf_salt.as_deref().map(str::trim).filter(|s| !s.is_empty()) else {
            return Ok(DEFAULT_HKDF_SALT.to_vec());
        };
        decode_base64(text).ok_or_else(|| "Invalid HKDF salt in the image recipe".to_string())
    }

    /// Return the one encryption key fingerprint used by this image, if any.
    pub fn encrypted_fingerprint(&self) -> Result<Option<String>, String> {
        let mut found: Option<&str> = None;
        for chunk in &self.chunks {
            if chunk.key_fingerprint == "plain" {
                continue;
            }
            match found {
                None => found = Some(chunk.key_fingerprint.as_str()),
                Some(current) if current != chunk.key_fingerprint => {
                    return Err(
                        "This image uses more than one encryption key. This recovery tool cannot restore it."
                            .into(),
                    );
                }
                _ => {}
            }
        }
        Ok(found.map(str::to_string))
    }
}

pub fn decode_base64(text: &str) -> Option<Vec<u8>> {
    use base64::Engine;
    let cleaned = text.trim().trim_end_matches('=');
    if cleaned.is_empty() {
        return None;
    }
    if let Ok(bytes) = base64::engine::general_purpose::URL_SAFE_NO_PAD.decode(cleaned) {
        return Some(bytes);
    }
    base64::engine::general_purpose::STANDARD_NO_PAD
        .decode(cleaned)
        .ok()
}

pub fn images_dir(store_root: &Path) -> PathBuf {
    store_root.join(".ghostbackup").join("images")
}

pub fn chunk_file_path(store_root: &Path, hash: &str, key_fingerprint: &str) -> PathBuf {
    let prefix = hash.get(..2).unwrap_or(hash);
    store_root
        .join(".ghostbackup")
        .join("chunks")
        .join(key_fingerprint)
        .join(prefix)
        .join(format!("{hash}.gbc"))
}

/// List recipe files from a store. Files are named `image_<id>.json`.
pub fn list_recipe_files(store_root: &Path) -> Result<Vec<(String, PathBuf)>, String> {
    let dir = images_dir(store_root);
    let entries = fs::read_dir(&dir).map_err(|e| {
        format!(
            "No GhostBackup images were found in {}. Expected folder: {} ({e})",
            store_root.display(),
            dir.display()
        )
    })?;
    let mut out: Vec<(String, PathBuf)> = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) != Some("json") {
            continue;
        }
        let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("");
        if !stem.starts_with("image_") {
            continue;
        }
        let id = stem.trim_start_matches("image_");
        if id.is_empty() || !id.chars().all(|c| c.is_ascii_digit()) {
            continue;
        }
        out.push((id.to_string(), path));
    }
    out.sort_by(|a, b| {
        let ai = a.0.parse::<u64>().unwrap_or(u64::MAX);
        let bi = b.0.parse::<u64>().unwrap_or(u64::MAX);
        ai.cmp(&bi).then_with(|| a.0.cmp(&b.0))
    });
    if out.is_empty() {
        return Err(format!(
            "No GhostBackup images were found in {}",
            dir.display()
        ));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_recipe_json() -> serde_json::Value {
        serde_json::json!({
            "format": "gbimage1",
            "disk_size": 1000,
            "sector_size": 512,
            "disk_model": "Test Disk",
            "disk_serial": "SN-1",
            "created_at": "2026-12-22T10:00:00+00:00",
            "hkdf_salt": "aW1hZ2VzLXRlc3Qtc2FsdA==",
            "extents": [
                {"disk_offset": 0, "length": 100, "stream_offset": 0},
                {"disk_offset": 500, "length": 200, "stream_offset": 100}
            ],
            "chunks": [
                {"hash": "a".repeat(64), "key_fingerprint": "plain", "size": 150},
                {"hash": "b".repeat(64), "key_fingerprint": "plain", "size": 150}
            ]
        })
    }

    #[test]
    fn parses_valid_recipe_and_metadata() {
        let raw = serde_json::to_vec(&sample_recipe_json()).unwrap();
        let recipe = Recipe::parse_bytes(&raw).unwrap();
        assert_eq!(recipe.disk_size, 1000);
        assert_eq!(recipe.disk_model.as_deref(), Some("Test Disk"));
        assert_eq!(recipe.salt_bytes().unwrap(), b"images-test-salt");
        assert_eq!(recipe.encrypted_fingerprint().unwrap(), None);
    }

    #[test]
    fn falls_back_to_legacy_salt_when_missing() {
        let mut value = sample_recipe_json();
        value.as_object_mut().unwrap().remove("hkdf_salt");
        let recipe = Recipe::parse_bytes(&serde_json::to_vec(&value).unwrap()).unwrap();
        assert_eq!(recipe.salt_bytes().unwrap(), DEFAULT_HKDF_SALT);
    }

    #[test]
    fn rejects_bad_shapes() {
        let mut value = sample_recipe_json();
        value["format"] = serde_json::json!("bad");
        assert!(Recipe::parse_bytes(&serde_json::to_vec(&value).unwrap()).is_err());

        let mut value = sample_recipe_json();
        value["chunks"][0]["hash"] = serde_json::json!("xyz");
        assert!(Recipe::parse_bytes(&serde_json::to_vec(&value).unwrap()).is_err());

        let mut value = sample_recipe_json();
        value["extents"][1]["stream_offset"] = serde_json::json!(50);
        assert!(Recipe::parse_bytes(&serde_json::to_vec(&value).unwrap()).is_err());

        let mut value = sample_recipe_json();
        value["extents"][1]["disk_offset"] = serde_json::json!(900);
        assert!(Recipe::parse_bytes(&serde_json::to_vec(&value).unwrap()).is_err());

        let mut value = sample_recipe_json();
        value["chunks"][1]["size"] = serde_json::json!(149);
        assert!(Recipe::parse_bytes(&serde_json::to_vec(&value).unwrap()).is_err());
    }

    #[test]
    fn rejects_multiple_encryption_keys() {
        let mut value = sample_recipe_json();
        value["chunks"][0]["key_fingerprint"] = serde_json::json!("0123456789abcdef");
        value["chunks"][1]["key_fingerprint"] = serde_json::json!("fedcba9876543210");
        let recipe = Recipe::parse_bytes(&serde_json::to_vec(&value).unwrap()).unwrap();
        assert!(recipe.encrypted_fingerprint().is_err());
    }
}
