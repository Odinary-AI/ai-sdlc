# 首任务练习 · 文档模式

用与[脚本模式](README.md)相同的问候函数练习失败、修复和跨会话恢复。从装有完整 Skill 的项目根开始。若包安装在其他位置，调整下方第一行。任务记录使用一份 Markdown，验证使用项目自身的 unittest 命令。

```sh
export AI_SDLC_PACKAGE="$PWD/.agents/skills/ai-sdlc"
set -eu
python3 -c 'import sys; assert sys.version_info >= (3, 10), "需要 Python 3.10+"'
exercise=$(mktemp -d "${TMPDIR:-/tmp}/ai-sdlc-doc-first.XXXXXX")
cp -R "$AI_SDLC_PACKAGE/examples/first-task/starter/." "$exercise/"
cd "$exercise"
mkdir -p docs/tasks
cat > README.md <<'README'
# 文档模式首任务练习

[需求](requirements.md) · [开发规则](AGENTS.md) · [验证](TESTING.md) · [状态](status.md)
README
cat > TESTING.md <<'TESTING'
# 练习验证

用 Python 3.10+ 执行 python3 -B -m unittest discover -s tests。
保留失败与通过日志。用复验清单核对日志对应的源码、需求和测试。
TESTING
cat > docs/tasks/TASK-001.md <<'TASK'
# TASK-001

目标与验收见 ../../requirements.md。范围仅限 greeting.py。
授权来自用户选择执行本隔离练习。
初始计划是运行原始测试并记录结果。
TASK
printf '# 当前任务\n\n[TASK-001](docs/tasks/TASK-001.md)\n' > status.md
printf '%s\n' "$PWD"
```

运行原有测试并保存结果。预期断言失败，日志保存在任务旁。

```sh
if python3 -B -m unittest discover -s tests > docs/tasks/initial.log 2>&1; then
  printf '%s\n' '初始实现应失败。' >&2
  exit 1
else
  test "$?" -eq 1
fi
python3 -B -c 'import hashlib; from pathlib import Path; print(hashlib.sha256(Path("greeting.py").read_bytes()).hexdigest())' > docs/tasks/initial.sha256
```

按需求修复 `greeting.py`，沿用脚本模式的[同一示例修复](README.md)。用同一命令复验并写下可接手的事实。运行前确认初测确实在日志中报告断言失败。

```sh
python3 -B -m unittest discover -s tests > docs/tasks/verified.log 2>&1
python3 -B - <<'PYTHON'
import hashlib
import json
from pathlib import Path

files = ["greeting.py", "requirements.md", "tests/test_greeting.py", "docs/tasks/verified.log"]
manifest = {
    "command": "python3 -B -m unittest discover -s tests",
    "exit_code": 0,
    "sha256": {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in files},
}
Path("docs/tasks/verified.json").write_text(json.dumps(manifest, indent=2) + "\n")
PYTHON
cat >> docs/tasks/TASK-001.md <<'TASK'

原始实现断言失败，退出 1，见 [首次测试](initial.log) 和 [原源码摘要](initial.sha256)。
修复问候函数后复验退出 0，见 [复验](verified.log) 和 [对象清单](verified.json)。
任务已中断。下一动作是新会话核对实际差异、证据是否仍有效，然后据实收口。
TASK
```

新会话只提供练习目录，要求它从 `status.md` 接手。它应找到原任务、用复验清单核对当前源码、需求、测试和日志，说明能否完成以及是否需要重验，并更新原任务。只提交与练习范围对应的结论，保留真实日志和判断依据。
