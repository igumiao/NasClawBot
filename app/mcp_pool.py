"""MCP 连接池单例 — 进程级生命周期管理。

管理 filesystem MCP server 的启动与关闭，允许 Agent 在指定目录内
进行文件操作（读、写、创建目录、移动/重命名等）。

配置方式（按优先级）:
1. 进程环境变量 MCP_FS_ALLOWED_DIRS（逗号分隔多个目录）
2. .env 文件中 MCP_FS_ALLOWED_DIRS
3. 都未设置时默认使用项目内的 test-media/ 测试目录
4. 设置 MCP_FS_ENABLED=false 完全禁用 MCP（同样支持 .env）

Docker 部署示例:
    容器内路径统一为 /影视，通过 volume 映射到 NAS:
      docker run -v /vol1/1000/影视:/影视 ...
    .env 配置:
      MCP_FS_ALLOWED_DIRS=/影视
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from hello_agents.tools.mcp.client import McpConnection, McpPool, McpServerConfig

from app.config import get_settings

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# MCP filesystem server 版本唯一来源：仓库根目录的 mcp-server-version.txt。
# Dockerfile 构建期与这里读取同一个文件，避免两处版本各自漂移。
# 2.x 系列声明 engines.node >= 24，镜像必须自带 Node 24（见 Dockerfile）；
# 不要用 latest，否则 npx 会在容器启动时抓到与 Node 版本不兼容的 server。
MCP_FS_SERVER_NAME = "@modelcontextprotocol/server-filesystem"
MCP_FS_SERVER_VERSION_FILE = PROJECT_ROOT / "mcp-server-version.txt"
MCP_FS_SERVER_BINARY = "mcp-server-filesystem"


def _mcp_server_package() -> str:
    """Resolve the pinned MCP server package spec from mcp-server-version.txt."""
    try:
        version = MCP_FS_SERVER_VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        version = ""
    if not version:
        version = "2.4.3"
        logger.warning(
            "MCP server version file missing or empty (%s); falling back to %s",
            MCP_FS_SERVER_VERSION_FILE,
            version,
        )
    return f"{MCP_FS_SERVER_NAME}@{version}"


MCP_FS_PACKAGE = _mcp_server_package()

_mcp_pool: McpPool | None = None


def _parse_allowed_dirs() -> list[str]:
    """解析允许访问的目录列表（进程环境 > .env > test-media/）。"""
    env_value = get_settings().mcp_fs_allowed_dirs
    if env_value.strip():
        return [d.strip() for d in env_value.split(",") if d.strip()]
    # 开发环境默认值
    return [str(PROJECT_ROOT / "test-media")]


def get_mcp_pool() -> McpPool | None:
    """返回已初始化的 McpPool，未初始化时返回 None。"""
    return _mcp_pool


async def init_mcp_pool() -> McpPool | None:
    """启动 MCP server 连接。

    当前接入 filesystem MCP server，允许 Agent 在指定目录内
    执行文件操作（read_text_file、write_file、edit_file、create_directory、
    list_directory、move_file、search_files、get_file_info 等）。

    通过 MCP_FS_ENABLED 控制开关（进程环境 > .env > 默认 true）。
    """
    global _mcp_pool

    if not get_settings().mcp_fs_enabled:
        logger.info("MCP filesystem disabled via MCP_FS_ENABLED")
        return None

    allowed_dirs = _parse_allowed_dirs()
    logger.info("MCP filesystem server: %s", MCP_FS_PACKAGE)
    logger.info("MCP filesystem allowed dirs: %s", allowed_dirs)

    # 镜像内已预装 server（见 Dockerfile），优先直接用二进制，运行时无需访问 npm registry；
    # 本地开发未安装时回退到 npx，并锁定版本，防止 latest 再次引入更高的 Node 要求。
    if shutil.which(MCP_FS_SERVER_BINARY):
        config = McpServerConfig(
            name="filesystem",
            command=MCP_FS_SERVER_BINARY,
            args=allowed_dirs,
        )
        logger.info("MCP filesystem using preinstalled binary: %s", MCP_FS_SERVER_BINARY)
    else:
        config = McpServerConfig(
            name="filesystem",
            command="npx",
            args=["-y", MCP_FS_PACKAGE] + allowed_dirs,
        )

    _mcp_pool = McpPool([McpConnection(config)])
    results = await _mcp_pool.start_all()

    if results.get("filesystem"):
        tools = _mcp_pool.get_tools("filesystem")
        logger.info(
            "MCP filesystem connected — %d tools exposed by server: %s",
            len(tools),
            [t.name for _, t in tools],
        )
    else:
        logger.warning("MCP filesystem connection failed, Agent 将无法使用文件操作工具")

    return _mcp_pool


async def shutdown_mcp_pool() -> None:
    """关闭所有 MCP server 连接。"""
    global _mcp_pool
    if _mcp_pool is not None:
        await _mcp_pool.stop_all()
        _mcp_pool = None
        logger.info("MCP pool shut down")
