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
