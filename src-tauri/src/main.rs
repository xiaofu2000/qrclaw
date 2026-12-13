#![cfg_attr(all(not(debug_assertions), windows), windows_subsystem = "windows")]

mod engine;
mod menu;

use engine::{Engine, Failure};
use std::sync::{Arc, Mutex};
use tauri::{
    AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent,
    webview::{NewWindowResponse, PageLoadEvent},
};

/// 只信任本次引擎报告的页面地址。启动或失败时，窗口仅展示内嵌静态页。
type Destination = Arc<Mutex<Option<Url>>>;

#[cfg(windows)]
const BOOT: &str = "http://tauri.localhost/";
#[cfg(not(windows))]
const BOOT: &str = "tauri://localhost/";

/// 主窗口仅加载桌面入口，允许页面用片段标识当前视图。
fn allowed(url: &Url, destination: Option<&Url>) -> bool {
    let mut page = url.clone();
    page.set_fragment(None);
    match destination {
        Some(home) => &page == home,
        None => page.as_str() == BOOT || page.as_str() == format!("{BOOT}error.html"),
    }
}

/// 外部链接交由系统打开，阻止其他本地端口、文件和自定义协议跳转。
fn external(url: &Url) -> bool {
    matches!(url.scheme(), "https" | "http")
        && url.username().is_empty()
        && url.password().is_none()
        && !matches!(
            url.host_str(),
            None | Some("localhost" | "tauri.localhost" | "[::1]")
        )
        && !url.host_str().unwrap_or_default().starts_with("127.")
}

/// 新窗口请求不创建第二个 WebView，也不向外部页面提供原生能力。
fn open_browser(url: &Url) {
    if external(url) && open::that_detached(url.as_str()).is_err() {
        eprintln!("无法用系统浏览器打开链接。");
    }
}

/// 只为主窗口的标题区域开放拖动和双击缩放。引擎使用动态端口，不能预填固定地址。
#[cfg(target_os = "macos")]
fn title_bar_access() -> tauri::ipc::CapabilityBuilder {
    tauri::ipc::CapabilityBuilder::new("macos-title-bar")
        .window("main")
        .permission("core:window:allow-start-dragging")
        .permission("core:window:allow-internal-toggle-maximize")
}

/// 在主线程同步更新导航许可和目标页面，不让引擎线程等待窗口事件。
fn navigate(app: &AppHandle, result: Result<Url, Failure>) {
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        let Some(window) = handle.get_webview_window("main") else {
            return;
        };
        let destination = handle.state::<Destination>();
        let page = match result {
            Ok(url) => {
                #[cfg(target_os = "macos")]
                if let Err(error) = handle.add_capability(
                    title_bar_access()
                        .local(false)
                        .remote(url.origin().ascii_serialization()),
                ) {
                    eprintln!("无法启用窗口拖动和缩放：{error}");
                }
                *destination.lock().unwrap() = Some(url.clone());
                url
            }
            Err(error) => {
                *destination.lock().unwrap() = None;
                let reason = match error {
                    Failure::Launch => "launch",
                    Failure::Timeout => "timeout",
                    Failure::Exited => "exited",
                };
                Url::parse(&format!("{BOOT}error.html#{reason}")).unwrap()
            }
        };
        if window.navigate(page).is_err() {
            eprintln!("无法载入 QRClaw 页面，请重新打开应用。");
        }
    });
}

/// macOS 将系统窗口按钮叠在应用顶栏，其他平台仍使用系统标题栏。
fn setup(app: &mut tauri::App) -> Result<(), Box<dyn std::error::Error>> {
    let destination = Destination::default();
    app.manage(destination.clone());
    app.manage(Engine::new(app.handle().clone()));
    let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()));
    #[cfg(target_os = "macos")]
    let window = {
        app.add_capability(title_bar_access())?;
        window
            .title_bar_style(tauri::TitleBarStyle::Overlay)
            .hidden_title(true)
            .traffic_light_position(tauri::LogicalPosition::new(17., 28.))
            .initialization_script("window.__QRCLAW_MAC_TITLEBAR__ = true;")
    };
    window
        .title("QRClaw")
        .inner_size(1200., 800.)
        .min_inner_size(840., 560.)
        .center()
        .on_navigation(move |url| {
            if allowed(url, destination.lock().unwrap().as_ref()) {
                return true;
            }
            open_browser(url);
            false
        })
        .on_new_window(|url, _| {
            open_browser(&url);
            NewWindowResponse::Deny
        })
        .on_page_load(|window, page| {
            if page.event() == PageLoadEvent::Finished && page.url().as_str() == BOOT {
                window.state::<Engine>().start();
            }
        })
        .build()?;
    menu::install(app)?;
    Ok(())
}

/// 重复启动只唤起已有窗口。关闭窗口时保留引擎，真正退出时等待引擎结束。
fn main() {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            menu::show(app)
        }))
        .setup(setup)
        .on_menu_event(|app, event| menu::dispatch(app, event.id().as_ref()))
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        });
    let app = builder
        .build(tauri::generate_context!())
        .expect("无法初始化 QRClaw 桌面应用");
    app.run(|app, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => menu::show(app),
        RunEvent::Exit => app.state::<Engine>().shutdown(),
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn navigation_is_scoped_to_the_running_engine() {
        let home = Url::parse("http://127.0.0.1:31000/?desktop=1").unwrap();
        let boot = Url::parse(BOOT).unwrap();
        assert!(allowed(&boot, None));
        assert!(!allowed(&home, None));
        assert!(!allowed(&boot, Some(&home)));
        assert!(allowed(&home.join("#chat").unwrap(), Some(&home)));
        for target in [
            "http://127.0.0.1:31001/?desktop=1",
            "/api",
            "https://example.org/",
        ] {
            assert!(!allowed(&home.join(target).unwrap(), Some(&home)));
        }
    }

    #[test]
    fn only_external_web_links_can_open_the_browser() {
        assert!(external(&Url::parse("https://example.org/help").unwrap()));
        for target in [
            "javascript:alert(1)",
            "file:///tmp/example",
            "http://127.0.0.1:4444/",
            "http://[::1]/",
            BOOT,
        ] {
            assert!(!external(&Url::parse(target).unwrap()));
        }
    }
}
