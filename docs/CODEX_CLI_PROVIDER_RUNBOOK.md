# Codex CLI Provider 改造经验

本文记录本次把 Math-To-Manim 从“部分阶段依赖 OpenAI API Key”改成“模型阶段可全部走本机 Codex CLI”的工程经验。目标是给后续维护者一个可复用的排错和改造手册，而不是复述一次聊天记录。

## 背景

原项目的运行模式是：

```text
planning stages -> OpenAI Agents SDK
codegen / repair -> 可选 Codex CLI
render -> Manim / FFmpeg
```

这意味着即使 `--codegen-provider codex-cli` 已经可用，`IntentAgent`、`PrerequisiteGraphAgent`、`CurriculumAgent`、`MathAgent`、`StoryboardAgent`、`SceneSpecAgent` 仍优先尝试 `OPENAI_API_KEY`。没有 key 时会退回 deterministic scaffold，能跑通，但教学规划质量偏模板化。

本次目标是：

```text
planning stages -> Codex CLI
codegen / repair -> Codex CLI
render -> Manim / FFmpeg
```

也就是用户只需要本机 Codex CLI 已登录，不需要在项目里配置 API key。

## 最终使用方式

推荐命令：

```powershell
cd C:\Users\Deacon\Documents\Codex\2026-05-18\Math-To-Manim
.\.venv\Scripts\Activate.ps1
$env:OPENAI_API_KEY=$null

math-to-manim generate "Explain why derivatives are slopes" `
  --codegen-provider codex-cli `
  --quality l
```

关键点：

- 不要加 `--deterministic`，它会跳过所有模型 provider。
- `--codegen-provider codex-cli` 现在代表“模型支持阶段都走 Codex CLI”，不再只代表 Manim 代码生成阶段。
- `--codex-full-auto` 只为旧命令兼容保留。当前 provider 调用只让 Codex 返回 JSON，不需要给 Codex 文件写入权限或危险绕过参数。
- 如果需要临时覆盖 Codex 命令，可设置 `M2M2_CODEX_COMMAND`。

## 代码改造点

核心入口：

- `math_to_manim/providers/codex_cli.py`
- `math_to_manim/agents/base.py`
- `math_to_manim/agents/intent.py`
- `math_to_manim/agents/prerequisite_graph.py`
- `math_to_manim/agents/curriculum.py`
- `math_to_manim/agents/math_enrichment.py`
- `math_to_manim/agents/storyboard.py`
- `math_to_manim/agents/scene_spec.py`
- `math_to_manim/agents/codegen.py`

新增的关键抽象是 `CodexCliProvider.run_artifact(...)`。它接收：

```text
agent_name
instructions
prompt
output_type
```

然后要求 Codex CLI 返回符合 `output_type` Pydantic schema 的 JSON。各规划 agent 在 `config.codegen_provider == "codex-cli"` 且非 deterministic 时，先走这个 Codex artifact provider；否则保持原来的 OpenAI Agents SDK 或 deterministic fallback。

这个改法的好处是 schema 和 pipeline artifact 名称不变：

```text
intent.json
knowledge_graph.json
curriculum.json
math_packet.json
storyboard.json
scene_spec.json
generated_code.json
```

后续维护者不用改 `PipelineState`、`ArtifactStore`、`PublisherAgent` 或下游 review/render 逻辑。

## Windows 相关坑点

### 1. 不要让 Python subprocess 调 `codex`

Windows 上 `codex` 可能解析到 WindowsApps 里的 `codex.exe`，PowerShell 里看似可用，但 Python `subprocess.run(["codex", ...])` 会遇到：

```text
PermissionError: [WinError 5] 拒绝访问
```

本次处理：

```python
codex_command=os.getenv("M2M2_CODEX_COMMAND", "codex.cmd" if os.name == "nt" else "codex")
```

也就是 Windows 默认使用 `codex.cmd`。

### 2. 不要把长 prompt 放进命令行参数

最初用的是：

```text
codex exec <very long prompt>
```

在 Windows `.cmd` 包装器下，长参数会被截断。实际表现是 Codex 只收到提示词开头，返回类似：

```text
已进入 M2M2 intent provider 角色。请提供本次生成请求或需要解析的 prompt。
```

本次处理：

```text
codex exec -
```

并通过 `subprocess.run(..., input=prompt)` 把完整 prompt 走 stdin 传给 Codex。

### 3. 固定 UTF-8 解码

Codex CLI 输出里可能含有中文、符号、终端状态信息。Windows 默认 GBK 解码会触发：

```text
UnicodeDecodeError: 'gbk' codec can't decode byte ...
```

本次处理：

