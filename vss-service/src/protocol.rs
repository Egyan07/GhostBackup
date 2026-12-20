use serde::{Deserialize, Serialize};

/// One request line sent by the GhostBackup backend over the named pipe.
#[derive(Debug, Deserialize)]
pub struct Request {
    pub token: String,
    pub action: String,
    #[serde(default)]
    pub volume: Option<String>,
    #[serde(default)]
    pub id: Option<String>,
}

/// One response line sent back to the backend.
#[derive(Debug, Serialize, Deserialize, Default)]
pub struct Response {
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub device: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mount: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub volume: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub removed: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub snapshots: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub version: Option<String>,
}

impl Response {
    pub fn ok() -> Self {
        Self {
            ok: true,
            ..Self::default()
        }
    }

    pub fn error(message: impl Into<String>) -> Self {
        Self {
            ok: false,
            error: Some(message.into()),
            ..Self::default()
        }
    }
}

/// A shadow copy tracked by this service.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Snapshot {
    pub id: String,
    pub device: String,
    pub volume: String,
    /// Local folder link the desktop app can read with normal file paths.
    #[serde(default)]
    pub mount: String,
}

/// A local drive root such as `C:\`.
pub fn valid_volume(value: &str) -> bool {
    let b = value.as_bytes();
    b.len() == 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && b[2] == b'\\'
}

/// VSS snapshot IDs are GUIDs, usually wrapped in braces by WMI.
pub fn valid_id(value: &str) -> bool {
    let inner = if value.starts_with('{') && value.ends_with('}') {
        &value[1..value.len().saturating_sub(1)]
    } else {
        value
    };
    (8..=64).contains(&inner.len())
        && inner
            .bytes()
            .all(|b| b.is_ascii_hexdigit() || b == b'-')
}

/// Normalise `c:\` to `C:\`.
pub fn normalise_volume(value: &str) -> String {
    let mut out = value.to_string();
    if let Some(first) = out.get(0..1) {
        out.replace_range(0..1, &first.to_ascii_uppercase());
    }
    out
}

/// Compare two secrets without stopping at the first different byte.
pub fn constant_time_eq(a: &str, b: &str) -> bool {
    let a = a.as_bytes();
    let b = b.as_bytes();
    let mut diff = a.len() ^ b.len();
    let max = a.len().max(b.len());
    for i in 0..max {
        let x = *a.get(i).unwrap_or(&0);
        let y = *b.get(i).unwrap_or(&0);
        diff |= (x ^ y) as usize;
    }
    diff == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_drive_roots_only() {
        assert!(valid_volume("C:\\"));
        assert!(valid_volume("d:\\"));
        assert!(!valid_volume("C:"));
        assert!(!valid_volume("C:\\folder"));
        assert!(!valid_volume("\\\\server\\share"));
        assert!(!valid_volume(""));
    }

    #[test]
    fn validates_snapshot_ids() {
        assert!(valid_id("01234567-89ab-cdef-0123-456789abcdef"));
        assert!(valid_id("{01234567-89AB-CDEF-0123-456789ABCDEF}"));
        assert!(valid_id("0123456789ABCDEF"));
        assert!(!valid_id("{01234567-89ab-cdef-0123-456789abcdef"));
        assert!(!valid_id("{}0123456789ABCDEF"));
        assert!(!valid_id("not-a-guid!"));
        assert!(!valid_id("short"));
        assert!(!valid_id(""));
    }

    #[test]
    fn normalises_volume_letter() {
        assert_eq!(normalise_volume("c:\\"), "C:\\");
        assert_eq!(normalise_volume("D:\\"), "D:\\");
    }

    #[test]
    fn token_compare_checks_full_value() {
        assert!(constant_time_eq("secret-token", "secret-token"));
        assert!(!constant_time_eq("secret-token", "secret-tokens"));
        assert!(!constant_time_eq("secret-token", "secret-tokeN"));
        assert!(!constant_time_eq("", "secret-token"));
    }

    #[test]
    fn request_and_response_round_trip() {
        let req: Request = serde_json::from_str(
            r#"{"token":"abc","action":"create","volume":"C:\\"}"#,
        )
        .unwrap();
        assert_eq!(req.action, "create");
        assert_eq!(req.volume.as_deref(), Some("C:\\"));

        let mut resp = Response::ok();
        resp.id = Some("id-1".into());
        let text = serde_json::to_string(&resp).unwrap();
        assert!(text.contains("\"ok\":true"));
        assert!(text.contains("\"id\":\"id-1\""));
        assert!(!text.contains("error"));
    }
}
