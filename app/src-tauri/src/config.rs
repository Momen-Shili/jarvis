//! config.toml is owned by the control center: the UI edits it through these
//! functions, and the same patch is sent live to the agent (`set_config`).
//! Secrets (API keys) never go into the file: they live in the OS keychain
//! (macOS Keychain / Windows Credential Manager) and reach the agent as env vars.

use serde_json::Value as Json;
use std::path::Path;
use toml::Value as Toml;

pub const KEYRING_SERVICE: &str = "com.jarvis.controlcenter";
pub const SECRETS: &[(&str, &str)] = &[("gemini_api_key", "GEMINI_API_KEY")];

pub fn read(path: &Path) -> Result<Json, String> {
    if !path.exists() {
        return Ok(Json::Object(Default::default()));
    }
    let text = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
    let t: Toml = text.parse::<toml::Table>().map(Toml::Table).map_err(|e| format!("{}: {e}", path.display()))?;
    serde_json::to_value(t).map_err(|e| e.to_string())
}

/// Deep-merge `patch` into `base` (objects merge, everything else replaces;
/// JSON null removes the key so the agent default applies again).
pub fn merge(base: &mut Json, patch: &Json) {
    match (base, patch) {
        (Json::Object(b), Json::Object(p)) => {
            for (k, v) in p {
                if v.is_null() {
                    b.remove(k);
                } else if let Some(existing) = b.get_mut(k) {
                    merge(existing, v);
                } else {
                    b.insert(k.clone(), v.clone());
                }
            }
        }
        (b, p) => *b = p.clone(),
    }
}

pub fn write(path: &Path, value: &Json) -> Result<(), String> {
    let t: Toml = serde_json::from_value(value.clone()).map_err(|e| format!("not representable in TOML: {e}"))?;
    let text = toml::to_string_pretty(&t).map_err(|e| e.to_string())?;
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    let tmp = path.with_extension("toml.tmp");
    std::fs::write(&tmp, format!("# Managed by the Jarvis control center.\n{text}")).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, path).map_err(|e| e.to_string())
}

pub fn update(path: &Path, patch: &Json) -> Result<Json, String> {
    let mut cur = read(path)?;
    merge(&mut cur, patch);
    write(path, &cur)?;
    Ok(cur)
}

fn entry(name: &str) -> Result<keyring::Entry, String> {
    keyring::Entry::new(KEYRING_SERVICE, name).map_err(|e| e.to_string())
}

pub fn set_secret(name: &str, value: &str) -> Result<(), String> {
    if !SECRETS.iter().any(|(n, _)| *n == name) {
        return Err(format!("unknown secret {name}"));
    }
    let e = entry(name)?;
    if value.is_empty() {
        match e.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(err) => Err(err.to_string()),
        }
    } else {
        e.set_password(value).map_err(|e| e.to_string())
    }
}

pub fn has_secret(name: &str) -> bool {
    entry(name).and_then(|e| e.get_password().map_err(|e| e.to_string())).is_ok()
}

/// (ENV_VAR, value) pairs for the agent process.
pub fn secret_env() -> Vec<(String, String)> {
    SECRETS
        .iter()
        .filter_map(|(name, env)| {
            entry(name).ok()?.get_password().ok().map(|v| (env.to_string(), v))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn merge_and_roundtrip() {
        let dir = std::env::temp_dir().join(format!("jarvis-cfg-test-{}", std::process::id()));
        let path = dir.join("config.toml");
        let _ = std::fs::remove_dir_all(&dir);
        update(&path, &json!({"brain": {"model": "qwen3-vl:4b", "num_ctx": 8192}, "safety": {"level": "normal"}})).unwrap();
        let v = update(&path, &json!({"brain": {"model": "gemma3:4b"}, "safety": null, "modules": {"shell": false}})).unwrap();
        assert_eq!(v["brain"]["model"], "gemma3:4b");
        assert_eq!(v["brain"]["num_ctx"], 8192);
        assert!(v.get("safety").is_none());
        let back = read(&path).unwrap();
        assert_eq!(back, v);
        assert!(std::fs::read_to_string(&path).unwrap().contains("[brain]"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn unknown_secret_rejected() {
        assert!(set_secret("nope", "x").is_err());
    }
}
