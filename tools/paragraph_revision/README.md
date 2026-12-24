# 中文段落改写与离线验证

命令行工具和 Word 的“知网降重”模式共用 [段落规则](../../package/backend/app/services/paragraph_revision.py)。命令行仅用 Python 3.10+ 标准库，可选用成对示例做离线研究。Word 默认只使用内置句式和用户指定的保护词，不会学习其他用户的文档。命令行不访问模型或检测接口。

## 运行

在此目录执行以下命令。输入文件为一段 UTF-8 纯文本，可带末尾换行。请将输出写入单独的文件。

```sh
python3 revision.py input.txt --protect 研究对象 --protect 样本组
python3 revision.py input.txt --examples before.txt after.txt --protect 研究对象
python3 revision.py input.txt --examples before.txt after.txt --transfer-only
python3 -m unittest discover -s . -v
```

两份示例应行数相等，逐行对应。输入原段本身需要从两份示例里成对移除。命令行会拒绝在示例原稿中发现完全相同的待改段。此检查无法识别近重复文本，也不能使已参与规则设计的样本成为独立测试集。建议只提供核对过的例句。单个待改段最多 8000 字符，例句每行最多 1500 字符，一次最多 200 对。

## 处理方法

1. 在例句的两个版本之间对齐字符。把相邻且由单个相同汉字隔开的部分增删操作合并，提取短语。只用改前和改后均保留的上下文匹配其他句子。过短、两侧冲突、关系不明确时跳过。短语变成单独介词等依赖远处动作的改法也跳过。
2. 除非指定 `--transfer-only`，同时匹配研究写作、教学案例和小标题中的常见句式。各处按原文同时定位，无每段只选一句的上限。句式规则优先，同一类候选优先较长的匹配，位置冲突仅采用一处。
3. 检查书名号、成对引号、阿拉伯数字、百分比、部分中文数量、英文标识符、部分否定词和保护词。保护原文片段的完整性。结果在这些内容或句末标点上不一致时中止。自定义保护词用 `--protect` 重复传入。
4. 将候选和有序修改清单输出到标准输出。字段 `text` 是候选全文，`edits` 内有原文起点 `start`、终点 `end`、`before`、`after` 和 `reason`。下标是从零开始的 Python 字符位置，含起点、不含终点。若要重放，按起点从大到小替换。转到 JavaScript 跟随选区时注意 UTF-16 与 Python 字符下标的差异。

## 适用范围

本实验依据小样本设计，涉及词序调整和措辞替换。程序只检查能够明确列出的字面约束，无法自动核实论证、因果关系或所有术语的含义。新的体裁可能很少触发规则，输出仍需作者核读。它不计算或预测任何 AIGC 分数。生成的段落不得沿用参照稿的检测结果。

## Word 接口与回归

`POST /api/word-opt/upload` 沿用原有鉴权和上传预检，增加表单值 `processing_mode=cnki_rewrite`。可选字段 `protected_terms` 用换行或逗号分隔。带 `precheck=1` 时必须确认关联才会开始改写。自动改写直接写入 `current_text`，保留 `original_text`，每句 `rewrite.edits` 对应本次改写前的 `rewrite.before`。自动改写与对应历史保存在同一次原子会话写入中。

### 单次 AI 通读复核

仅在用户明确选择复核时提交 `ai_review=1`。旧参数 `model_assist=1` 会返回 400，避免沿用此前仅针对部分内容的授权。旧会话、复制草稿和导入外部版本不会自动发送正文。命令行离线工具不使用模型。

1. 后端先按原文字序给本地替换编号，再将符合条件的中文句段、大纲、逐句本地改稿和替换清单分批发往主润色模型。不传文件名、账户信息、用户备注或保护词列表。正文中出现的保护词会随原文发送。超长文档各批只能看到大纲和本批文字。
2. 只接受形如 `{"revert":[2],"notes":[{"sentence_id":"p3_s0","note":"请核对统计口径。"}]}` 的 JSON。编号须属于本批且不能重复，每个句段至多一条单行批注。每批最多 220 个句段、80 处替换和 16000 个序列化输入字符，最多 32 条批注，每条不超过 160 字。单句超限时保留本地结果，不截断原句。每批超时为 90 秒。返回越界、缺字段、增添字段、超时或调用失败都会使整批沿用本地结果，后续批次可继续。
3. 后端只从本地清单重放保留的修改，重新检查保护词和句界。结果写入前核对段落快照，跳过复核期间用户改过的段落。`rewrite_summary` 记录有效复核句段数 `reviewed`、撤销数 `reverted`、保留数 `edits`、疑点数 `notes` 和失败批数 `model_failed`。只有批注或撤销记录的句子使用单独的 `review` 字段，不生成正文修改历史。
4. `GET /api/word-opt/session/{session_id}/export` 默认不添加复核批注。加 `include_review=true` 后，使用 python-docx 1.2.0 或更高版本在导出副本中标注当前文字与复核时一致的句段。没有可定位的复核记录时返回 409。原有用户批注始终保留。

### 本地测试

在仓库根目录、已安装依赖的开发环境中运行以下命令。后端测试使用隔离目录、临时数据库和模拟的模型响应。

```sh
env -u DATA_DIR -u DATABASE_URL python -B -m unittest discover -s package/backend/tests
python -B -m unittest discover -s tools/paragraph_revision
node --test package/frontend/tests/cnkiRewrite.test.mjs
npm --prefix package/frontend run build
```
