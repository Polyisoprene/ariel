"""统一的路径解析。

数据库、plugins 目录、帮助图片缓存等都基于同一个「数据目录」解析。
原实现各处直接调用 ``os.getcwd()``，一旦从别的工作目录启动（systemd、
screen、cron 都可能如此），就会静默地读写另一个空数据目录，表现为
「订阅全没了」或「未登录」，且没有任何报错。

这里允许用 ``ARIEL_DATA_DIR`` 显式指定数据目录，默认为当前工作目录，
与旧行为保持一致。
"""
import os

_DATA_DIR_ENV = "ARIEL_DATA_DIR"


def data_dir() -> str:
    """数据目录：优先环境变量 ARIEL_DATA_DIR，否则当前工作目录。"""
    base = os.environ.get(_DATA_DIR_ENV)
    if base:
        return os.path.abspath(os.path.expanduser(base))
    return os.getcwd()


def data_path(*parts: str) -> str:
    """拼接数据目录下的路径，例如 ``data_path("data", "help.png")``。"""
    return os.path.join(data_dir(), *parts)


def ensure_parent(path: str) -> str:
    """确保 path 的父目录存在，并原样返回 path。"""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path
