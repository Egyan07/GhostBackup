//! Chunk decoding for offline restore.
//!
//! Chunk files use the same header and crypto as `backend/chunk_store.py`:
//! 15-byte header, optional zstd payload, optional AES-256-GCM payload with a
//! 12-byte nonce prefix. Chunk hashes are SHA-256 of plaintext bytes.

use std::fs;
use std::path::Path;

use aes_gcm::aead::{Aead, KeyInit};
use aes_gcm::{Aes256Gcm, Nonce};
use hkdf::Hkdf;
use sha2::{Digest, Sha256};

use crate::recipe::{chunk_file_path, decode_base64, RecipeChunk};

const CHUNK_MAGIC: &[u8; 5] = b"GBCH1";
const CHUNK_VERSION: u8 = 1;
const CHUNK_HEADER_LEN: usize = 15;
const FLAG_COMPRESSED: u8 = 1;
const FLAG_ENCRYPTED: u8 = 2;
const MAX_CHUNK_PLAINTEXT: u64 = 256 * 1024 * 1024;

pub fn sha256_hex(data: &[u8]) -> String {
    let digest = Sha256::digest(data);
    let mut out = String::with_capacity(digest.len() * 2);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{:02x}", byte);
    }
    out
}

pub struct KeyMaterial {
    derived: [u8; 32],
    pub fingerprint: String,
}

impl KeyMaterial {
    pub fn derive(text: &str, salt: &[u8]) -> Result<Self, String> {
        let cleaned = text.trim();
        if cleaned.is_empty() {
            return Err("An encryption key is required for this image.".into());
        }
        let raw = decode_base64(cleaned).ok_or_else(|| {
            "The encryption key is not valid base64. Copy the full key without extra spaces."
                .to_string()
        })?;
        if raw.len() != 32 {
            return Err(
                "The encryption key must decode to 32 bytes. Copy the full GhostBackup encryption key."
                    .into(),
            );
        }
        let hkdf = Hkdf::<Sha256>::new(Some(salt), &raw);
        let mut derived = [0u8; 32];
        hkdf.expand(b"aesgcm-encrypt", &mut derived)
            .map_err(|_| "Could not derive the image encryption key".to_string())?;
        let fingerprint = sha256_hex(&derived)[..16].to_string();
        Ok(Self {
            derived,
            fingerprint,
        })
    }
}

pub fn read_chunk_file(
    store_root: &Path,
    entry: &RecipeChunk,
    key: Option<&KeyMaterial>,
) -> Result<Vec<u8>, String> {
    let short_hash = entry.hash.get(..8).unwrap_or(&entry.hash);
    let path = chunk_file_path(store_root, &entry.hash, &entry.key_fingerprint);
    let blob = fs::read(&path).map_err(|e| {
        format!(
            "Could not read chunk {short_hash} at {}: {e}",
            path.display()
        )
    })?;
    decode_chunk_blob(&blob, entry, key)
        .map_err(|e| format!("Chunk {short_hash}: {e}"))
}

