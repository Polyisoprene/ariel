import os

_DATA_DIR_ENV = "ARIEL_DATA_DIR"


def data_dir() -> str:
    """数据目录:优先环境变量 ARIEL_DATA_DIR,否则当前工作目录。

    数据库、plugins、帮助图片缓存等全部基于此目录解析,
    避免从其他工作目录启动时静默使用错误的空数据目录。
    """
    base = os.environ.get(_DATA_DIR_ENV)
    return base if base else os.getcwd()


def data_path(name: str) -> str:
    return os.path.join(data_dir(), name)
