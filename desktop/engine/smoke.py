"""对已打包的独立引擎执行与源码一致的端到端验收。"""

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    """默认检查 dist 产物，也可传入安装包中引擎的完整路径。"""
    name = "qrclaw-engine.exe" if os.name == "nt" else "qrclaw-engine"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", nargs="?", type=Path, default=ROOT / "dist" / "engine" / name)
    binary = parser.parse_args().engine.resolve()
    if not binary.is_file():
        parser.error(f"找不到引擎文件 {binary}")

    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--durations=5", "qrclaw/tests/test_desktop.py"],
        cwd=ROOT,
        env={**os.environ, "QRCLAW_TEST_ENGINE": str(binary)},
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
