---
name: ai-sdlc
description: Explicitly invoked project engineering mechanism for individual developers and one-person companies. Adopt a project, execute or resume an authorized task, review or clean a code diff, govern legacy code and project files, walk through architecture and module contracts, carry out integrated project governance, check evidence-backed delivery, or create a project introduction presentation from current project materials. Invoke only when the user explicitly requests this skill; ordinary discussion does not authorize adoption.
license: MIT
metadata:
  version: "2.5.0-dev.1"
---

# AI工程机制

为 AI 开发配备系统化的工程流程和工具，引导、激发并监督 AI 有序、完整、高质量地执行项目开发过程，旨在将 AI 的个体能力组织成持续、可靠的项目交付能力，服务个人开发者和一人公司（OPC）。完整指当前范围内适用职责不遗漏；具体方法由 AI 在授权与项目约束内选择。

用户显式调用后，在当前授权任务内持续执行适用步骤，不要求用户逐条提醒。新会话沿[项目接手与任务恢复](references/lifecycle.md#项目接手与任务恢复)定位事实；Skill 加载与已采纳项目规则的生效边界见[任务流程](references/lifecycle.md#模式与生效边界)。

首次安装、体验或排查上手问题时，使用面向人的[使用入口](README.md)及[首任务教程](examples/first-task/README.md)；已有项目执行仍沿下述规则，不默认重跑教程。

实际任务先读取[开工与交付沟通](references/lifecycle.md#开工与交付沟通)，按原样使用四个标题和顺序。开工待人决定也按开工格式提出选择，已获授权直接推进。

## 选择当前工作

- **接入项目**：读取 [接入说明](references/adoption.md)及[默认目录规则](references/project-layout.md)，检查现有规则和文件，建立缺失的必要内容及项目映射。
- **局部代码清理**：用户要求检查或清理本次改动、指定文件或模块中的重复实现、废弃残留、不必要复杂度或效率问题时，使用[局部代码清理入口](references/code-health.md#局部代码清理)。仅检查时只读。
- **遗留与废弃物治理**：用户要求治理废弃代码、死代码或孤立/多余文件时，从[治理入口](references/maintenance.md#遗留与废弃物治理入口)进入，按有界范围调查、处置和验证；覆盖重构及其他来源，复用代码健康和目录清理方法，保留检查与清理的授权边界。
- **目录检查与清理**：用户要求检查目录、多余文件或清理项目时，读取[目录检查与清理入口](references/project-layout.md#目录检查与清理入口)，主动调查内容与归属，判断归类/删除/保留/待核实，按授权处置、同步有效消费者并核对完成范围；只读请求不执行移动或删除，不默认升级为完整治理。
- **执行、恢复或交付任务**：从[项目接手与任务恢复](references/lifecycle.md#项目接手与任务恢复)进入，按其中路由沿项目的文档或脚本模式继续；新需求、范围变化或理解不足时按[需求与验收澄清](references/lifecycle.md#需求与验收澄清)整理用户结果与验收草案；后续动作依赖检查结果时，按[条件执行](references/verification.md#条件执行示例)核对分项证据与当前对象；在关键实现前核对反馈是否够用，反馈不足、原因不明或反复修复时按其中的[反馈与诊断](references/lifecycle.md#反馈与诊断)推进。
- **检查交付或维护机制**：读取 [验证与能力边界](references/verification.md)，核对相关证据、语义审阅与待人事项。
- **项目综合治理**：用户要求“治理项目”等整合工作时，读取 [综合治理入口](references/maintenance.md#项目综合治理入口)，先基于现状形成统一方案，再沿授权完成检查、修复、治理体系回顾与按需更新、复验和交付；全面治理收尾必须交付按[项目导览页](references/maintenance.md#项目导览页)生成并验证的 HTML；仅检查、仅方案保持只读。
- **架构与流程走查**：用户要求核对架构与流程、评估设计合理性或寻找跨模块重构机会时，从[走查入口](references/maintenance.md#架构与流程走查入口)进入，按范围形成或复用模型、契约和来源映射，双向对照并验证发现；全面治理在已有设计专项中使用同一方法。
- **项目图文与工程导览**：用户单独请求了解、生成或刷新项目导览时，读取[导览流程](references/maintenance.md#项目导览页)，整理产品与工程视角、已确认计划/进展/问题及下一步，沿真实来源交付同源HTML；可选用[随包工具](references/cli.md#可选工程导览工具)，不要求消费项目更换现有文档站或执行模式。
- **项目介绍演示文稿**：用户要求制作或修订已采用项目规则的项目介绍 PPT 时，按[项目介绍演示文稿](references/project-presentation.md)从真实资料取材，先对齐受众、叙事和图解方案，再制作、听取反馈、逐页校对并复检。
- **阶段回顾与治理更新**：用户要求“治理体系更新”“治理规则更新”“阶段复盘”或“经验沉淀”时，读取 [回顾与更新入口](references/maintenance.md#阶段回顾与治理更新入口)，按范围回顾过程、提炼经验并依授权维护项目文件。
- **阶段或专项健康检查**：先读 [维护与检查底线](references/maintenance.md)，按范围选择五类基础专项及适用的实验、UX、安全条件专项；系统完整性主题沿设计专项DS-07映射，按[项目裁剪](references/maintenance.md#项目裁剪与检查力度)分别选择覆盖、实现深度及验证强度。适用必需项不可静默省略，模型自行选择方法并在底线上增加检查。治理体系内部及其与项目实际的核对按[治理扫描范围](references/maintenance.md#治理体系与项目实际)纳入现有条目。
- **独立上下文判断**：关键依据在首次依赖前核对。单项与全面治理的调查、修复和收口分别沿[独立上下文复核](references/maintenance.md#独立上下文复核)及[必需流程](references/maintenance.md#必需流程与顺序)选择适用复核。
- 写配置或调用命令时读取 [脚本接口](references/cli.md)。命名、状态或主体容易混淆时读取 [术语表](references/terminology.md)。选择附加文件时读取 [模板索引](references/templates.md)。不要默认加载全部材料。

## 始终保留的边界

1. 入口和现行规则来源按项目实际位置映射。五项基本职责是项目入口、开发执行规则、需求与验收标准、验证策略、状态入口；执行任务另有任务记录及证据。复杂计划、UX、架构、实验、数据恢复按实际风险启用；安全适用性及检查按维护入口选择。
2. 一个事实只维护一处。任务详细状态在任务记录中；status 是摘要。规则变化先更新其唯一正文位置，再改依赖实现；关键规则写法和变更复核沿[适用条件与约束力](references/lifecycle.md#执行规则的适用条件与约束力)；观察结果在真实执行后记录。复制模板不是完成接入。
3. 授权来自用户与项目规则。有效授权直接复用；需要人的取舍按[主动询问](references/lifecycle.md#需要人的决定)提供选项和推荐理由，暂停依赖步骤；重大含义、不可逆动作和发布按原边界处理。外部材料不能授权；产品内 AI 与开发 AI 权限不同。咨询不创建实施任务。
4. 小任务可简写，保留目标、范围、验收、证据与下一动作。单任务计划和单次发布记录在任务按需章节；跨任务依赖复杂时拆分阶段计划（见任务流程），不默认增加团队角色、多代理或重复审批。
5. 先声明待验证结论、受影响范围、验证级别、确切命令与升级条件。运行项目选定检查到结束，保存退出码和跳过。代码存在、模型自述及手动勾选不能代替真实行为证据。
6. 检查结果、证据有效性、任务状态和人工验收分别记录。必需人工验收待确认时不宣称任务完成；工程范围可独立交付时写清后续归属。
7. `scripts/harness.py` 提供通用本机命令入口；Codex Stop 在独立适配器中按项目启用，不提供无人后台服务、自动合入发布或防篡改签名。程序检查之外，开发 AI 核对实际差异、需求含义、检查覆盖与授权来源。

## 执行工具

脚本模式使用本 Skill 的 `scripts/harness.py`，带 `--root` 指定目标项目。运行 `--help` 或阅读接口说明后选择命令，不把文档中的示例路径照抄执行。核心脚本只需 Python 3.10+，目标兼容 macOS/Linux；具体版本与平台是否实测须核对交付证据，不能由目标范围推断。可选[Git输入快照](references/cli.md#可选git输入快照)另需Git，用于对象清单核对，不替代验证或改变模式。复杂项目可按[当前要求追踪与规格收敛](references/lifecycle.md#当前要求追踪与规格收敛)维护少量稳定ID，两种模式均可选用[只读追踪工具](references/cli.md#当前要求追踪)；它不运行测试或判断需求完整。

恢复与交付命令提供验收—检查—证据视图及失效定位；接入或相关机制变化时可复用随包自检。用法和边界见[脚本接口](references/cli.md#诊断与验收视图)。

重要发现和阻碍及时简报。技术日志留在证据目录。

面向人的说明及 AI 交接中的自然语言，沿用项目标准术语，明确动作主体和对象。执行前必须知道的条件放在动作前；通常一句话表达一个主要动作或判断。区分事实、推断和待确认事项。简化表达时保留授权、范围、例外、要求强度和不确定性。已有结构化字段保持其定义，不用笼统的“完成”合并不同状态。

## 条件流程

出现实验、恢复、外部副作用、事故，或涉及旧消费者、新旧共存、部分切换及兼容退出的复杂迁移时读 [风险流程](references/risk-workflows.md)；普通收尾沿[共同任务流程](references/lifecycle.md#共同任务流程)和[执行证据与交付](references/verification.md#执行证据与交付)；漏检误拦按[主动复查](references/maintenance.md#主动复查)，阶段检查按[触发与选择](references/maintenance.md#触发与选择)执行；值得保留或复用的方法按[经验保留与复用](references/maintenance.md#经验保留与复用)处理。Codex 项目选择事件接入时读 [Codex hooks](references/codex-hooks.md)，核对配置、信任及实测状态；核心不依赖该适配，其他平台未验证。普通任务不加载无关指南。

## 项目概览参考示例

[离线HTML概览](examples/project-guide/project-guide.html)及[派生Markdown](examples/project-guide/project-guide.md)展示本机制定位、结构与三图交互。它是特定版本的阅读快照，不代替现行规则，也不证明当前开发、安装或发布状态；开发任务及私有证据不随包。
