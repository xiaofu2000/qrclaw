# -*- mode: python ; coding: utf-8 -*-
"""将服务端和 CLI 共用的本地引擎打包为目录，避免每次启动都解压运行时。"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH).parents[1]
static = root / "qrclaw" / "server" / "static"
if not (static / "index.html").is_file():
    raise FileNotFoundError("未找到 WebUI，请先构建前端")

# 只带入应用的静态目录，避免将开发机的配置、会话和日志打进安装包。
datas = [(str(static), "qrclaw/server/static")]
# LiteLLM 的代理管理站点与本地模型适配器无关。
datas += collect_data_files("litellm", excludes=["proxy/_experimental/out/**", "proxy/swagger/**"])
for package in ("fastmcp", "instructor", "mcp"):
    datas += collect_data_files(package)
for package in ("litellm", "instructor", "openai", "mcp", "tiktoken", "google-genai"):
    datas += copy_metadata(package)

# 延迟加载的模型适配器、搜索引擎和分词器无法只靠静态导入推断。
hiddenimports = ["qrclaw.cli", "google.genai", "tiktoken_ext.openai_public"]
for package in ("qrclaw.web_search.providers", "qrclaw.providers", "instructor", "litellm.llms"):
    hiddenimports += collect_submodules(package)

analysis = Analysis(
    [str(root / "qrclaw" / "desktop.py")],
    pathex=[str(root)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "qrclaw.tests"],
)
# Google 客户端自带约 90 MB 的服务描述。搜索工具只用 Custom Search。
google_docs = "googleapiclient/discovery_cache/documents/"
analysis.datas = [
    item for item in analysis.datas
    if not Path(item[0]).as_posix().startswith(google_docs)
    or Path(item[0]).name == "customsearch.v1.json"
]
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="qrclaw-engine", console=True)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="engine")
