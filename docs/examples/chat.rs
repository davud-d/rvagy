use reqwest::blocking::Client;
use serde_json::{json, Value};
use std::{env, error::Error};

fn main() -> Result<(), Box<dyn Error>> {
    let model = env::var("RVAGY_MODEL").unwrap_or_else(|_| "claude-opus-5-5".into());
    let mut request = Client::new()
        .post("http://127.0.0.1:8787/v1/chat/completions")
        .json(&json!({"model": model, "messages": [{"role": "user", "content": "Say hello."}]}));
    if let Ok(key) = env::var("RVAGY_KEY") {
        request = request.bearer_auth(key);
    }
    let reply: Value = request.send()?.error_for_status()?.json()?;
    println!("{}", reply["choices"][0]["message"]["content"].as_str().ok_or("missing reply text")?);
    Ok(())
}
