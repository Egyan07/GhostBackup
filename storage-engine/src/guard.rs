//! Ransomware guard helpers: canary files and change-pattern evaluation.
//!
//! The Python backend passes the previous clean file list and the changed file
//! list from the current scan. Rust handles the filesystem checks and rules so
//! large folders stay fast.

use std::collections::HashSet;
use std::path::Path;

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

const RANSOM_EXTENSIONS: &[&str] = &[
    "locked", "lock", "crypt", "crypted", "cryptolocker", "encrypted", "enc", "encryp",
    "wncry", "wannacry", "wcry", "ryk", "ryuk", "conti", "locky", "zepto", "cerber",
    "cerber2", "makop", "phobos", "djvu", "stop", "maze", "egregor", "revil",
    "sodinokibi", "avaddon", "babuk", "blackmatter", "hive", "quantum", "royal", "play",
    "blackcat", "alphv", "lockbit", "kadok", "threat", "mallox", "elbie", "bluesky",
    "paym", "ransom", "xtbl", "cry", "cryp1", "crypz", "ecc", "eee", "exx", "ttt",
    "vvv", "zzzz", "micro", "krab", "atom", "thor", "petya", "notpetya", "badrabbit",
    "darkside", "blackmamba", "medusa", "qlocker", "qlock", "gcrypt", "cpt", "czv",
];

#[derive(Debug, PartialEq)]
pub struct GuardResult {
    pub suspicious: bool,
    pub reasons: Vec<String>,
    pub changed: usize,
    pub deleted: usize,
    pub affected: usize,
    pub total_previous: usize,
    pub ratio: f64,
    pub ransom_hits: Vec<String>,
    pub mass_change: bool,
}

fn ransom_extension(path: &str) -> Option<String> {
    let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
    let (_, ext) = name.rsplit_once('.')?;
    let lower = ext.to_ascii_lowercase();
    if RANSOM_EXTENSIONS.contains(&lower.as_str()) {
        Some(lower)
    } else {
        None
    }
}

pub fn evaluate(
    previous_paths: &[String],
    changed_paths: &[String],
    threshold_percent: f64,
    min_files: usize,
    check_mass_change: bool,
    check_extensions: bool,
) -> Result<GuardResult, String> {
    if threshold_percent.is_nan() || !(0.0..=100.0).contains(&threshold_percent) {
        return Err("threshold_percent must be between 0 and 100".to_string());
    }
    if min_files == 0 {
        return Err("min_files must be at least 1".to_string());
    }

    let mut previous: Vec<String> = previous_paths
        .iter()
        .map(|p| p.trim().to_string())
        .filter(|p| !p.is_empty())
        .collect();
    previous.sort();
    previous.dedup();

    let mut changed: Vec<String> = changed_paths
        .iter()
        .map(|p| p.trim().to_string())
        .filter(|p| !p.is_empty())
        .collect();
    changed.sort();
    changed.dedup();

    let mut previous_set: HashSet<&str> = HashSet::new();
    let mut deleted = 0usize;
    for path in &previous {
        if previous_set.insert(path.as_str()) && !Path::new(path).exists() {
            deleted += 1;
        }
    }
    let total_previous = previous_set.len();
    let changed_count = changed.len();
    let affected = changed_count + deleted;
    let ratio = if total_previous > 0 {
        (affected as f64 / total_previous as f64) * 100.0
    } else {
        0.0
    };

    let mut ransom_hits: Vec<String> = Vec::new();
    if check_extensions {
        for path in &changed {
            if ransom_extension(path).is_some() {
                let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
                ransom_hits.push(name.to_string());
                if ransom_hits.len() >= 10 {
                    break;
                }
            }
        }
    }

    let mass_change = check_mass_change
        && total_previous >= min_files
        && affected >= min_files
        && ratio >= threshold_percent;

    let mut reasons: Vec<String> = Vec::new();
    if !ransom_hits.is_empty() {
        reasons.push(format!(
            "{} file(s) have a known ransomware extension (for example {})",
            ransom_hits.len(),
            ransom_hits[0]
        ));
    }
    if mass_change {
        reasons.push(format!(
            "{} of {} previous files changed or disappeared ({:.0}%)",
            affected, total_previous, ratio
        ));
    }

    Ok(GuardResult {
        suspicious: !reasons.is_empty(),
        reasons,
        changed: changed_count,
        deleted,
        affected,
        total_previous,
        ratio,
        ransom_hits,
        mass_change,
    })
}

#[pyfunction]
#[pyo3(signature = (previous_paths, changed_paths, threshold_percent=30.0, min_files=25, check_mass_change=true, check_extensions=true))]
pub fn evaluate_guard<'py>(
    py: Python<'py>,
    previous_paths: Vec<String>,
    changed_paths: Vec<String>,
    threshold_percent: f64,
    min_files: usize,
    check_mass_change: bool,
    check_extensions: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let result = evaluate(
        &previous_paths,
        &changed_paths,
        threshold_percent,
        min_files,
        check_mass_change,
        check_extensions,
    )
    .map_err(PyValueError::new_err)?;
    let dict = PyDict::new(py);
    dict.set_item("suspicious", result.suspicious)?;
    dict.set_item("reasons", result.reasons)?;
    dict.set_item("changed", result.changed)?;
    dict.set_item("deleted", result.deleted)?;
    dict.set_item("affected", result.affected)?;
    dict.set_item("total_previous", result.total_previous)?;
    dict.set_item("ratio", result.ratio)?;
    dict.set_item("ransom_hits", result.ransom_hits)?;
    dict.set_item("mass_change", result.mass_change)?;
    Ok(dict)
}

