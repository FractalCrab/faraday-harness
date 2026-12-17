#[tokio::main(flavor = "current_thread")]
async fn main() -> std::process::ExitCode {
    match faraday_harness::services::cli(false).await {
        Ok(t) => {
            println!("{t}");
            0.into()
        }
        Err(e) => {
            eprintln!("Error: {e}");
            1.into()
        }
    }
}
