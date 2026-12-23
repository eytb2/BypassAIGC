"""测试共用环境：临时数据目录与 SQLite 数据库只创建一次，供所有测试模块使用。

各测试模块在导入应用代码之前 ``import _test_env``，即可保证无论模块导入顺序如何，
应用看到的 DATA_DIR / DATABASE_URL 都指向同一个仍然存在的目录。
"""

import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

if "DATA_DIR" not in os.environ:
    _tmp = tempfile.TemporaryDirectory()
    os.environ.update(DATA_DIR=_tmp.name, DATABASE_URL="sqlite:///" + _tmp.name + "/test.db",
                      API_REQUEST_INTERVAL="0", USE_STREAMING="false")
    import atexit
    atexit.register(_tmp.cleanup)
