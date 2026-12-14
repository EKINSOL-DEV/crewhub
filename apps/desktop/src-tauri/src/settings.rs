//! The owner's settings file, `<data>/settings.json`. In this slice only the port; the file keeps every other key it has.

use std::fs;
use std::path::Path;

pub const DEFAULT_PORT: u16 = 8091;
pub const DEFAULT_OWNER: &str = "owner";

/// The id the first account must carry (`owner_id` in the file): a-z, 0-9 and '-', 2 to 32 characters, else the default.
pub fn parse_owner(text: &str) -> String {
    let valid = |id: &str| {
        (2..=32).contains(&id.len())
            && id.starts_with(|c: char| c.is_ascii_lowercase() || c.is_ascii_digit())
            && id.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
    };
    serde_json::from_str::<serde_json::Value>(text)
        .ok()
        .and_then(|value| value.get("owner_id").and_then(|id| id.as_str().map(str::to_string)))
        .filter(|id| valid(id))
        .unwrap_or_else(|| DEFAULT_OWNER.to_string())
}

pub fn read_owner(data: &Path) -> String {
    parse_owner(&fs::read_to_string(data.join("settings.json")).unwrap_or_default())
}

/// The port in the file text: a number from 1024 to 65535, else the default (a broken file never stops the app).
pub fn parse_port(text: &str) -> u16 {
    serde_json::from_str::<serde_json::Value>(text)
        .ok()
        .and_then(|value| value.get("port").and_then(|port| port.as_u64()))
        .filter(|port| (1024..=65535).contains(port))
        .map(|port| port as u16)
        .unwrap_or(DEFAULT_PORT)
}

pub fn read_port(data: &Path) -> u16 {
    parse_port(&fs::read_to_string(data.join("settings.json")).unwrap_or_default())
}

/// The settings text with the port set, keeping the other keys (the caller writes it through the claimed folder's descriptor).
pub fn with_port(existing: &str, port: u16) -> String {
    let mut value = serde_json::from_str::<serde_json::Value>(existing).ok().filter(|value| value.is_object()).unwrap_or_else(|| serde_json::json!({}));
    value["port"] = serde_json::json!(port);
    serde_json::to_string_pretty(&value).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_port_is_a_valid_number_or_the_default() {
        assert_eq!(parse_port(r#"{"port": 8123}"#), 8123);
        assert_eq!(parse_port(r#"{"port": 80}"#), DEFAULT_PORT);
        assert_eq!(parse_port(r#"{"port": "8123"}"#), DEFAULT_PORT);
        assert_eq!(parse_port("not json"), DEFAULT_PORT);
        assert_eq!(parse_port(""), DEFAULT_PORT);
    }

    #[test]
    fn the_owner_id_is_valid_or_the_default() {
        assert_eq!(parse_owner(r#"{"owner_id": "chosen"}"#), "chosen");
        assert_eq!(parse_owner(r#"{"owner_id": "Chosen"}"#), DEFAULT_OWNER);
        assert_eq!(parse_owner(r#"{"owner_id": "-x"}"#), DEFAULT_OWNER);
        assert_eq!(parse_owner(r#"{"owner_id": "a"}"#), DEFAULT_OWNER);
        assert_eq!(parse_owner("{}"), DEFAULT_OWNER);
    }

    #[test]
    fn setting_the_port_keeps_the_other_keys() {
        let text = with_port(r#"{"port": 8091, "other": "kept"}"#, 8123);
        assert_eq!(parse_port(&text), 8123);
        assert!(text.contains("kept"));
        assert_eq!(parse_port(&with_port("not json", 8124)), 8124);
    }
}
