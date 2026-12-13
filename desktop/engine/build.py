"""在项目虚拟环境中运行，生成包含 Python 运行时和 WebUI 的独立引擎。"""

from pathlib import Path
import os
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    """将构建期导入隔离到临时数据目录，仅更新 dist/engine。"""
    build = ROOT / "build" / "engine"
    build.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as home:
        subprocess.run(
            [
                sys.executable, "-m", "PyInstaller", "--noconfirm",
                "--workpath", str(build), "--distpath", str(ROOT / "dist"),
                "desktop/engine/engine.spec",
            ],
            check=True,
            cwd=ROOT,
            env={
                **os.environ,
                "QRCLAW_HOME": home,
                "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                "LITELLM_LOCAL_BLOG_POSTS": "True",
                "LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS": "True",
            },
        )
    print("桌面引擎已生成到 dist/engine")


if __name__ == "__main__":
    main()
