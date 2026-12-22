//! Restore a full disk image recipe to a raw file or disk.

use std::fs::File;
use std::io::{Seek, SeekFrom, Write};
use std::path::Path;

use crate::chunk::{read_chunk_file, KeyMaterial};
use crate::recipe::Recipe;

const WRITE_BLOCK: usize = 4 * 1024 * 1024;
const ZERO_BLOCK: usize = 1024 * 1024;

struct ChunkStream<'a> {
    store_root: &'a Path,
    recipe: &'a Recipe,
    key: Option<&'a KeyMaterial>,
    index: usize,
    buffer: Vec<u8>,
    position: usize,
}

impl<'a> ChunkStream<'a> {
    fn new(
        store_root: &'a Path,
        recipe: &'a Recipe,
        key: Option<&'a KeyMaterial>,
    ) -> Self {
        Self {
            store_root,
            recipe,
            key,
            index: 0,
            buffer: Vec::new(),
            position: 0,
        }
    }

    fn read_exact(&mut self, out: &mut [u8]) -> Result<(), String> {
        let mut filled = 0usize;
        while filled < out.len() {
            if self.position >= self.buffer.len() {
                let Some(entry) = self.recipe.chunks.get(self.index) else {
                    return Err("Image data ended before the recipe was complete".into());
                };
                self.buffer = read_chunk_file(self.store_root, entry, self.key)?;
                self.position = 0;
                self.index += 1;
                if self.buffer.is_empty() {
                    continue;
                }
            }
            let take = (out.len() - filled).min(self.buffer.len() - self.position);
            out[filled..filled + take]
                .copy_from_slice(&self.buffer[self.position..self.position + take]);
            self.position += take;
            filled += take;
        }
        Ok(())
    }

    fn ensure_finished(&self) -> Result<(), String> {
        if self.index != self.recipe.chunks.len() || self.position != self.buffer.len() {
            return Err("Image data has unused bytes after the recipe".into());
        }
        Ok(())
    }
}

fn seek_start(target: &mut File, offset: u64) -> Result<(), String> {
    target
        .seek(SeekFrom::Start(offset))
        .map(|_| ())
        .map_err(|e| format!("Could not seek on the restore target: {e}"))
}

#[allow(clippy::too_many_arguments)]
fn write_zeros<F: FnMut(u64, u64)>(
    target: &mut File,
    start: u64,
    length: u64,
    zeros: &[u8],
    done: &mut u64,
    total: u64,
    progress: &mut F,
) -> Result<(), String> {
    if length == 0 {
        return Ok(());
    }
    seek_start(target, start)?;
    let mut remaining = length;
    while remaining > 0 {
        let take = remaining.min(zeros.len() as u64) as usize;
        target
            .write_all(&zeros[..take])
            .map_err(|e| format!("Could not zero the restore target: {e}"))?;
        remaining -= take as u64;
        *done = done.saturating_add(take as u64);
        progress((*done).min(total), total);
    }
    Ok(())
}