#[pyfunction]
pub fn canary_create(path: String, content: String) -> PyResult<String> {
    let file_path = Path::new(&path);
    if let Some(parent) = file_path.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|e| PyOSError::new_err(format!("Could not create canary folder: {e}")))?;
    }
    std::fs::write(file_path, content.as_bytes())
        .map_err(|e| PyOSError::new_err(format!("Could not write canary file {path}: {e}")))?;
    Ok(crate::sha256_hex(content.as_bytes()))
}

#[pyfunction]
pub fn canary_check(path: String, expected_hash: String) -> PyResult<String> {
    let file_path = Path::new(&path);
    if !file_path.exists() {
        return Ok("missing".to_string());
    }
    let data = std::fs::read(file_path)
        .map_err(|e| PyOSError::new_err(format!("Could not read canary file {path}: {e}")))?;
    let actual = crate::sha256_hex(&data);
    if actual.eq_ignore_ascii_case(expected_hash.trim()) {
        Ok("ok".to_string())
    } else {
        Ok("changed".to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(tag: &str) -> std::path::PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "ghostbackup_guard_{}_{}_{}",
            tag,
            std::process::id(),
            nanos
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn ransom_extension_is_case_insensitive() {
        let result = evaluate(
            &[],
            &[
                "C:/Docs/report.LOCKED".to_string(),
                "C:/Docs/normal.xlsx".to_string(),
                "C:/Docs/ledger.pdf".to_string(),
            ],
            30.0,
            25,
            false,
            true,
        )
        .unwrap();
        assert!(result.suspicious);
        assert_eq!(result.ransom_hits, vec!["report.LOCKED"]);
        assert!(result.reasons[0].contains("ransomware extension"));
    }

    #[test]
    fn mass_change_triggers_on_many_deleted_or_changed_files() {
        let dir = temp_dir("mass");
        let mut previous = Vec::new();
        for name in ["a.txt", "b.txt", "c.txt", "d.txt"] {
            let path = dir.join(name);
            fs::write(&path, b"x").unwrap();
            previous.push(path.to_string_lossy().to_string());
        }
        fs::remove_file(dir.join("a.txt")).unwrap();
        fs::remove_file(dir.join("b.txt")).unwrap();
        let new_path = dir.join("new.txt");
        fs::write(&new_path, b"y").unwrap();

        let result = evaluate(
            &previous,
            &[new_path.to_string_lossy().to_string()],
            30.0,
            2,
            true,
            true,
        )
        .unwrap();
        assert_eq!(result.deleted, 2);
        assert_eq!(result.changed, 1);
        assert_eq!(result.total_previous, 4);
        assert_eq!(result.affected, 3);
        assert!(result.mass_change);
        assert!(result.suspicious);
        assert!((result.ratio - 75.0).abs() < 0.01);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn mass_change_stays_quiet_below_threshold_and_min_files() {
        let result = evaluate(
            &[],
            &["C:/Docs/a.txt".to_string()],
            30.0,
            25,
            true,
            true,
        )
        .unwrap();
        assert!(!result.suspicious);
        assert!(!result.mass_change);
        assert_eq!(result.total_previous, 0);
    }

    #[test]
    fn checks_can_be_disabled() {
        let result = evaluate(
            &[],
            &["C:/Docs/report.locked".to_string()],
            30.0,
            25,
            false,
            false,
        )
        .unwrap();
        assert!(!result.suspicious);
        assert!(result.ransom_hits.is_empty());
    }

    #[test]
    fn rejects_invalid_threshold_and_min_files() {
        assert!(evaluate(&[], &[], 101.0, 25, true, true).is_err());
        assert!(evaluate(&[], &[], f64::NAN, 25, true, true).is_err());
        assert!(evaluate(&[], &[], 30.0, 0, true, true).is_err());
    }

    #[test]
    fn canary_round_trip_detects_change_and_missing_file() {
        let dir = temp_dir("canary");
        let path = dir.join(".ghostbackup-canary");
        let path_str = path.to_string_lossy().to_string();
        let content = "GhostBackup canary file\n";
        let hash = canary_create(path_str.clone(), content.to_string()).unwrap();
        assert_eq!(
            canary_check(path_str.clone(), hash.clone()).unwrap(),
            "ok"
        );
        fs::write(&path, b"encrypted by malware").unwrap();
        assert_eq!(canary_check(path_str.clone(), hash).unwrap(), "changed");
        fs::remove_file(&path).unwrap();
        assert_eq!(canary_check(path_str, "deadbeef".to_string()).unwrap(), "missing");
        let _ = fs::remove_dir_all(&dir);
    }
}
