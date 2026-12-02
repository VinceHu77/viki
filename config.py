"""集中管理路径与默认值；API Key 只从环境变量读。

只需要一个环境变量：

    export DEEPSEEK_API_KEY=sk-...

base_url / model 默认连 DeepSeek，可用 --base-url / --model 覆盖。
"""
from __future__ import annotations  # 让类型注解可以直接写 Path | None 这类新语法

import os  # 读环境变量
from pathlib import Path  # 跨平台路径

APP_DIR = Path(__file__).resolve().parent  # 本文件所在目录，即 viki/
DATA_DIR = Path(os.environ.get("VIKI_DATA_DIR") or (APP_DIR / "data")).expanduser()  # 数据根目录，可用环境变量改到别处
SESSIONS_DIR = DATA_DIR / "sessions"  # 会话 JSONL 存放目录
NOTES_PATH = DATA_DIR / "notes.jsonl"  # 长期记忆（追加式 JSONL）
TRACES_DIR = APP_DIR / "runs"  # 每次运行的 trace 存放目录

DEFAULT_BASE_URL = "https://api.deepseek.com"  # 默认连 DeepSeek
DEFAULT_MODEL = "deepseek-flash"  # 默认模型

# 费用估算单价（元 / 百万 token），按你实际使用的服务改这两行即可
PRICE_INPUT_PER_M = 2.0  # 输入
PRICE_OUTPUT_PER_M = 8.0  # 输出


def resolve_api_key() -> str:
    """从环境变量 DEEPSEEK_API_KEY 读 Key；没设置时返回空串。"""
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()  # 只认这一个变量


def ensure_data_dirs() -> None:
    """按需创建数据目录（导入本模块时不做任何磁盘写操作）。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)  # 建数据根目录
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)  # 建会话子目录
