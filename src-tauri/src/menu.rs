//! 系统菜单与状态栏共用窗口操作。网页仅接收固定的界面事件。

use crate::{Destination, allowed};
use tauri::{
    App, AppHandle, Manager,
    menu::{MenuBuilder, MenuItem, SubmenuBuilder},
    tray::TrayIconBuilder,
};
use tauri_plugin_global_shortcut::ShortcutState;

/// 恢复系统隐藏、窗口隐藏和最小化三种状态。
pub fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        #[cfg(target_os = "macos")]
        let _ = app.show();
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// 将菜单动作限制在本次启动的桌面页面，启动页与错误页不执行脚本。
pub fn dispatch(app: &AppHandle, action: &str) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    match action {
        "show" => show(app),
        "hide" => {
            let _ = window.hide();
        }
        "quit" => app.exit(0),
        "new-chat" | "settings" | "search" => {
            show(app);
            let Ok(page) = window.url() else { return };
            let destination = app.state::<Destination>();
            let home = destination.lock().unwrap().clone();
            if home.is_some() && allowed(&page, home.as_ref()) {
                let _ = window.eval(format!(
                    "window.dispatchEvent(new Event('qrclaw:{action}'))"
                ));
            }
        }
        _ => {}
    }
}

/// 保留原生编辑快捷键，便于在网页输入框中撤销、复制和粘贴。
fn application_menu(app: &App) -> tauri::Result<()> {
    let settings = MenuItem::with_id(app, "settings", "设置…", true, Some("CmdOrCtrl+,"))?;
    let new_chat = MenuItem::with_id(app, "new-chat", "新建会话", true, Some("CmdOrCtrl+N"))?;
    let search = MenuItem::with_id(app, "search", "搜索", true, Some("CmdOrCtrl+K"))?;
    let application = SubmenuBuilder::new(app, "QRClaw")
        .about_with_text("关于 QRClaw", None)
        .separator()
        .item(&settings)
        .separator()
        .hide_with_text("隐藏 QRClaw")
        .hide_others_with_text("隐藏其他")
        .show_all_with_text("全部显示")
        .separator()
        .quit_with_text("退出 QRClaw")
        .build()?;
    let chat = SubmenuBuilder::new(app, "会话")
        .item(&new_chat)
        .item(&search)
        .build()?;
    let edit = SubmenuBuilder::new(app, "编辑")
        .undo_with_text("撤销")
        .redo_with_text("重做")
        .separator()
        .cut_with_text("剪切")
        .copy_with_text("拷贝")
        .paste_with_text("粘贴")
        .select_all_with_text("全选")
        .build()?;
    let window = SubmenuBuilder::with_id(app, tauri::menu::WINDOW_SUBMENU_ID, "窗口")
        .minimize_with_text("最小化")
        .maximize_with_text("缩放")
        .fullscreen_with_text("进入全屏幕")
        .separator()
        .text("show", "显示 QRClaw")
        .close_window_with_text("关闭窗口")
        .build()?;
    app.set_menu(
        MenuBuilder::new(app)
            .items(&[&application, &chat, &edit, &window])
            .build()?,
    )?;
    Ok(())
}

/// 创建常驻托盘，并在系统允许时注册全局唤起快捷键。
pub fn install(app: &App) -> tauri::Result<()> {
    application_menu(app)?;
    let menu = MenuBuilder::new(app)
        .text("show", "显示 QRClaw")
        .text("hide", "隐藏窗口")
        .separator()
        .text("quit", "退出 QRClaw")
        .build()?;
    TrayIconBuilder::new()
        .icon(app.default_window_icon().expect("缺少 QRClaw 图标").clone())
        .tooltip("QRClaw")
        .menu(&menu)
        .build(app)?;

    if install_shortcut(app).is_err() {
        eprintln!("全局唤起快捷键不可用，仍可通过托盘显示 QRClaw。");
    }
    Ok(())
}

/// 将可选快捷键单独注册，系统不允许注册或按键冲突都不影响应用启动。
fn install_shortcut(app: &App) -> Result<(), Box<dyn std::error::Error>> {
    let plugin = tauri_plugin_global_shortcut::Builder::new()
        .with_shortcut("CmdOrCtrl+Shift+Space")?
        .with_handler(|app, _, event| {
            if event.state == ShortcutState::Pressed {
                show(app);
            }
        })
        .build();
    app.handle().plugin(plugin)?;
    Ok(())
}
