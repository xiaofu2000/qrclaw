//! 串行管理桌面端独占的引擎。界面线程只发送启动、退出请求，不持有进程句柄。

use std::{
    io::{self, BufRead, BufReader, Read},
    process::{Child, Command, Stdio},
    sync::{
        Mutex,
        mpsc::{self, Receiver, Sender},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};
use tauri::{AppHandle, Manager, Url};

const START_TIMEOUT: Duration = Duration::from_secs(90);
const STOP_TIMEOUT: Duration = Duration::from_secs(8);
const START_POLL: Duration = Duration::from_millis(100);
const RUN_POLL: Duration = Duration::from_secs(1);

/// 错误只按类别通知界面，避免把引擎输出或本机路径带入页面。
pub enum Failure {
    Launch,
    Timeout,
    Exited,
}

/// 同一时间只处理一次启动。运行中重复提交启动请求会被忽略。
enum Request {
    Start,
    Quit,
}

/// 主窗口与后台进程管理线程之间的通信入口。
pub struct Engine {
    requests: Sender<Request>,
    worker: Mutex<Option<JoinHandle<()>>>,
}

impl Engine {
    /// 启动管理线程，等本地启动页加载完成后再运行引擎。
    pub fn new(app: AppHandle) -> Self {
        let (requests, receiver) = mpsc::channel();
        let worker = thread::spawn(move || {
            while let Ok(Request::Start) = receiver.recv() {
                match run(&app, &receiver) {
                    Ok(()) => break,
                    Err(error) => crate::navigate(&app, Err(error)),
                }
            }
        });
        Self {
            requests,
            worker: Mutex::new(Some(worker)),
        }
    }

    /// 首次加载和用户点击重试都走同一条启动路径。
    pub fn start(&self) {
        let _ = self.requests.send(Request::Start);
    }

    /// 在应用最终退出前等待引擎释放数据和端口。
    pub fn shutdown(&self) {
        let _ = self.requests.send(Request::Quit);
        if let Some(worker) = self.worker.lock().unwrap().take() {
            let _ = worker.join();
        }
    }
}

/// 开发环境使用项目虚拟环境，发行包只执行随包安装的引擎。
fn command(app: &AppHandle) -> Result<Command, Failure> {
    if cfg!(debug_assertions) {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap();
        let python = if cfg!(windows) {
            ".venv/Scripts/python.exe"
        } else {
            ".venv/bin/python"
        };
        let mut command = Command::new(root.join(python));
        command.current_dir(root).args(["-m", "qrclaw.desktop"]);
        return Ok(command);
    }

    let resources = app.path().resource_dir().map_err(|_| Failure::Launch)?;
    let binary = if cfg!(windows) {
        "qrclaw-engine.exe"
    } else {
        "qrclaw-engine"
    };
    let mut command = Command::new(resources.join("engine").join(binary));
    let home = app.path().home_dir().map_err(|_| Failure::Launch)?;
    command.current_dir(&home);
    #[cfg(target_os = "macos")]
    append_tool_paths(&mut command, &home);
    Ok(command)
}

/// Finder 启动时不读取终端的登录配置。只向子进程追加现有的工具目录。
#[cfg(target_os = "macos")]
fn append_tool_paths(command: &mut Command, home: &std::path::Path) {
    use std::env;
    let mut paths = env::var_os("PATH")
        .map(|path| env::split_paths(&path).collect::<Vec<_>>())
        .unwrap_or_default();
    for directory in [
        home.join(".local/bin"),
        "/opt/homebrew/bin".into(),
        "/usr/local/bin".into(),
    ] {
        if directory.is_dir() && !paths.contains(&directory) {
            paths.push(directory);
        }
    }
    if let Ok(path) = env::join_paths(paths) {
        command.env("PATH", path);
    }
}

/// 只接受精确回环地址和十进制端口，页面路径由壳决定。
fn ready_url(line: &str) -> Option<Url> {
    let port = line.strip_prefix("QRCLAW_READY http://127.0.0.1:")?;
    if !port.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let port = port.parse::<std::num::NonZeroU16>().ok()?;
    Url::parse(&format!("http://127.0.0.1:{port}/?desktop=1")).ok()
}

/// 持续消费标准输出。只解析第一条有效就绪消息，其余日志直接丢弃。
fn spawn(mut command: Command) -> io::Result<(Child, Receiver<Url>)> {
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let stdout = child.stdout.take().unwrap();
    let (sender, ready) = mpsc::channel();
    thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        for line in reader.by_ref().split(b'\n').map_while(Result::ok) {
            let Ok(line) = std::str::from_utf8(&line) else {
                continue;
            };
            if let Some(url) = ready_url(line.trim_end_matches('\r')) {
                let _ = sender.send(url);
                break;
            }
        }
        let _ = io::copy(&mut reader, &mut io::sink());
    });
    Ok((child, ready))
}