pub fn decode_chunk_blob(
    blob: &[u8],
    entry: &RecipeChunk,
    key: Option<&KeyMaterial>,
) -> Result<Vec<u8>, String> {
    if blob.len() < CHUNK_HEADER_LEN {
        return Err("file is too short".into());
    }
    if &blob[..5] != CHUNK_MAGIC {
        return Err("bad chunk header".into());
    }
    let version = blob[5];
    if version != CHUNK_VERSION {
        return Err(format!("unsupported chunk version {version}"));
    }
    let flags = blob[6];
    if flags & !(FLAG_COMPRESSED | FLAG_ENCRYPTED) != 0 {
        return Err("unsupported chunk flags".into());
    }
    let original_size = u64::from_be_bytes([
        blob[7], blob[8], blob[9], blob[10], blob[11], blob[12], blob[13], blob[14],
    ]);
    if original_size == 0 || original_size > MAX_CHUNK_PLAINTEXT {
        return Err("invalid chunk plaintext size".into());
    }
    if original_size != entry.size {
        return Err("chunk size does not match the image recipe".into());
    }

    let mut payload: Vec<u8> = blob[CHUNK_HEADER_LEN..].to_vec();
    if flags & FLAG_ENCRYPTED != 0 {
        let key = key.ok_or_else(|| {
            "This chunk is encrypted. Enter the encryption key to restore the image.".to_string()
        })?;
        if entry.key_fingerprint == "plain" || key.fingerprint != entry.key_fingerprint {
            return Err("Wrong encryption key for this image.".into());
        }
        if payload.len() < 12 + 16 {
            return Err("encrypted payload is too short".into());
        }
        let cipher = Aes256Gcm::new_from_slice(&key.derived)
            .map_err(|_| "Could not set up AES-GCM decryption".to_string())?;
        let nonce = Nonce::from_slice(&payload[..12]);
        payload = cipher
            .decrypt(nonce, &payload[12..])
            .map_err(|_| "Could not decrypt the chunk. The key is wrong or the chunk is damaged.".to_string())?;
    }

    let data = if flags & FLAG_COMPRESSED != 0 {
        zstd::bulk::decompress(&payload, original_size as usize)
            .map_err(|e| format!("Could not decompress the chunk: {e}"))?
    } else {
        payload
    };
    if data.len() as u64 != original_size {
        return Err("chunk size mismatch after decode".into());
    }
    if sha256_hex(&data) != entry.hash {
        return Err("chunk content hash mismatch. The chunk is damaged.".into());
    }
    Ok(data)
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use aes_gcm::aead::OsRng;
    use aes_gcm::aead::rand_core::RngCore;

    pub fn encode_chunk(
        data: &[u8],
        compress: bool,
        key: Option<&KeyMaterial>,
        fingerprint: &str,
    ) -> Vec<u8> {
        let mut flags = 0u8;
        let mut payload = data.to_vec();
        if compress {
            payload = zstd::bulk::compress(&payload, 3).unwrap();
            flags |= FLAG_COMPRESSED;
        }
        if let Some(key) = key {
            let cipher = Aes256Gcm::new_from_slice(&key.derived).unwrap();
            let mut nonce_bytes = [0u8; 12];
            OsRng.fill_bytes(&mut nonce_bytes);
            let ciphertext = cipher.encrypt(Nonce::from_slice(&nonce_bytes), payload.as_slice()).unwrap();
            let mut combined = nonce_bytes.to_vec();
            combined.extend_from_slice(&ciphertext);
            payload = combined;
            flags |= FLAG_ENCRYPTED;
        }
        let mut out = Vec::new();
        out.extend_from_slice(CHUNK_MAGIC);
        out.push(CHUNK_VERSION);
        out.push(flags);
        out.extend_from_slice(&(data.len() as u64).to_be_bytes());
        out.extend_from_slice(&payload);
        let _ = fingerprint;
        out
    }

    #[test]
    fn decodes_plain_and_compressed_chunks() {
        let data = b"accounting data ".repeat(500);
        let entry = RecipeChunk {
            hash: sha256_hex(&data),
            key_fingerprint: "plain".into(),
            size: data.len() as u64,
        };
        for compress in [false, true] {
            let blob = encode_chunk(&data, compress, None, "plain");
            let decoded = decode_chunk_blob(&blob, &entry, None).unwrap();
            assert_eq!(decoded, data);
        }
    }

    #[test]
    fn decodes_encrypted_chunk_and_rejects_wrong_key() {
        let salt = b"images-test-salt";
        let key_text = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=";
        let key = KeyMaterial::derive(key_text, salt).unwrap();
        let wrong = KeyMaterial::derive(
            "ZmVkY2JhOTg3NjU0MzIxMGZlZGNiYTk4NzY1NDMyMTA=",
            salt,
        )
        .unwrap();
        let data = b"secret disk sectors".repeat(100);
        let entry = RecipeChunk {
            hash: sha256_hex(&data),
            key_fingerprint: key.fingerprint.clone(),
            size: data.len() as u64,
        };
        let blob = encode_chunk(&data, true, Some(&key), &key.fingerprint);
        assert_eq!(decode_chunk_blob(&blob, &entry, Some(&key)).unwrap(), data);
        assert!(decode_chunk_blob(&blob, &entry, Some(&wrong)).is_err());
        assert!(decode_chunk_blob(&blob, &entry, None).is_err());
    }

    #[test]
    fn rejects_damaged_chunk_and_bad_hash() {
        let data = b"data".repeat(50);
        let entry = RecipeChunk {
            hash: sha256_hex(&data),
            key_fingerprint: "plain".into(),
            size: data.len() as u64,
        };
        let mut blob = encode_chunk(&data, false, None, "plain");
        let last = blob.len() - 1;
        blob[last] ^= 0xff;
        assert!(decode_chunk_blob(&blob, &entry, None).is_err());
    }

    #[test]
    fn key_derivation_matches_fingerprint_and_rejects_short_key() {
        let key = KeyMaterial::derive(
            "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
            b"images-test-salt",
        )
        .unwrap();
        assert_eq!(key.fingerprint.len(), 16);
        assert!(KeyMaterial::derive("", b"salt").is_err());
        assert!(KeyMaterial::derive("not base64!!", b"salt").is_err());
        assert!(KeyMaterial::derive("YWJj", b"salt").is_err());
    }
}
