"""在本地组装并验证 QRClaw.app，可同时生成拖放安装的 DMG。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "src-tauri"
DIST = ROOT / "dist"


def run(*command: str | Path) -> None:
    """使用仓库根目录作为工作目录，任一步失败都不发布半成品。"""
    subprocess.run(command, cwd=ROOT, check=True)


def build_components() -> None:
    """先生成两个界面共用的静态资源，再将它们和引擎一起打进应用。"""
    print("构建 WebUI 和桌面聊天界面…", flush=True)
    run("npm", "--prefix", "web", "run", "build")
    print("打包独立 Python 引擎…", flush=True)
    run(ROOT / ".venv/bin/python", ROOT / "desktop/engine/build.py")
    print("构建原生窗口和菜单…", flush=True)
    run("cargo", "build", "--release", "--locked", "--manifest-path", NATIVE / "Cargo.toml")


def assemble(app: Path, config: dict) -> None:
    """保留 Python 框架的相对符号链接，使应用移动后仍能独立运行。"""
    contents = app / "Contents"
    resources = contents / "Resources"
    executables = contents / "MacOS"
    executables.mkdir(parents=True)
    resources.mkdir()
    target = Path(os.environ.get("CARGO_TARGET_DIR", NATIVE / "target"))
    shutil.copy2(target / "release/qrclaw-desktop", executables / "QRClaw")
    shutil.copy2(NATIVE / "icons/icon.icns", resources / "QRClaw.icns")
    shutil.copytree(DIST / "engine", resources / "engine", symlinks=True)
    if not os.access(resources / "engine/qrclaw-engine", os.X_OK):
        raise RuntimeError("引擎可执行文件缺失，请重新构建。")
    info = {
        "CFBundlePackageType": "APPL",
        "CFBundleIdentifier": config["identifier"],
        "CFBundleName": config["productName"],
        "CFBundleDisplayName": config["productName"],
        "CFBundleExecutable": "QRClaw",
        "CFBundleIconFile": "QRClaw.icns",
        "CFBundleShortVersionString": config["version"],
        "CFBundleVersion": config["version"],
        "CFBundleDevelopmentRegion": "zh_CN",
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    }
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump(info, stream)
    run("plutil", "-lint", contents / "Info.plist")
    # 本地开发包使用临时签名，不使用开发者账号，也不提交给公证服务。
    run("codesign", "--force", "--sign", "-", "--timestamp=none", app)
    run("codesign", "--verify", "--deep", "--strict", app)


def publish(dmg: bool) -> None:
    """在同一个文件系统里完成签名和镜像验证，成功后再替换上次的本地构建。"""
    config = json.loads((NATIVE / "tauri.conf.json").read_text(encoding="utf-8"))
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DIST, prefix="mac-") as stage:
        temp = Path(stage)
        image_root = temp / "image"
        app = image_root / "QRClaw.app"
        assemble(app, config)
        output = DIST / app.name
        if dmg:
            (image_root / "Applications").symlink_to("/Applications")
            image = temp / f"QRClaw-{config['version']}-{platform.machine()}.dmg"
            # 生成只读分发镜像时关闭索引，避免临时卷在复制完毕后仍被占用。
            run("hdiutil", "create", "-volname", "QRClaw", "-fs", "HFS+", "-nospotlight", "-format", "UDZO",
                "-srcfolder", image_root, image)
            run("hdiutil", "verify", "-quiet", image)
            image.replace(DIST / image.name)
            print("安装镜像已就绪", DIST / image.name)
        if output.exists():
            output.rename(temp / "previous.app")
        app.rename(output)
        print("应用已就绪", output)


def main() -> None:
    """执行 macOS 本地构建。依赖安装步骤见桌面开发说明。"""
    if sys.platform != "darwin":
        raise SystemExit("请在 macOS 上构建 Mac 客户端。")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-only", action="store_true", help="只构建应用，不生成 DMG")
    args = parser.parse_args()
    build_components()
    publish(dmg=not args.app_only)


if __name__ == "__main__":
    main()