/// 监控当前子进程直至退出。超时和正常退出均先关闭标准输入。
fn run(app: &AppHandle, requests: &Receiver<Request>) -> Result<(), Failure> {
    let (mut child, ready) = spawn(command(app)?).map_err(|_| Failure::Launch)?;
    let started = Instant::now();
    let mut loading = true;
    loop {
        let poll = if loading { START_POLL } else { RUN_POLL };
        match requests.recv_timeout(poll) {
            Ok(Request::Quit) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                stop(&mut child, STOP_TIMEOUT);
                return Ok(());
            }
            _ => {}
        }
        match child.try_wait() {
            Ok(Some(_)) => return Err(Failure::Exited),
            Err(_) => {
                stop(&mut child, STOP_TIMEOUT);
                return Err(Failure::Exited);
            }
            Ok(None) => {}
        }
        if loading {
            if let Ok(url) = ready.try_recv() {
                loading = false;
                crate::navigate(app, Ok(url));
            } else if started.elapsed() >= START_TIMEOUT {
                stop(&mut child, STOP_TIMEOUT);
                return Err(Failure::Timeout);
            }
        }
    }
}

/// EOF 让引擎自行清理。超过宽限期时只终止本次创建的进程组。
fn stop(child: &mut Child, timeout: Duration) {
    drop(child.stdin.take());
    let start = Instant::now();
    loop {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        if start.elapsed() >= timeout {
            eprintln!("引擎未按时退出，正在结束本次启动的进程。");
            #[cfg(unix)]
            // SAFETY: 子进程创建时单独成组，尚未回收，其 PID 就是进程组 ID。
            unsafe {
                libc::killpg(child.id() as libc::pid_t, libc::SIGKILL);
            }
            let _ = child.kill();
            let _ = child.wait();
            return;
        }
        thread::sleep(Duration::from_millis(50));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ready_requires_exact_loopback_and_nonzero_port() {
        assert_eq!(
            ready_url("QRCLAW_READY http://127.0.0.1:41021")
                .unwrap()
                .as_str(),
            "http://127.0.0.1:41021/?desktop=1"
        );
        for invalid in [
            "QRCLAW_READY http://localhost:9000",
            "QRCLAW_READY http://127.0.0.1:0",
            "QRCLAW_READY http://127.0.0.1:65536",
            "QRCLAW_READY http://127.0.0.1:9000/path",
            "QRCLAW_READY http://127.0.0.1:9000@example.com",
            "日志 QRCLAW_READY http://127.0.0.1:9000",
        ] {
            assert!(ready_url(invalid).is_none());
        }
    }

    #[cfg(unix)]
    #[test]
    fn stdout_is_drained_and_stdin_eof_exits_gracefully() {
        let mut command = Command::new("/bin/sh");
        command.arg("-c").arg("echo '正在启动'; printf 'QRCLAW_READY http://127.0.0.1:41021\\r\\n'; dd if=/dev/zero bs=65536 count=8; cat >/dev/null");
        let (mut child, ready) = spawn(command).unwrap();
        let url = ready.recv_timeout(Duration::from_secs(3)).unwrap();
        assert_eq!(url.port(), Some(41021));
        assert!(child.try_wait().unwrap().is_none());
        stop(&mut child, Duration::from_secs(3));
        assert!(child.wait().unwrap().success());
    }

    #[cfg(unix)]
    #[test]
    fn unresponsive_engine_is_reaped_after_deadline() {
        let mut command = Command::new("/bin/sleep");
        command.arg("30");
        let (mut child, _) = spawn(command).unwrap();
        stop(&mut child, Duration::from_millis(50));
        assert!(!child.wait().unwrap().success());
    }
}
