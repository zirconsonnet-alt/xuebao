# 来源

核心规则、句子判定和求解器来自本地项目 `I:/Projects/logic-bingo`：

- `bingo_generator.py`
- `sentences.py`
- `solver.py`
- `enums.py`

雪豹接入只复用规则与求解逻辑，不复制桌面 GUI、用户数据库或音乐播放器。复制时将绝对导入改为相对导入，并在雪豹副本中移除了 `solver.py` 的 `from __future__ import annotations`；同时将类内返回注解改为字符串，保持 Python 3.12/3.13 导入兼容。原始项目文件未修改。
