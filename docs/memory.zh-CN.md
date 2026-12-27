# 退货期限今天改过了

[English](memory.md) · [源码](../signal_yard/memory.py) · [测试](../tests/test_memory.py)

客户 21 天前签收了包裹。昨天记下的退货期限是 30 天，今天手册改成了 14 天。现在搜“30 天”，即使旧笔记里有这几个字，也该查不到了。

在仓库根目录用 Python 3.11 或更新版本试一下。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.memory import Memory

with TemporaryDirectory() as folder:
    path = Path(folder) / "notes.sqlite"
    scope = "shop-1/account-42"
    notes = Memory(path)
    notes.remember(scope, "window", "请在签收后 30 天内申请退货。",
                   source="returns.md", revision="r1")

    current = {"returns.md": "r2"}
    assert notes.inspect(scope, "window", revisions=current) == "stale"
    assert notes.search(scope, "30 天", revisions=current) == []

    # 重新查过手册后，再覆盖旧笔记。
    updated = notes.remember(scope, "window", "请在签收后 14 天内申请退货。",
                             source="returns.md", revision="r2", if_revision="r1", ttl=3600)
    assert updated
    hit, = Memory(path).search(scope, "退货期限", revisions=current)
    print(hit.key, hit.revision, hit.text)
    notes.forget(scope, "window")
```

### 账号和版本谁来定？

服务端根据登录账号确定 `scope`，再查出这个账号有权读取的文档及其当前版本。别让模型填这两个参数。同一天可能改两次手册，版本号可以用内容哈希。真正办理退货前还要再核一次原文。

- `inspect` 只读元数据。返回值有四种，找不到是 `missing`，超时是 `expired`，版本有变或没提供来源是 `stale`，版本仍有效是 `current`。
- `search` 先核对账号、版本和有效期，再读取正文。排序时看完整单词和相邻汉字是否命中，再算字符片段的余弦相似度。搜“退货期限”能找到“退货须在14天内申请”，搜“returns”也能匹配“returning”。这个过程不调用模型，也不会自动翻译。
- 排序完再查一次数据库，去掉这期间被删除、被覆盖或已到期的笔记。同分时最近写入的排在前面。默认最多返回五条，每条含 `key`、`text`、`source`、`revision`。
- 同一个键再次写入会覆盖旧笔记。指定 `if_revision` 后，若旧笔记已到期、被删、换了来源或版本，写入会返回 `False`。应用自己决定哪个版本可信。

### 本地存储

每个账号保留最近写入的 128 个键。每条正文最多 4,096 字节，查询和各项标识分别最多 512 字节，按 UTF-8 计算。`ttl` 可省略，单位为秒，从拿到写锁开始算。不同进程要用一致的时钟。该账号下次成功写入时会清理过期记录。

把 SQLite 文件放在检索目录之外，限制文件读取权限。能读数据库的人就能看见笔记。`forget` 会删除一个键，返回是否删到了记录。已经交给调用方的内容、日志和备份中的副本仍需单独处理。
