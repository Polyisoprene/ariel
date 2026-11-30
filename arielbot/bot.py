import sys
import nonebot
from nonebot.adapters.onebot.v11 import Adapter
from arielbot.paths import data_dir, data_path

nonebot.init()
nonebot.load_plugin("arielbot.plugins.Core")
# 插件目录与数据库统一按数据目录解析，避免从其他工作目录启动时静默失效
sys.path.insert(0, data_dir())
nonebot.load_plugins(data_path("plugins"))
driver = nonebot.get_driver()
driver.register_adapter(Adapter)
app = nonebot.get_asgi()
