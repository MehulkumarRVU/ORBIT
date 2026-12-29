#[tauri::command]
fn orbit_runtime_info() -> &'static str {
    "ORBIT Tauri 2 Desktop Shell — least-privilege mode"
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![orbit_runtime_info])
        .run(tauri::generate_context!())
        .expect("error while running ORBIT desktop application");
}
