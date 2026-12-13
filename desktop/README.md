# QRClaw 桌面客户端

桌面客户端使用 Tauri 2 管理窗口、托盘和引擎进程。React 视图复用 WebUI 的会话、附件和消息流逻辑。客户端与 WebUI、命令行均使用同一套 Python Agent、配置和会话文件。

## 在 Mac 上使用

1. 打开 DMG，把 QRClaw 拖进「应用程序」，启动 QRClaw。
2. 第一次使用时打开设置，填写服务商提供的模型名称、API Key 和需要的接口地址。已有 QRClaw 配置会直接沿用。
3. 按 ⌘N 新建对话，⌘K 搜索记录，⌘, 打开设置。Enter 发送，Shift+Enter 换行。
4. 点窗口左上角关闭按钮可隐藏窗口，后台任务仍会运行。通过 Dock 或菜单栏图标重新打开，也可以按 ⌘⇧空格唤起（若系统中该快捷键未被占用）。按 ⌘Q 退出客户端及它启动的引擎。

本地开发包包含 Python 引擎和前端资源。运行时无需另外安装 Python、Node.js 或 Rust。外部 MCP 服务依赖的命令和 Docker 沙箱仍需单独配置。桌面端使用既有的工具执行策略，请只在可信任务和工作空间使用。

- 默认数据目录为 `~/.qrclaw`，可用 `QRCLAW_HOME` 为独立测试指定临时目录。
- 「项目」是桌面端的本地会话分组，按工作空间区分。删除项目保留会话。项目名称和会话 ID 存在当前 WebView 的本地存储里。
- 启动时优先监听 `127.0.0.1:19746`，端口已占用时选用其他空闲端口。桌面端访问 `/?desktop=1`，同一地址的 `/` 仍是原版 WebUI。不同端口的本地界面偏好独立。
- 独立 WebUI 仍可执行 `uv run qrclaw serve`，CLI 使用 `uv run qrclaw`。多个进程共用同一个数据目录时，请避免同时操作同一会话或重复运行定时任务。

## 从源码构建 macOS 本地体验包

在仓库根目录执行以下命令。构建机需要 Xcode 命令行工具、Rust、Node.js、npm 和 uv。

```bash
uv sync --frozen --extra dev --python 3.11
uv pip install --python .venv/bin/python -r desktop/engine/requirements.txt
npm --prefix web ci --registry=https://registry.npmjs.org/ --replace-registry-host=always
.venv/bin/python desktop/build_macos.py
```

脚本按顺序构建前端、引擎和 Rust 宿主，生成 `dist/QRClaw.app` 和当前机器架构的 DMG。传入 `--app-only` 可跳过镜像。重建前先退出上一次运行的开发包。产物使用本地临时签名，未做 Apple Developer ID 签名或公证。

调试界面时可用 `./start_ui.sh` 启动开发服务器，在 Vite 提供的本地地址后加 `/?desktop=1`。调试原生窗口时先执行 `npm --prefix web run build`，然后执行 `cargo run --manifest-path src-tauri/Cargo.toml`，它会使用仓库内的 Python 虚拟环境。

## 验证

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m evals --mode offline --fail-under 0.95
npm --prefix web run lint
npm --prefix web test
cargo test --locked --manifest-path src-tauri/Cargo.toml
.venv/bin/python desktop/engine/smoke.py dist/QRClaw.app/Contents/Resources/engine/qrclaw-engine
```

桌面宿主通过子进程标准输出读取 `QRCLAW_READY http://127.0.0.1:端口`，标准输入管道关闭表示请求退出。桌面开发与发行模式共用这份协议。Windows 端沿用 Rust 宿主、React 页面和 Python 入口，安装包与系统集成需在 Windows 环境构建和验证。
