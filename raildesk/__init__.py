"""改号窗口内的铁路咨询处理项目。

模块划分：
- materials: 读取并校验 JSONL 交接资料
- textutil:  原文保留的全半角归一与片段定位
- notices:   公告条款解析、知识库与"某时点可见"快照
- parse:     旅客来话中的车次、日期、车站、服务与排除项识别
- session:   会话状态机、候选开行消解与追问/答复生成
- transfer:  换乘是否仍成立的判断
- corrections: 新公告对已发答复的影响分析
- cli:       命令行入口
"""

__all__ = [
    "materials",
    "textutil",
    "notices",
    "parse",
    "session",
    "transfer",
    "corrections",
]
