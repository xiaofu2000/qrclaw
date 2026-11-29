"""
pytest 配置文件

提供测试 fixtures 和通用配置。
"""
import os
import tempfile

import pytest
from pathlib import Path

# 本机数据隔离在仓库根目录的 conftest.py 中完成（数据目录指向 qrclaw-test-home-* 临时目录）。
# 没加载到它时（例如用 -c 或 --confcutdir 指到别处）直接报错，不让测试读写本机 ~/.qrclaw。
if not Path(os.environ.get("QRCLAW_HOME", "")).name.startswith("qrclaw-test-home-"):
    raise RuntimeError("没有加载仓库根目录的 conftest.py，测试会读写本机 ~/.qrclaw；请用仓库默认的 pytest 配置运行")


@pytest.fixture
def temp_dir():
    """临时目录 fixture，测试结束后自动清理"""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def temp_file(temp_dir):
    """临时文件 fixture"""
    file_path = temp_dir / "test.txt"
    file_path.write_text("hello world", encoding="utf-8")
    return file_path


@pytest.fixture(autouse=True)
def disable_auto_title(monkeypatch):
    """自动标题会在后台调用模型；测试默认关闭，相关测试直接调用生成函数并注入假模型。"""
    monkeypatch.setenv("QRCLAW_AUTO_TITLE", "0")