/// Write all extents from the image store to `target`.
///
/// Gaps between extents, the tail of the image disk, and any extra space on a
/// larger target disk are zeroed. Every chunk hash is verified before use.
pub fn restore_recipe<F: FnMut(u64, u64)>(
    store_root: &Path,
    recipe: &Recipe,
    key: Option<&KeyMaterial>,
    target: &mut File,
    target_size: u64,
    mut progress: F,
) -> Result<(), String> {
    recipe.validate()?;
    if target_size < recipe.disk_size {
        return Err(format!(
            "Target is too small: {target_size} bytes, image needs {} bytes.",
            recipe.disk_size
        ));
    }
    let mut stream = ChunkStream::new(store_root, recipe, key);
    let zeros = vec![0u8; ZERO_BLOCK];
    let mut block = vec![0u8; WRITE_BLOCK];
    let mut cursor = 0u64;
    let total = recipe.disk_size;
    let mut done = 0u64;

    for extent in &recipe.extents {
        if extent.disk_offset > cursor {
            write_zeros(
                target,
                cursor,
                extent.disk_offset - cursor,
                &zeros,
                &mut done,
                total,
                &mut progress,
            )?;
        }
        seek_start(target, extent.disk_offset)?;
        let mut remaining = extent.length;
        while remaining > 0 {
            let take = remaining.min(block.len() as u64) as usize;
            stream.read_exact(&mut block[..take])?;
            target
                .write_all(&block[..take])
                .map_err(|e| format!("Could not write to the restore target: {e}"))?;
            remaining -= take as u64;
            done = done.saturating_add(take as u64);
            progress(done.min(total), total);
        }
        cursor = extent.disk_offset + extent.length;
    }
    if cursor < total {
        write_zeros(
            target,
            cursor,
            total - cursor,
            &zeros,
            &mut done,
            total,
            &mut progress,
        )?;
    }
    stream.ensure_finished()?;
    if target_size > total {
        let mut tail_done = done;
        write_zeros(
            target,
            total,
            target_size - total,
            &zeros,
            &mut tail_done,
            total,
            &mut progress,
        )?;
    }
    target
        .flush()
        .map_err(|e| format!("Could not flush the restore target: {e}"))?;
    target
        .sync_all()
        .map_err(|e| format!("Could not finish writing the restore target: {e}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chunk::tests::encode_chunk;
    use crate::chunk::sha256_hex;
    use crate::recipe::{Extent, Recipe, RecipeChunk};
    use std::fs;
    use std::io::Read;

    fn temp_dir(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "gb-recovery-test-{}-{}",
            name,
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join(".ghostbackup").join("chunks")).unwrap();
        dir
    }

    fn write_store_chunk(
        store: &std::path::Path,
        data: &[u8],
        compress: bool,
        key: Option<&KeyMaterial>,
        fp: &str,
    ) -> RecipeChunk {
        let hash = sha256_hex(data);
        let blob = encode_chunk(data, compress, key, fp);
        let path = store
            .join(".ghostbackup")
            .join("chunks")
            .join(fp)
            .join(&hash[..2])
            .join(format!("{hash}.gbc"));
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, blob).unwrap();
        RecipeChunk {
            hash,
            key_fingerprint: fp.to_string(),
            size: data.len() as u64,
        }
    }

    fn sequence(len: usize, start: u8) -> Vec<u8> {
        (0..len).map(|i| start.wrapping_add((i % 251) as u8)).collect()
    }

    #[test]
    fn restores_plain_image_with_gaps_and_tail() {
        let store = temp_dir("plain");
        let first = sequence(120, 1);
        let second = sequence(200, 40);
        let chunks = vec![
            write_store_chunk(&store, &first, true, None, "plain"),
            write_store_chunk(&store, &second, false, None, "plain"),
        ];
        let recipe = Recipe {
            format: "gbimage1".into(),
            disk_size: 600,
            sector_size: 512,
            disk_model: None,
            disk_serial: None,
            created_at: None,
            hkdf_salt: None,
            extents: vec![
                Extent {
                    disk_offset: 50,
                    length: 120,
                    stream_offset: 0,
                },
                Extent {
                    disk_offset: 400,
                    length: 200,
                    stream_offset: 120,
                },
            ],
            chunks,
        };
        let target_path = store.join("target.img");
        let mut target = File::create(&target_path).unwrap();
        target.set_len(700).unwrap();
        let mut calls = Vec::new();
        restore_recipe(&store, &recipe, None, &mut target, 700, |done, total| {
            calls.push((done, total));
        })
        .unwrap();
        drop(target);
        assert!(!calls.is_empty());
        assert_eq!(calls.last().unwrap().1, 600);

        let mut data = Vec::new();
        File::open(&target_path).unwrap().read_to_end(&mut data).unwrap();
        assert_eq!(data.len(), 700);
        assert_eq!(&data[..50], &vec![0u8; 50][..]);
        assert_eq!(&data[50..170], &first[..]);
        assert_eq!(&data[170..400], &vec![0u8; 230][..]);
        assert_eq!(&data[400..600], &second[..]);
        assert_eq!(&data[600..700], &vec![0u8; 100][..]);
        let _ = fs::remove_dir_all(&store);
    }

    #[test]
    fn restores_encrypted_image_and_detects_wrong_key() {
        let salt = b"images-test-salt";
        let key_text = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=";
        let key = KeyMaterial::derive(key_text, salt).unwrap();
        let wrong = KeyMaterial::derive(
            "ZmVkY2JhOTg3NjU0MzIxMGZlZGNiYTk4NzY1NDMyMTA=",
            salt,
        )
        .unwrap();
        let store = temp_dir("encrypted");
        let data = sequence(300, 9);
        let chunks = vec![write_store_chunk(
            &store,
            &data,
            true,
            Some(&key),
            &key.fingerprint,
        )];
        let recipe = Recipe {
            format: "gbimage1".into(),
            disk_size: 300,
            sector_size: 512,
            disk_model: None,
            disk_serial: None,
            created_at: None,
            hkdf_salt: Some("aW1hZ2VzLXRlc3Qtc2FsdA==".into()),
            extents: vec![Extent {
                disk_offset: 0,
                length: 300,
                stream_offset: 0,
            }],
            chunks,
        };

        let target_path = store.join("target.img");
        let mut target = File::create(&target_path).unwrap();
        target.set_len(300).unwrap();
        assert!(restore_recipe(&store, &recipe, Some(&wrong), &mut target, 300, |_, _| {})
            .unwrap_err()
            .contains("Wrong encryption key"));

        let mut target = File::create(&target_path).unwrap();
        target.set_len(300).unwrap();
        restore_recipe(&store, &recipe, Some(&key), &mut target, 300, |_, _| {}).unwrap();
        drop(target);
        assert_eq!(fs::read(&target_path).unwrap(), data);
        let _ = fs::remove_dir_all(&store);
    }

    #[test]
    fn rejects_small_target_and_corrupt_chunk() {
        let store = temp_dir("corrupt");
        let data = sequence(16, 3);
        let mut chunk = write_store_chunk(&store, &data, false, None, "plain");
        let recipe = Recipe {
            format: "gbimage1".into(),
            disk_size: 16,
            sector_size: 512,
            disk_model: None,
            disk_serial: None,
            created_at: None,
            hkdf_salt: None,
            extents: vec![Extent {
                disk_offset: 0,
                length: 16,
                stream_offset: 0,
            }],
            chunks: vec![chunk.clone()],
        };
        let mut target = File::create(store.join("small.img")).unwrap();
        target.set_len(8).unwrap();
        assert!(restore_recipe(&store, &recipe, None, &mut target, 8, |_, _| {})
            .unwrap_err()
            .contains("too small"));

        let chunk_path = store
            .join(".ghostbackup")
            .join("chunks")
            .join("plain")
            .join(&chunk.hash[..2])
            .join(format!("{}.gbc", chunk.hash));
        let mut blob = fs::read(&chunk_path).unwrap();
        let last = blob.len() - 1;
        blob[last] ^= 0xff;
        fs::write(&chunk_path, blob).unwrap();
        chunk.size = 16;
        let mut target = File::create(store.join("target.img")).unwrap();
        target.set_len(16).unwrap();
        assert!(restore_recipe(&store, &recipe, None, &mut target, 16, |_, _| {}).is_err());
        let _ = fs::remove_dir_all(&store);
    }
}
