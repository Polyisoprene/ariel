import sys
import nonebot
from nonebot.adapters.onebot.v11 import Adapter
from arielbot.paths import data_dir, data_path

nonebot.init()
nonebot.load_plugin("arielbot.plugins.Core")
sys.path.insert(0, data_dir())
nonebot.load_plugins(data_path("plugins"))
driver = nonebot.get_driver()
driver.register_adapter(Adapter)
app = nonebot.get_asgi()
