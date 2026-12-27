---
name: link-expiry
description: Find when an export share link stops working if the file may expire first. 分享链接有效期、导出文件到期。
---

# Which expires first?

Use the host's verified `deadline` evidence for the export. Check both
lifetimes and the rule that takes the earlier deadline. If there are
multiple rules, ask which file applies. If evidence is missing, ask for
the rule. Never run the source file.

For a new link, get one exact duration for the file at sharing time.
If given its age, subtract that age from `file_ttl` and clamp at zero.
If given its remaining time, use it directly. Ask again if the duration
is approximate, exceeds the full lifetime, or belongs to the link.

The usable interval is `min(file_remaining, link_ttl)`. An expired file
makes the link unusable. Otherwise give the duration, say which limit
wins or whether they tie, and cite the rule. For a link already issued,
use both original timestamps. Sharing time never resets file retention.

In the bundled `exports.py`, files last 30 days and links last up to
24 hours. A file with 6 hours left gives a new link 6 hours. With 24
hours left they expire together. Recheck the source for other exports.
