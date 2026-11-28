# 改号窗口内的铁路咨询与答复更正

换号期间保留下来的合成行车简报、班次区间、在途安排和座席来话。

## 资料

`materials/` 保存本地合成资料，每行是一个 UTF-8 JSON 对象。业务记录编号只在所在文件中唯一。各来源文书保持原有措辞，便于按原文定位。

所有资料保留原始全角、简写和标点。资料里的编号和文字时间是两个独立字段。源材料定位可用记录 id 及原文字符位置。

### stations.jsonl

字段为 `id`、`name`、`aliases`。车站及客服常用称呼。车站代码在所有文件中稳定。

### services.jsonl

字段为 `id`、`name`、`issue`。列车在途服务名称和客服办事类型。

### runs.jsonl

字段为 `id`、`start_day`、`old_code`、`new_code`、`stops`。始发日是车次适用日。经停车按行车次序排列，每项为车站、到达、开出。时间均为当地时间，首末站无对应时间用 null。

### notices.jsonl

字段为 `id`、`published`、`supersedes`、`text`。公告按 published 时点可见，supersedes 指被更正材料，实际涉及的班次、区间或日期从正文读取。未声明项保持原依据。

### messages.jsonl

字段为 `id`、`thread`、`time`、`speaker`、`text`。每次咨询按 thread 串联，speaker 为 agent 或 traveler。坐席历史追问按原文记录，多个选项按当时出现的顺序理解。

### desk_events.jsonl

字段为 `id`、`time`、`kind`、`target`、`text`。客服工作台的历史人为动作。kind 表示曾发送或只保存待核对，target 对应已经接收的来话。

## 资料核对

运行环境使用 Python 3.11.2 和标准库。进入项目目录运行以下命令，读取全部交接文件并核对字段、记录编号和资料引用。

```sh
python3 -m unittest discover -s tests -v
```

## 坐席处理项目 `raildesk/`

把公告和新的文字咨询交给项目处理，全部基于标准库，建议用隔离模式运行，资料目录以参数传入：

```sh
python3 -I desk.py --materials materials check      # 自检：未识别条款、各线程未决项
python3 -I desk.py --materials materials notices    # 公告条款解析（改号/服务/换乘/未识别）
python3 -I desk.py --materials materials thread t1  # 回放咨询线程：原话定位、候选、追问与答复
python3 -I desk.py --materials materials correct n4 # 更正公告对已发答复的影响（补发/补问/无需补发）
python3 -I desk.py --materials materials trace --desk-event h1  # 从已发答复回查依据公告与开行
```

加 `--json` 输出结构化结果。换一份符合上述格式的资料目录时，把 `--materials` 指向新目录即可继续处理。

### 模块划分

| 模块 | 职责 |
| --- | --- |
| `textutil.py` | NFKC 全半角归一与“归一位置→原文位置”映射，所有匹配都能回到原话字符位置 |
| `materials.py` | JSONL 读取、领域对象、字段与引用校验 |
| `notices.py` | 公告条款级解析、作用域相交的更正链、按发布时点的知识库快照 |
| `parse.py` | 来话中的车次/日期（含中文数字、星期、跨午夜上车日）/车站/服务/排除项识别 |
| `session.py` | 候选开行消解、前文对象延续、旅客可辨别信息的追问、服务与登车答复 |
| `transfer.py` | 同站留时与跨站不支持的换乘判断，按到达日选取当天/通用规则 |
| `corrections.py` | 历史答复的时点依据还原、新公告影响分析与旧依据链回查 |

### 处理规则要点

- 号码以始发日为准；跨午夜在中途站上车时同时接受始发日与上车日两种口径并注明。
- 转述的新车次只作线索；票面/旅客确认的码与候选矛盾时保留候选并标注，待旅客确认证据后才排除。
- 旅客主动排除的车、搁置的返程、仍未填上的行程条件均显式标出；追问只用凌晨/上午、上车日、车站等旅客可辨别的信息。
- 改日期或站点只重判被改动部分及受影响的换乘，已确认条件保留。
- 开行确认后才承诺订餐、静音等服务；资料暂缺（如自行车随身行）明确不承诺。所有候选结论一致时可先答复并说明未确认行程项。
- 更正只对作用域相交的承诺生效：服务/换乘结论变了给“可直接补发/需补问”，仅改号或结论相同则无需补发；曾发出的说法不被覆盖，旧依据始终可回查。
