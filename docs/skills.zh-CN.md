# 还剩 8 秒，服务器也让等 8 秒，能重试吗？

[English](skills.md) · [模型选技能的实测结果](skill-eval.zh-CN.md)

来不及。等完这 8 秒，任务就截止了。要是刚发过打印面单的请求，还得先看打印机有没有出纸，否则可能多打一张。

包里有两份说明。[retry-budget](../signal_yard/skillpacks/retry-budget/SKILL.md) 处理限流、服务暂不可用和重复写入。[link-expiry](../signal_yard/skillpacks/link-expiry/SKILL.md) 处理导出文件和分享链接的期限。文件只剩 6 小时，就算刚创建链接，也只能用 6 小时。

## 已经知道要用哪一份

这段代码可以直接离线跑。先看目录，选好后再把一份正文交给 Agent。

```python
from signal_yard.skills import SkillCatalog

catalog = SkillCatalog.bundled()
for item in catalog.list():
    print(item.name, item.description)

reviewed = next(s for s in catalog.list() if s.name == "link-expiry")
skill = catalog.activate(reviewed.name, revision=reviewed.revision)
print(skill.instructions)
```

建目录时会读一遍允许使用的文件，检查格式并计算 SHA-256。目录里只留名称、简介、文件摘要和字节数。调用 `activate` 时会重新读取选中的文件，核对大小和摘要。即使省略 `revision`，把正文改成等长的另一句话也会被发现。

## 先看模型会推荐什么

如果本机已经跑着 Qwen2.5 0.5B，可以把下面的命令连跑两次。不同账号和工作区请各用自己的数据库和 `scope`。

```sh
python -m signal_yard route "网关返回 429，要求等 8 秒，还剩 12 秒，能重试吗？" --scope support/alice --memory .yard/choices.sqlite --endpoint http://127.0.0.1:11434/v1/chat/completions --model qwen2.5:0.5b
```

选中时会返回名称、版本和 `cached`，下一次就能看出有没有用到缓存。
放弃选择时输出 `{"skill":null}`，退出码为 1。
假如推荐了 `retry-budget`，先用 `python -m signal_yard skills retry-budget` 看正文，
核对版本后再决定要不要[交给 worker](gateway.zh-CN.md)。

## 让本地模型选，下一次沿用

先按[选择器示例](skill-eval.zh-CN.md)准备本地服务。在同一目录跑两次下面的代码。如果第一次选中了技能，第二次可以直接用之前的选择，`cached` 会是 `True`。

```python
from signal_yard.guidance import select_active
from signal_yard.memory import Memory
from signal_yard.skills import SkillCatalog

choice = select_active(
    "网关返回 429，Retry-After 是 8 秒，剩下 12 秒还能重试吗？",
    SkillCatalog.bundled(),
    endpoint="http://127.0.0.1:11434/v1/chat/completions",
    model="qwen2.5:0.5b",
    memory=Memory(".yard/choices.sqlite"),
    scope="support/alice",
)
if choice is not None:
    print(choice.skill.name, choice.cached)
```

让宿主按账号分配 `scope`。[本地记忆库](memory.zh-CN.md)把选择保留 15 分钟。问题多一个空格、换个账号、改了模型名或服务地址，都会重新选。换模型权重时也请换一个名称。目录中其他技能的描述一变，模型的判断也可能跟着变，所以会一起核对。

命中缓存仍要重新检查目录、读取正文。记录对不上就抛出 `SkillError`。模型没选、请求失败或超时会返回 `None`，不缓存。数据库只记作用域、技能标识和摘要。常见问题可以靠猜测比对摘要，数据库仍要妥善保管。首次调用时本地模型会收到问题原文，请确认服务由自己控制。

模型也会选错。[这里有 24 道实测题](skill-eval.zh-CN.md)。是否重试、是否打印，照样要由宿主查证并决定。

## 加一份自己审过的技能

例如 `SkillCatalog("/srv/agent/skills", allowed={"receipt-check"})` 只会读取根目录下的 `receipt-check/SKILL.md`。传空集合就一份也不开放。省略 `allowed` 会检查所有条目。

```markdown
---
name: receipt-check
description: 补打面单之前核对打印回执。
---

先找上一次的打印回执。查不到结果时，请操作员看一下出纸托盘。
```

这里支持 [Agent Skills 规范](https://agentskills.io/specification)中的一部分。根目录最多 32 项。每个启用的技能目录只能有一份 UTF-8 编码的 `SKILL.md`，上限 32 KiB。文件头只写上面两个单行字段。名称与目录名一致，长度 1 到 64 个字符，可用小写英文字母、数字和单个分隔用的连字符。简介最多 1024 个可打印字符。含有 `: ` 或 ` #` 时用引号括起来，不支持转义。

脚本、附加文件、文件系统链接和工具授权字段都会被拒绝。正文里的网址和命令按文字处理。请把技能放在由自己维护、运行期间不会被他人改写的本地目录中，尤其是在 Windows 上。简介也会给模型看，修改后请连同正文一起检查，再重建目录。