```python
encoding="utf-8"
errors="replace"
```

## Codex 输出解析经验

Codex CLI 不一定只输出最终 JSON。它可能把最终消息、日志、会话头、transcript 混在 stdout 里。

不能简单使用：

```python
start = text.find("{")
end = text.rfind("}")
json.loads(text[start:end + 1])
```

因为中间可能混有多个 JSON 片段，或者 transcript 里也出现 `{...}`。

本次处理方式：

1. 用 `json.JSONDecoder().raw_decode(...)` 扫描 stdout 中所有完整 JSON object。
2. 对每个 object 逐个尝试 `output_type.model_validate(...)`。
3. 选择第一个能通过目标 Pydantic schema 的对象。
4. 如果都不匹配，错误信息里保留输出尾部，方便看 Codex 实际返回了什么。

这比“取第一个 JSON”或“取最大 JSON 块”更稳。

## Manim 渲染路径经验

项目内部原本默认找 `manim` 二进制：

```text
manim -ql generated_scene.py SceneName
```

如果 CLI 是通过：

```powershell
.\.venv\Scripts\python.exe -m math_to_manim.cli ...
```

启动，而外层 `PATH` 没有 `.venv\Scripts`，项目内部会报：

```text
Manim binary not found: manim
```

但这不代表 Manim 没装，只是命令解析不到。

本次处理：

```text
优先 resolve_binary("manim")
找不到时，如果当前 Python 环境能 import manim，则使用：
python -m manim
```

这样无论用户是否激活 venv，只要使用的是项目 venv 的 Python，就能渲染。

## 安全边界

不要把 Codex CLI 的危险绕过参数接进 provider。

曾考虑过 `--full-auto` 对应的新 CLI 参数，但这个 provider 的职责只是：

```text
prompt -> JSON artifact
```

它不需要 Codex 写文件、删文件、运行任意命令。因此最终没有使用危险绕过参数。`--codex-full-auto` 只保留为兼容参数，帮助旧命令不失败。

如果未来要让 Codex 直接编辑文件，必须另建明确的执行路径，不能复用这个 JSON provider。

## 验证清单

每次改 provider 后至少跑：

```powershell
.\.venv\Scripts\python.exe -m pytest
```

本次通过结果：

```text
25 passed
```

验证 Codex CLI 可用：

```powershell
codex --version
codex exec 'Return only this exact JSON object: {"ok":true}'
```

验证无 API key 的模型链路：

```powershell
$env:OPENAI_API_KEY=$null
.\.venv\Scripts\python.exe -m math_to_manim.cli generate `
  "Explain why derivatives are slopes" `
  --codegen-provider codex-cli `
  --no-render `
  --runs-dir .tmp-codex-runs
```

检查产物 metadata：

```powershell
Select-String -Path .tmp-codex-runs\<run>\*.json -Pattern '"runtime": "codex_cli"'
```

应至少覆盖：

```text
intent
knowledge_graph
curriculum
math_packet
storyboard
scene_spec
generated_code
```

验证渲染路径：

```powershell
.\.venv\Scripts\python.exe -m math_to_manim.cli generate `
  "Explain why derivatives are slopes" `
  --deterministic `
  --quality l `
  --runs-dir .tmp-render-runs
```

应看到：

```text
Render: succeeded
Render integrity: True
```

## 后续维护建议

- 如果 Codex CLI 输出格式变化，优先看 `CodexCliProvider._extract_json_objects(...)`。
- 如果 Windows 上又出现 `拒绝访问`，先查 `where.exe codex` 和 `where.exe codex.cmd`。
- 如果 Codex 返回“请提供输入”，优先怀疑 prompt 没通过 stdin 传进去，或被包装器截断。
- 如果 schema validation 失败，不要放宽 Pydantic schema；应调整 stage instructions，让 Codex 返回正确 artifact。
- 如果渲染失败，先区分三类问题：找不到 `manim`、Manim 代码运行时报错、FFmpeg/LaTeX 依赖问题。
- `.tmp-*-runs/` 是验证产物，已加入 `.gitignore`，不要提交。

## 当前已知限制

- Codex CLI provider 的真实调用比较慢，一次 no-render 全链路可能需要数分钟。
- 真实 render 可能暴露 Manim 运行时错误，例如模型使用了不存在的颜色常量或版本不兼容 API。项目 repair loop 能处理一部分，但不能保证一次修复成功。
- 当前静态检查能发现语法和部分危险模式，但不能完全替代真实 Manim 渲染。
- 如果未来要把 provider 改成批量或并发调用，需要重新评估 Codex CLI 会话开销、stdout 解析和临时文件隔离。
