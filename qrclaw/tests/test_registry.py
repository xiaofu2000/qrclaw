"""
工具注册模块测试

测试覆盖：
- 工具注册装饰器
- Schema 生成
- 参数校验
- 工具执行
"""
import pytest
import json
from pydantic import BaseModel, Field
from qrclaw.tools.registry import (
    register,
    execute,
    get_schemas,
    need_confirm,
    _tools,
)


@pytest.fixture(autouse=True)
def restore_registry():
    """这些测试会清空全局工具表；结束后恢复，避免影响之后运行的其他测试。"""
    saved = dict(_tools)
    yield
    _tools.clear()
    _tools.update(saved)


# 测试用的参数模型
class TestArgs(BaseModel):
    text: str = Field(description="测试文本")
    count: int = Field(default=1, description="重复次数")


class TestTool:
    """测试工具管理"""

    def setup_method(self):
        """每个测试前清空工具注册表"""
        _tools.clear()

    def test_register_tool(self):
        """测试注册工具"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text * count
        
        # 验证注册成功
        assert "test_tool" in _tools
        assert _tools["test_tool"]["fn"] == test_tool
        assert _tools["test_tool"]["confirm"] is False

    def test_register_tool_with_confirm(self):
        """测试注册需要确认的工具"""
        @register(description="高风险工具", args_model=TestArgs, confirm=True)
        def dangerous_tool(text: str, count: int = 1) -> str:
            return text * count
        
        assert need_confirm("dangerous_tool") is True

    def test_need_confirm_default(self):
        """测试默认不需要确认"""
        @register(description="测试工具", args_model=TestArgs)
        def normal_tool(text: str, count: int = 1) -> str:
            return text * count
        
        assert need_confirm("normal_tool") is False

    def test_need_confirm_nonexistent(self):
        """测试不存在的工具不需要确认"""
        assert need_confirm("nonexistent_tool") is False


class TestSchema:
    """测试 Schema 生成"""

    def setup_method(self):
        """每个测试前清空工具注册表"""
        _tools.clear()

    def test_get_schemas(self):
        """测试获取所有工具 schema"""
        @register(description="工具1", args_model=TestArgs)
        def tool1(text: str, count: int = 1) -> str:
            return text
        
        @register(description="工具2", args_model=TestArgs)
        def tool2(text: str, count: int = 1) -> str:
            return text
        
        schemas = get_schemas()
        
        assert len(schemas) == 2
        assert any(s["function"]["name"] == "tool1" for s in schemas)
        assert any(s["function"]["name"] == "tool2" for s in schemas)

    def test_schema_structure(self):
        """测试 schema 结构"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text
        
        schema = _tools["test_tool"]["schema"]
        
        assert schema["type"] == "function"
        assert schema["function"]["name"] == "test_tool"
        assert schema["function"]["description"] == "测试工具"
        assert "parameters" in schema["function"]
        assert "properties" in schema["function"]["parameters"]
        assert "text" in schema["function"]["parameters"]["properties"]
        assert "count" in schema["function"]["parameters"]["properties"]

    def test_schema_required_fields(self):
        """测试 required 字段"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text
        
        schema = _tools["test_tool"]["schema"]
        params = schema["function"]["parameters"]
        
        # text 是必填，count 有默认值
        assert "text" in params.get("required", [])
        assert "count" not in params.get("required", [])


class NoArgs(BaseModel):
    """无参数工具的模型"""
    pass


class TestExecution:
    """测试工具执行"""

    def setup_method(self):
        """每个测试前清空工具注册表"""
        _tools.clear()

    def test_execute_tool_success(self):
        """测试成功执行工具"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text * count
        
        result = execute("test_tool", json.dumps({"text": "hello", "count": 3}))
        
        assert result == "hellohellohello"

    def test_execute_tool_default_args(self):
        """测试使用默认参数执行"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text * count
        
        result = execute("test_tool", json.dumps({"text": "hi"}))
        
        assert result == "hi"  # count 使用默认值 1

    def test_execute_tool_invalid_json(self):
        """测试无效 JSON 参数"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text
        
        result = execute("test_tool", "not a json")
        
        assert "错误" in result
        assert "JSON" in result

    def test_execute_tool_missing_required(self):
        """测试缺少必填参数"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text
        
        result = execute("test_tool", json.dumps({}))
        
        assert "错误" in result or "校验失败" in result

    def test_execute_tool_wrong_type(self):
        """测试参数类型错误"""
        @register(description="测试工具", args_model=TestArgs)
        def test_tool(text: str, count: int = 1) -> str:
            return text * count
        
        result = execute("test_tool", json.dumps({"text": "hi", "count": "not a number"}))
        
        assert "错误" in result or "校验失败" in result

    def test_execute_nonexistent_tool(self):
        """测试执行不存在的工具"""
        result = execute("nonexistent", json.dumps({}))
        
        assert "错误" in result
        assert "找不到工具" in result

    def test_execute_no_args_tool(self):
        """测试无参数工具"""
        @register(description="无参数工具", args_model=NoArgs)
        def no_args_tool() -> str:
            return "success"
        
        result = execute("no_args_tool", json.dumps({}))
        
        assert result == "success"

    def test_execute_tool_exception(self):
        """测试工具执行异常"""
        @register(description="会报错的工具", args_model=TestArgs)
        def error_tool(text: str, count: int = 1) -> str:
            raise ValueError("故意报错")
        
        result = execute("error_tool", json.dumps({"text": "test"}))
        
        # 应该捕获异常并返回错误信息
        assert "错误" in result or "校验失败" in result

def test_lint_wiki_tool_matches_web_lint(tmp_path, monkeypatch):
    """lint_wiki 工具与 Web 的 Wiki 检查接口都走记忆层 lint_report：两边输出一致，且报告覆盖断链、元数据、来源和语义冲突。"""
    from unittest.mock import MagicMock
    from qrclaw.memory.wiki import WikiMemory
    from qrclaw.server.wiki_service import WikiService
    from qrclaw.tools import wiki_tools

    wiki = WikiMemory.for_workspace(tmp_path / "memory")
    monkeypatch.setattr(wiki.repair_worker, "resume", lambda: None)
    try:
        wiki.save_page("关联页", "配置约束")
        wiki.save_page("主页面", "[[关联页#章节|别名]] 内容 [[不存在的页面]]")
        (wiki.pages_dir / "坏页面.md").write_text("---\nstatus: 无效\n---\n正文", encoding="utf-8")
        monkeypatch.setattr(wiki_tools, "_get_wiki_memory", lambda: wiki)
        llm = MagicMock()
        llm.structured.side_effect = lambda **kw: kw["response_model"](
            issues=[{"page_name": "主页面", "detail": "疑似冲突"}, {"page_name": "编造页面", "detail": "无依据"}])
        monkeypatch.setattr("qrclaw.llm_service.get_llm_service", lambda: llm)
        for semantic in (False, True):
            expected = WikiService(wiki.memory_dir).lint(semantic)
            assert json.loads(wiki_tools.lint_wiki(semantic)) == expected
            assert json.loads(execute("lint_wiki", json.dumps({"semantic": semantic}))) == expected
        assert {i["issue_type"] for i in expected["issues"]} >= {"broken_link", "metadata", "source", "contradiction"}
        assert llm.structured.call_count == 3
    finally:
        wiki.repair_worker.close()


def test_agent_whitelists_only_name_registered_tools():
    """白名单里的名字都必须是真实注册的工具，写错名字会让对应 Agent 悄悄拿不到工具。"""
    import qrclaw.tools  # noqa: F401  触发全部内置工具注册
    from qrclaw.tools.registry import _AGENT_TOOL_WHITELIST, AgentType

    for agent_type, names in _AGENT_TOOL_WHITELIST.items():
        missing = [name for name in names or [] if name not in _tools]
        assert not missing, f"{agent_type} 白名单含未注册的工具: {missing}"
    sub_tools = {schema["function"]["name"] for schema in get_schemas(AgentType.SUB)}
    assert {"patch", "web_extract"} <= sub_tools
