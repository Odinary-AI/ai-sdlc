#!/usr/bin/env python3
"""AI工程机制: explicit, project-local lifecycle and evidence. Python 3.10+."""
import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import fcntl
import importlib.util

VERSION = '2.5.0-dev.1'
STRUCTURED_TASK_VERSIONS = (2, 3)
TASK_STATE_LABELS = {'not_started': '未开始', 'in_progress': '进行中', 'blocked': '阻塞',
                     'interrupted': '已中断', 'completed': '已完成', 'cancelled': '已取消'}
PACKAGE = Path(__file__).resolve().parents[1]


def load_packaged_script(name):
    path = PACKAGE/'scripts'/f'{name}.py'
    qualified = f'ai_sdlc_{name}'
    spec = importlib.util.spec_from_file_location(qualified, path)
    module = importlib.util.module_from_spec(spec)
    # Evidence identifies the source file, so execute its current bytes.
    exec(compile(path.read_bytes(), str(path), 'exec'), module.__dict__)
    return module


markdown_support = load_packaged_script('markdown_support')
scan_coverage = load_packaged_script('scan_coverage')
DEFAULTS = {'entrypoint': 'README.md', 'agent_policy': 'AGENTS.md',
            'requirements': 'docs/requirements.md', 'validation': 'TESTING.md',
            'status': 'docs/status.md'}
BLOCK = re.compile(r'```harness-task\n(.*?)\n```', re.S)
START, END = '<!-- harness:status:start -->', '<!-- harness:status:end -->'
INPUT_CHANGE_LABELS = {
    'file': '文件', 'file_mode': '执行权限', 'directory': '目录', 'environment': '环境',
    'check': '检查定义', 'contract': '任务标准', 'confirmation': '授权来源',
    'runner': '执行器', 'scan': '扫描覆盖', 'packaged_adapter': '随包测试适配器', 'scan_runner': '扫描校验器', 'fingerprint': '输入指纹',
}

class HarnessError(Exception):
    pass

class TaskCommittedError(HarnessError):
    """The authority was saved; only its derived status still needs syncing."""
    def __init__(self, t, cause, status_synced=False):
        action = f'close {t["id"]}' if status_synced else f'sync-status {t["id"]}'
        pending = '交付回执待补' if status_synced else '状态摘要待同步'
        super().__init__(f'任务已保存，{pending}: {cause}；运行 {action}，不要重放原动作')
        self.result = {'status': 'partial', 'error': str(self), 'task_committed': True,
                       'task_id': t['id'], 'task_state': t['state'],
                       'updated_at': t['updated_at'], 'status_synced': status_synced,
                       'next_action': action}
        if status_synced:
            self.result['receipt_pending'] = True

def require(condition, message):
    if not condition:
        raise HarnessError(message)

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def registration_stamp(root, tid):
    """Allocate a lexically ordered timestamp while holding the project lock."""
    stamp = dt.datetime.now(dt.timezone.utc)
    locations = [
        (safe(root, f'.harness/evidence/{tid}').glob('RUN-*'), r'RUN-(\d{8}T\d{12})-.*'),
        (safe(root, f'.harness/close/{tid}').glob('*.json'), r'(\d{8}T\d{12})\.json'),
        (safe(root, f'.harness/reconciliations/{tid}').glob('*/*.json'), r'(\d{8}T\d{12})-.*\.json'),
    ]
    for paths, pattern in locations:
        for path in paths:
            match = re.fullmatch(pattern, path.name)
            if not match:
                continue
            try:
                registered = dt.datetime.strptime(match[1], '%Y%m%dT%H%M%S%f').replace(tzinfo=dt.timezone.utc)
            except ValueError:
                continue
            if registered >= stamp:
                stamp = registered + dt.timedelta(microseconds=1)
    return stamp.strftime('%Y%m%dT%H%M%S%f')


def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()

def file_digest(path):
    """SHA-256 of complete file bytes with bounded read buffers."""
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise HarnessError(f'无法读取 JSON {path}: {exc}') from exc

def safe(root, relative):
    root = root.resolve()
    require(isinstance(relative, str) and bool(relative.strip()), '路径必须是非空相对路径')
    p = Path(relative)
    require(not p.is_absolute() and '..' not in p.parts, f'路径超出项目: {relative}')
    target = root / p
    try:
        resolved = target.resolve()
    except RuntimeError as exc:
        raise HarnessError(f'路径无法解析: {relative}: {exc}') from exc
    require(resolved.is_relative_to(root), f'符号链接超出项目: {relative}')
    return target

def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)

def write_json(path, obj):
    atomic(path, json.dumps(obj, ensure_ascii=False, indent=2) + '\n')

@contextlib.contextmanager
def lock(root):
    p = safe(root, '.harness/lock')
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield

def identifier(value, label='ID'):
    require(value is not None, f'{label} 缺失')
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,80}', value), f'{label} 只允许字母、数字、横线及下划线')
    return value

def nonempty(value, label):
    require(isinstance(value, str) and bool(value.strip()) and '[待填写]' not in value, f'{label}缺少真实内容')

def task_check_ids(t):
    require(isinstance(t, dict), '任务规格必须是 JSON 对象')
    acs = t.get('acceptance')
    require(isinstance(acs, list) and acs, '必须有验收标准')
    ids = set()
    for i, ac in enumerate(acs):
        require(isinstance(ac, dict), f'acceptance[{i}] 应为对象')
        require(isinstance(ac.get('checks'), list), f'acceptance[{i}].checks 缺失或不是数组')
        ids.update(identifier(cid, f'acceptance[{i}].checks[]') for cid in ac['checks'])
    return ids

def config(root, check_ids=None):
    return validate_config(root, load(safe(root, '.harness/project.json')), check_ids)

def validate_config(root, c, check_ids=None):
    require(isinstance(c, dict), '项目配置必须是 JSON 对象')
    require(c.get('schema_version') == 1, '不支持的配置版本；先按升级流程比较差异')
    require(isinstance(c.get('authorities'), dict), '缺少职责映射')
    for key in DEFAULTS:
        require(key in c['authorities'], f'缺少职责: {key}')
        safe(root, c['authorities'][key])
    status = safe(root, c['authorities']['status']).resolve()
    internal = [safe(root, f'.harness/{name}').resolve() for name in
                ('project.json', 'lock', 'adoption.json', 'evidence', 'close', 'actions',
                 'codex', 'migrations', 'reconciliations', 'reports')]
    require(not any(status == path or status.is_relative_to(path) or
                    (status.is_file() and path.is_file() and status.samefile(path))
                    for path in internal),
            'status 与执行器内部存储冲突；请映射独立状态文件')
    tasks = safe(root, 'docs/tasks').resolve()
    require(not (status.parent == tasks and status.suffix == '.md' and status.stem.startswith('TASK-')),
            'status 不能指向任务记录；请映射独立状态文件')
    for role in ('requirements', 'validation', 'agent_policy'):
        policy = safe(root, c['authorities'][role]).resolve()
        existing = status.exists() and policy.exists()
        require(status != policy and not (existing and status.samefile(policy)),
                f'status 与 {role} 不能映射同一文件；状态写回会使规则证据失效，请映射独立状态文件')
        require(existing or str(status).casefold() != str(policy).casefold(),
                f'status 与 {role} 的未建立路径仅大小写不同，无法确认独立；先建立并核对实际文件后再映射')
    require(isinstance(c.get('checks'), dict), 'checks 必须为对象')
    gates = c.get('gates', {})
    require(isinstance(gates, dict) and set(gates) <= {'task', 'commit', 'delivery'}, 'gates 仅支持task/commit/delivery映射')
    for stage, ids in gates.items():
        require(isinstance(ids, list) and ids and all(isinstance(x, str) for x in ids)
                and len(set(ids)) == len(ids) and all(x in c['checks'] for x in ids),
                f'gates.{stage}须为非空、不重复的已配置检查ID数组')
    for cid in c['checks'] if check_ids is None else sorted(check_ids):
        require(cid in c['checks'], f'验收标准引用未知检查: {cid}')
        check = c['checks'][cid]
        identifier(cid)
        require(isinstance(check, dict), f'{cid}: 检查配置应为对象')
        argv = check.get('argv')
        require(isinstance(argv, list) and argv and all(isinstance(x, str) and x for x in argv), f'{cid}: argv 必须为非空字符串数组')
        require(check.get('kind') in ('probe', 'tests'), f'{cid}: kind 必须为 probe 或 tests')
        nonempty(check.get('purpose'), cid + ' purpose')
        inputs = check.get('inputs')
        require(isinstance(inputs, list) and inputs, f'{cid}: 必须明确相关输入')
        for path in inputs:
            safe(root, path)
        require(isinstance(check.get('timeout', 300), (int, float)) and 0 < check.get('timeout', 300) <= 86400, f'{cid}: timeout 无效')
        require(isinstance(check.get('environment', []), list) and all(isinstance(x, str) and x for x in check.get('environment', [])), f'{cid}: environment 无效')
        require(type(check.get('independent_acceptance', False)) is bool, f'{cid}: independent_acceptance 须为布尔值')
        sections = check.get('rule_sections', {})
        require(isinstance(sections, dict) and set(sections) <= {'requirements', 'validation', 'agent_policy'}, f'{cid}: rule_sections 职责无效')
        for role, titles in sections.items():
            require(isinstance(titles, list) and titles and all(isinstance(x, str) and x.strip() == x and x for x in titles)
                    and len(set(titles)) == len(titles), f'{cid}: rule_sections.{role} 须为非空、不重复的精确标题数组')
        optional = check.get('optional_tests', [])
        require(isinstance(optional, list) and all(isinstance(x, str) and x and x.strip() == x for x in optional)
                and len(set(optional)) == len(optional), f'{cid}: optional_tests 须为不重复的精确用例ID数组')
        require(not optional or check['kind'] == 'tests', f'{cid}: optional_tests 仅用于tests检查')
    return c

def placeholder(text):
    return bool(re.search(r'\[(?:待填写|待建立|真实路径|创建后|接入后|未确认)[^\]]*\]|\[TODO:', text))

blank_markdown = markdown_support.blank_markdown

markdown_structure = markdown_support.markdown_structure

markdown_targets = markdown_support.markdown_targets

def local_markdown_target(source, target):
    """Compatibility entrypoint retaining HarnessError for existing consumers."""
    try:
        return markdown_support.local_markdown_target(source, target)
    except markdown_support.MarkdownError as exc:
        raise HarnessError(str(exc)) from exc

def python_script(argv):
    rest = list(argv[1:])
    while rest and rest[0] in ('-B', '-u', '-I', '-E', '-s', '-S', '-O', '-OO'):
        rest.pop(0)
    if rest and rest[0] == '--':
        rest.pop(0)
    if rest and not rest[0].startswith('-'):
        return Path(rest[0])


def direct_check_entries(root, argv):
    """Recognize explicit executables and a bounded Python script syntax only."""
    first = Path(argv[0])
    entry = (python_script(argv) if re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', first.name)
             else first if '/' in argv[0] else None)
    if entry is None:
        return []
    if not entry.is_absolute():
        return [str(entry)]
    return [str(entry.relative_to(root))] if entry.is_relative_to(root) else []


def packaged_adapter_identity(root, argv):
    if not re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', Path(argv[0]).name):
        return None
    entry = python_script(argv)
    if entry is not None and entry.is_absolute() and not entry.is_relative_to(root):
        adapter = PACKAGE / 'scripts/unittest_report.py'
        if entry.resolve() == adapter.resolve():
            require(adapter.is_file(), '随包 unittest_report.py 缺失')
            return file_digest(adapter)


def entry_input_gaps(root, cid, check):
    gaps = []
    members = {}
    inputs = [safe(root, name) for name in check['inputs']]
    for rel in direct_check_entries(root, check['argv']):
        entry = safe(root, rel)
        covered = any(entry == mapped or (entry.is_file() and mapped.is_file() and entry.samefile(mapped))
                      for mapped in inputs if not mapped.is_dir())
        for mapped in inputs:
            if covered:
                break
            if mapped.is_dir():
                try:
                    if mapped not in members:
                        members[mapped] = {p.resolve() for p in input_files(root, mapped)}
                    covered = entry.resolve() in members[mapped]
                except (HarnessError, OSError, RuntimeError) as exc:
                    gaps.append(f'{cid}: 入口输入目录无法核对: {exc}')
        if not covered:
            gaps.append(f'{cid}: 本地执行入口 {rel} 未纳入inputs；添加该文件或覆盖它的目录，复杂包装及间接依赖仍须显式核对')
    return gaps


def task_write_targets(root, tid):
    """Identify existing aliases, including directories that will gain a new file."""
    task = task_path(root, tid)
    receipts = safe(root, f'.harness/close/{tid}')
    targets = {}
    evidence = safe(root, f'.harness/evidence/{tid}')
    for path in (task, receipts, evidence):
        resolved = path.resolve()
        for ancestor in (resolved, *resolved.parents):
            if not ancestor.is_relative_to(root):
                break
            if ancestor.exists():
                st = ancestor.stat()
                targets[st.st_dev, st.st_ino] = str(path.relative_to(root))
    return targets


def reject_write_target(path, targets):
    if targets:
        st = path.stat()
        conflict = targets.get((st.st_dev, st.st_ino))
        require(conflict is None, f'检查输入 {path} 与当前任务写入路径 {conflict} 冲突；请分离输入和输出')


def doctor(root, c, check_ids=None, task_id=None):
    validate_config(root, c, check_ids)
    gaps, files = [], []
    for role, rel in c['authorities'].items():
        p = safe(root, rel)
        exists = p.is_file()
        files.append({'role': role, 'path': rel, 'exists': exists})
        if not exists or not p.read_text().strip():
            gaps.append(f'{role}: 文件缺失或为空: {rel}')
        elif placeholder(p.read_text()):
            gaps.append(f'{role}: 仍有待填写模板: {rel}')
    if not c.get('confirmation_source'):
        gaps.append('缺少项目规则确认或有效授权来源')
    if not c['checks']:
        gaps.append('尚未配置项目验证命令')
    targets = task_write_targets(root, task_id) if task_id else {}
    if targets:
        for role in ('requirements', 'validation', 'agent_policy'):
            policy = safe(root, c['authorities'][role])
            if policy.is_file():
                try:
                    reject_write_target(policy, targets)
                except HarnessError as exc:
                    gaps.append(f'{role}: {exc}')
    for cid in c['checks'] if check_ids is None else sorted(check_ids):
        gaps.extend(entry_input_gaps(root, cid, c['checks'][cid]))
        for rel in c['checks'][cid]['inputs']:
            source = safe(root, rel)
            if not source.exists():
                gaps.append(f'{cid}: 输入缺失: {rel}')
                continue
            status = safe(root, c['authorities']['status'])
            try:
                members = input_files(root, source, targets) if source.is_dir() else [source]
                for member in members:
                    reject_write_target(member, targets)
                if any(member.resolve() == status.resolve() or
                       (status.exists() and member.samefile(status)) for member in members):
                    gaps.append(f'{cid}: 检查输入 {rel} 包含状态文件 {c["authorities"]["status"]}；状态写回会使证据失效，请分离状态或调整输入来源，不自动排除该输入')
            except (HarnessError, OSError, RuntimeError) as exc:
                gaps.append(f'{cid}: 输入关系无法核对: {rel}: {exc}')
        for role, titles in c['checks'][cid].get('rule_sections', {}).items():
            try:
                rule_sections(safe(root, c['authorities'][role]), titles)
            except (HarnessError, OSError, UnicodeError) as exc:
                gaps.append(f'{cid}: {role} 章节不可用: {exc}')
    navigation = {}
    for rel in set(c['authorities'].values()):
        p = safe(root, rel)
        if not p.is_file():
            continue
        navigation[rel] = set()
        for target, is_image in markdown_targets(p.read_text()):
            try:
                candidate = local_markdown_target(p, target)
            except HarnessError as exc:
                gaps.append(f'{rel}: {exc}')
                continue
            if candidate is None: continue
            if not candidate.exists():
                gaps.append(f'链接缺失: {rel} -> {target}')
            if not is_image:
                navigation[rel].add(candidate.resolve())
    entry = safe(root, c['authorities']['entrypoint'])
    if entry.is_file():
        linked = navigation[c['authorities']['entrypoint']]
        for role in ('agent_policy', 'requirements', 'validation', 'status'):
            target = safe(root, c['authorities'][role]).resolve()
            if target != entry.resolve() and target not in linked:
                gaps.append(f'项目入口未链接 {role}: {c["authorities"][role]}')
    return {'mechanism_version': VERSION, 'files': files, 'gaps': gaps,
            'execution_gates': {'configured': c.get('gates', {}),
                'recommendation': ('已映射共同检查；核对各关口的实际接入、生效和反例，不由配置推断保护到位。' if c.get('gates') else
                                   '未配置本包关口；先核对项目已有CI、提交及交付入口的等效保护，缺少时建议配置受影响检查，不默认启用所有平台或全量治理。'),
                'boundary': '配置存在不证明Git/Codex事件启用、信任或实际触发；须在接入与漏检复查时验证。'},
            'ready': not gaps, 'readiness_kind': 'files_configuration_and_navigation',
            'boundary': 'ready 仅表示文件、配置及导航检查就绪，不等于接入任务完成。规则语义及授权来源由开发 AI 核对。独立平台适配的启用、信任及实际触发需另行验证。'}

def adopt(root, mapping_path=None, apply=False):
    mapping = load(Path(mapping_path)) if mapping_path else {}
    require(isinstance(mapping, dict), '项目映射必须为对象')
    require(isinstance(mapping.get('authorities', {}), dict), 'authorities 必须为对象')
    cp = safe(root, '.harness/project.json')
    if 'check_suggestions' in mapping:
        git_checks = load_packaged_script('git_checks')
        existing = config(root) if cp.exists() else {'checks': {}}
        try:
            git_checks.validated_suggestions({**existing, **mapping})
        except ValueError as exc:
            raise HarnessError(str(exc)) from exc
    if cp.exists():
        c = config(root)
        if mapping_path:
            # Omitted roles retain the project's mapping, not current defaults.
            same = all(c.get(k) == v for k, v in mapping.items() if k != 'authorities')
            same = same and all(role in c['authorities'] and c['authorities'][role] == path
                                for role, path in mapping.get('authorities', {}).items())
            require(same, '已有配置与新映射不同；请先比较并在授权范围内合并，不自动覆盖')
        return {'action': 'reused', **doctor(root, c)}
    authorities = {**DEFAULTS, **mapping.get('authorities', {})}
    if 'validation' not in mapping.get('authorities', {}) and not (root/'TESTING.md').exists():
        candidates = [p for p in ('CONTRIBUTING.md', 'doc/DESIGN-PRINCIPLES.md', 'docs/TESTING.md') if (root/p).exists()]
        require(not candidates, '发现验证规则候选，先明确 validation 映射: ' + ', '.join(candidates))
    c = {'schema_version': 1, 'mechanism_version': VERSION, 'authorities': authorities,
         'confirmation_source': mapping.get('confirmation_source', ''), 'checks': mapping.get('checks', {})}
    for field in ('gates', 'check_suggestions'):
        if field in mapping:
            c[field] = mapping[field]
    unsupported = sorted(set(mapping) - set(c))
    require(not unsupported, '首次接入映射含未支持字段：' + ', '.join(unsupported))
    for key in ('schema_version', 'mechanism_version'):
        require(key not in mapping or mapping[key] == c[key], f'{key} 与新建配置不一致')
    # Validate against the actual project so existing symlink aliases are visible.
    validate_config(root, c)
    def plan():
        paths = {safe(root, rel).resolve() for rel in authorities.values()}
        internal = {safe(root, f'.harness/{name}').resolve()
                    for name in ('project.json', 'lock', 'adoption.json', 'evidence', 'close',
                                 'actions', 'reconciliations', 'migrations', 'reports', 'codex')}
        actions = []
        for role, rel in authorities.items():
            p = safe(root, rel)
            resolved = p.resolve()
            require(not p.exists() or p.is_file(), f'目标不是文件: {rel}')
            require(not any(parent.exists() and not parent.is_dir() for parent in p.parents),
                    f'目标的父路径不是目录: {rel}')
            require(not (set(resolved.parents) & paths), f'职责文件路径互为父子: {rel}')
            require(not any(resolved.is_relative_to(path) or path.is_relative_to(resolved) for path in internal),
                    f'职责目标与执行器存储冲突: {rel}')
            if not p.exists():
                template = PACKAGE/'assets/templates/core'/DEFAULTS.get(role, '')
                require(template.is_file(), f'附加职责 {role} 先创建实际文件再映射')
            actions.append({'role': role, 'path': rel, 'action': 'reused' if p.exists() else 'created'})
        return actions

    actions = plan()
    if not apply:
        return {'action': 'preview', 'files': actions, 'note': '尚未写入；--apply 实际建立缺失文件，随后填写并检查。'}
    with lock(root):
        require(not cp.exists(), '接入配置刚被其他执行者创建，请重新读取')
        actions = plan()
        receipt_path = safe(root, '.harness/adoption.json')
        previous = load(receipt_path) if receipt_path.exists() else {}
        history = list(previous.get('attempts', []))
        if previous:
            history.append({key: value for key, value in previous.items() if key != 'attempts'})
        receipt = {'time': now(), 'files': [], 'ready': False, 'attempts': history}
        write_json(receipt_path, receipt)
        for item in actions:
            p = safe(root, item['path'])
            if not p.exists():
                template = PACKAGE/'assets/templates/core'/DEFAULTS.get(item['role'], '')
                content = template.read_text()
                receipt['pending'] = {**item, 'expected_sha256': digest(content.encode())}
                write_json(receipt_path, receipt)
                atomic(p, content)
                receipt.pop('pending')
            else:
                item['action'] = 'reused'
            receipt['files'].append(item)
            write_json(receipt_path, receipt)
        write_json(cp, c)
    return {'action': 'applied', **doctor(root, c)}

def task_path(root, tid):
    return safe(root, f'docs/tasks/{identifier(tid)}.md')

def read_task(root, tid):
    p = task_path(root, tid)
    require(p.is_file(), f'任务不存在: {tid}')
    body = p.read_text()
    blocks = BLOCK.findall(body)
    require(len(blocks) == 1, '任务必须有且仅有一个 harness-task 数据块')
    try:
        t = json.loads(blocks[0])
    except ValueError as exc:
        raise HarnessError('任务数据块损坏') from exc
    require(isinstance(t, dict), '任务数据块必须是 JSON 对象')
    require(t.get('schema_version') in (1, *STRUCTURED_TASK_VERSIONS) and t.get('id') == tid, '任务版本或 ID 不一致')
    return t, body

def v2_defaults(t):
    t.setdefault('purpose', {})
    t.setdefault('document_sync', {'reviewed': False, 'no_change_reason': '', 'items': []})
    for key in ('decisions', 'changes', 'followups', 'human_items', 'risk_routes'):
        t.setdefault(key, [])
    return t

def human_item_gaps(root, t, required=False):
    """Validate only the information needed for a human decision."""
    gaps, materials = [], {}
    items = t.get('human_items', [])
    if not isinstance(items, list) or (required and not items):
        return ['等待人需要具体问题与材料'], materials
    acceptances = t.get('acceptance', [])
    if not isinstance(acceptances, list) or any(not isinstance(a, dict) or not isinstance(a.get('id'), str) for a in acceptances):
        gaps.append('验收标准结构无效，无法核对待人事项引用')
        acceptance_ids = set()
    else:
        acceptance_ids = {a['id'] for a in acceptances}
    for i, item in enumerate(items):
        label = f'human_items[{i}]'
        if not isinstance(item, dict):
            gaps.append(f'待人事项缺问题或材料: {label} 应为对象')
            continue
        for key in ('id', 'question', 'recommendation'):
            if not isinstance(item.get(key), str) or not item[key].strip():
                gaps.append(f'待人事项缺问题或材料: {label}.{key} 应为非空字符串')
        paths = item.get('materials')
        if not isinstance(paths, list) or not paths:
            gaps.append(f'待人事项缺问题或材料: {label}.materials 应为非空路径数组')
        else:
            for j, path in enumerate(paths):
                path_label = f'{label}.materials[{j}]'
                if not isinstance(path, str) or not path.strip():
                    gaps.append(f'待人事项缺问题或材料: {path_label} 应为非空路径字符串')
                    continue
                try:
                    materials[path] = material_digest(root, path, t['id'], source_kind(root, path, t['id']))
                except (HarnessError, OSError) as exc:
                    gaps.append(f'{path_label}: {exc}')
        acceptance_id = item.get('acceptance_id')
        if acceptance_id is not None:
            if not isinstance(acceptance_id, str) or not acceptance_id.strip():
                gaps.append(f'{label}.acceptance_id 应为验收 ID 或 null')
            elif acceptance_id not in acceptance_ids:
                gaps.append(f'待人事项引用未知验收: {label}.acceptance_id')
    return gaps, materials

def record_gaps(root, t):
    if t['schema_version'] == 1:
        return [], {}
    gaps, materials = human_item_gaps(root, t)
    def check(condition, message):
        if not condition: gaps.append(message)
    def material(rel):
        materials[rel] = material_digest(root, rel, t['id'], source_kind(root, rel, t['id']))
    try:
        purpose = t['purpose']
        check(isinstance(purpose.get('user_outcome', t['goal']), str) and bool(purpose.get('user_outcome', t['goal']).strip()), '缺少用户结果')
        if purpose.get('stage_ref'): material(purpose['stage_ref'])
        sync = t['document_sync']
        check(sync.get('reviewed') is True, '文档影响尚未审阅')
        items = sync.get('items', [])
        require(isinstance(items, list), '同步事项必须为数组')
        if not items: check(bool(sync.get('no_change_reason', '').strip()), '无文档变化需要理由')
        covered, ids = set(), set()
        for item in items:
            identifier(item.get('id'));check(item['id'] not in ids, '同步 ID 重复');ids.add(item['id'])
            require(isinstance(item.get('decision_ids'), list), '缺少关联决定列表')
            covered.update(item['decision_ids'])
            check(item.get('status') in ('updated', 'not_needed'), f'{item["id"]}: 同步待处理')
            check(bool(item.get('reason', '').strip()), f'{item["id"]}: 缺少处置理由')
            if item.get('status') == 'updated': material(item['path'])
        decision_ids = set()
        for d in t['decisions']:
            identifier(d.get('id'));check(d['id'] not in decision_ids, '决定 ID 重复');decision_ids.add(d['id'])
            check(d.get('kind') in ('confirmed','authorized','candidate','rejected','observation'), '决定分类无效')
            check(bool(d.get('summary')) and bool(d.get('source')), '决定缺来源或含义')
            if d.get('kind') in ('confirmed', 'authorized') and d.get('rule_ref'):
                material(d['rule_ref']);check(d['id'] in covered, f'{d["id"]}: 规则决定未关联同步处置')
        check(covered <= decision_ids, '同步引用未知决定')
    except (HarnessError, KeyError, TypeError, AttributeError, OSError) as exc:
        gaps.append(f'任务处置无效: {exc}')
    for i, item in enumerate(t['changes']):
        label = f'changes[{i}]'
        path = item.get('path')
        if not isinstance(path, str) or not path.strip():
            gaps.append(f'{label}.path 应为非空项目相对路径')
        else:
            try:
                safe(root, path)
            except (HarnessError, OSError) as exc:
                gaps.append(f'{label}.path: {exc}')
        if not isinstance(item.get('summary'), str) or not item['summary'].strip():
            gaps.append(f'{label}.summary 应为非空字符串')
    for i, item in enumerate(t['followups']):
        label = f'followups[{i}]'
        for key in ('id', 'summary', 'owner', 'trigger', 'source'):
            if not isinstance(item.get(key), str) or not item[key].strip():
                gaps.append(f'{label}.{key} 应为非空字符串')
    for i, item in enumerate(t['risk_routes']):
        label = f'risk_routes[{i}]'
        if item.get('kind') not in ('experiment', 'recovery', 'side_effect', 'incident'):
            gaps.append(f'风险分类无效: {label}.kind')
        if type(item.get('applicable')) is not bool:
            gaps.append(f'{label}.applicable 应为布尔值')
        if not isinstance(item.get('reason'), str) or not item['reason'].strip():
            gaps.append(f'{label}.reason 应为非空字符串')
        record_ref = item.get('record_ref')
        if record_ref is not None and not isinstance(record_ref, str):
            gaps.append(f'{label}.record_ref 应为项目相对路径或 null')
        elif item.get('applicable') is True:
            if not record_ref or not record_ref.strip():
                gaps.append(f'{label}.record_ref 适用时必须指向非空材料')
            else:
                try:
                    material(record_ref)
                except (HarnessError, OSError) as exc:
                    gaps.append(f'{label}.record_ref: {exc}')
    return gaps, materials

def migrate_task(root, c, tid, apply=False):
    with lock(root) if apply else contextlib.nullcontext():
        t, body = read_task(root, tid)
        if t['schema_version'] in STRUCTURED_TASK_VERSIONS: return {'applied': False, 'reason': f'already_v{t["schema_version"]}'}
        original = task_path(root, tid).read_bytes()
        candidate = v2_defaults(dict(t));candidate['schema_version'] = 2
        result = {'applied': False, 'candidate': candidate, 'gaps': record_gaps(root, candidate)[0]}
        if apply:
            # UUID prevents overwriting even when the same original is migrated twice.
            backup = f'.harness/migrations/{tid}-{uuid.uuid4().hex}.md'
            atomic(safe(root, backup), original.decode())
            candidate['migration'] = {'backup': backup, 'sha256': digest(original), 'from': 1}
            write_task(root, c, candidate, body)
            result.update(applied=True, backup=backup)
        return result

def task_structure_errors(t):
    """Reject malformed new v2 items while leaving unfinished drafts writable."""
    errors = []
    def field(item, key, label, kind):
        if key not in item:
            errors.append(f'{label}.{key} 缺失')
        elif not isinstance(item[key], kind):
            errors.append(f'{label}.{key} 类型无效')
    def item_id(item, label):
        try:
            return identifier(item.get('id'), f'{label}.id')
        except HarnessError as exc:
            errors.append(str(exc))
            return None
    decision_ids = set()
    for i, item in enumerate(t['decisions']):
        label = f'decisions[{i}]'
        did = item_id(item, label)
        if did in decision_ids:
            errors.append(f'{label}.id 重复: {did}')
        if did is not None:
            decision_ids.add(did)
        field(item, 'kind', label, str)
        if isinstance(item.get('kind'), str) and item['kind'] not in ('confirmed', 'authorized', 'candidate', 'rejected', 'observation'):
            errors.append(f'{label}.kind 分类无效')
        for key in ('source', 'summary'):
            field(item, key, label, str)
        if item.get('rule_ref') is not None and not isinstance(item['rule_ref'], str):
            errors.append(f'{label}.rule_ref 须为路径字符串或 null')
    sync = t['document_sync']
    if 'reviewed' in sync and type(sync['reviewed']) is not bool:
        errors.append('document_sync.reviewed 须为布尔值')
    if 'no_change_reason' in sync and not isinstance(sync['no_change_reason'], str):
        errors.append('document_sync.no_change_reason 须为字符串')
    items = sync.get('items', [])
    if not isinstance(items, list):
        errors.append('document_sync.items 须为数组')
    else:
        sync_ids = set()
        for i, item in enumerate(items):
            label = f'document_sync.items[{i}]'
            if not isinstance(item, dict):
                errors.append(f'{label} 应为对象')
                continue
            sid = item_id(item, label)
            if sid in sync_ids:
                errors.append(f'{label}.id 重复: {sid}')
            if sid is not None:
                sync_ids.add(sid)
            field(item, 'decision_ids', label, list)
            if isinstance(item.get('decision_ids'), list):
                for j, decision_id in enumerate(item['decision_ids']):
                    try:
                        identifier(decision_id, f'{label}.decision_ids[{j}]')
                    except HarnessError as exc:
                        errors.append(str(exc))
            for key in ('path', 'status', 'reason'):
                field(item, key, label, str)
            if isinstance(item.get('status'), str) and item['status'] not in ('pending', 'updated', 'not_needed'):
                errors.append(f'{label}.status 须为 pending、updated 或 not_needed')
    return errors

def update_task(root, c, tid, candidate):
    require(isinstance(candidate, dict), '任务更新快照必须是 JSON 对象')
    with lock(root):
        t, body = read_task(root, tid)
        require(t['schema_version'] in STRUCTURED_TASK_VERSIONS, '旧任务先 migrate-task')
        require(candidate.get('updated_at') == t['updated_at'],
                f'任务已变化，请重新读取；运行 resume {tid} 取得当前 task，基于它重新应用本次修改后 update，不只替换 updated_at')
        for key in ('id','schema_version','state','created_at','migration','review_source','review_sha256','review_kind','review_record_sha256','review_inputs_sha256'):
            guidance = (f'保留当前 state 可更新内容（包括 blocked）；需继续执行验证时，核对现场后运行 resume {tid} --activate'
                        if key == 'state' else '重新读取当前 task，保留该管理字段，仅应用本次内容修改')
            require(candidate.get(key) == t.get(key), f'不能通过 update 改变 {key}；{guidance}')
        validate_task(candidate, c)
        errors = task_structure_errors(candidate)
        require(not errors, '任务结构无效: ' + '；'.join(errors))
        write_task(root, c, candidate, body)
        return candidate

def human_summary(t, assessment):
    return {'updated_at': t.get('updated_at'), 'user_outcome': t.get('purpose', {}).get('user_outcome', t['goal']),
            'next_action': t['next_action'], 'next_reason': t.get('next_reason'),
            'human_items': t.get('human_items', []), 'gaps': assessment['gaps'],
            'evidence_conditions_met': assessment['conditions_met'],
            'note': '说明由开发 AI 记录；检查条件满足不代表语义或人的确认真实。'}

def contract(t):
    result = {k: t[k] for k in ('id', 'goal', 'scope', 'authorization', 'acceptance')}
    if t.get('scan_required'):
        result['scan_required'] = True
    return result

def review_record(t):
    managed = {'state', 'updated_at', 'next_action', 'next_reason',
               'review_source', 'review_sha256', 'review_kind', 'review_record_sha256', 'review_inputs_sha256'}
    return {k: v for k, v in t.items() if k not in managed}

def source_kind(root, rel, tid):
    return 'task_body' if safe(root, rel).resolve() == task_path(root, tid).resolve() else 'file'

def material_digest(root, rel, tid, kind='file'):
    p = safe(root, rel)
    require(p.is_file(), f'材料缺失或为空: {rel}')
    require(kind in ('file', 'task_body'), '材料指纹类型无效')
    if kind == 'task_body':
        require(p.resolve() == task_path(root, tid).resolve(), '任务正文材料对象不匹配')
        body = p.read_text()
        require(len(BLOCK.findall(body)) == 1, '任务正文必须有唯一数据块')
        content = BLOCK.sub('', body, count=1).encode()
    else:
        content = p.read_bytes()
    require(bool(content.strip()), f'材料缺失或为空: {rel}')
    return digest(content)

def read_run(root, tid, directory):
    for name in ('summary.json', 'summary.sha256', 'output.log', 'test-report.json'):
        safe(root, str((directory/name).relative_to(root)))
    p = directory/'summary.json'
    rec = load(p)
    require(isinstance(rec, dict), '执行回执必须是 JSON 对象')
    require(rec.get('task_id') == tid and rec.get('run_id') == directory.name, 'RUN 对象不匹配')
    if rec.get('schema_version') == 2:
        require(rec.get('receipt_sha256') == digest({k:v for k,v in rec.items() if k != 'receipt_sha256'}), '执行回执校验和不符')
    else:
        require(rec.get('schema_version') == 1, '未知 RUN 版本')
        require((directory/'summary.sha256').read_text().strip() == digest(p.read_bytes()), '执行回执校验和不符')
    return rec

def run_snapshot(root, directory):
    require(directory.is_dir(), 'RUN 目录不存在')
    return digest({str(p.relative_to(directory)): digest(p.read_bytes()) for p in input_files(root, directory)})

def reconcile_run(root, c, tid, runid, outcome, source, damaged=False):
    """Append a checked disposition. It never rewrites a RUN or supplies a pass."""
    identifier(runid)
    require(outcome in ('finished', 'stopped'), '未知结局不能解除在途缺口')
    with lock(root):
        t, _ = read_task(root, tid)
        require(t['schema_version'] in STRUCTURED_TASK_VERSIONS, '旧任务先 migrate-task')
        directory = safe(root, f'.harness/evidence/{tid}/{runid}')
        p = safe(root, str((directory/'summary.json').relative_to(root)))
        if damaged:
            try:
                read_run(root, tid, directory)
            except (HarnessError, OSError, ValueError):
                pass
            else:
                raise HarnessError('回执完整，不能按损坏处置；在途执行使用普通 reconcile-run')
            run_hash = run_snapshot(root, directory)
        else:
            rec = read_run(root, tid, directory)
            require(rec.get('overall_status') == 'running', '只处置未结束的历史 RUN；已结束结果保留原样')
            run_hash = digest(p.read_bytes())
        require(safe(root, source).resolve() != safe(root, c['authorities']['status']).resolve(), '状态摘要不能作为现场核对材料')
        kind = source_kind(root, source, tid)
        result = {'schema_version': 2 if damaged else 1, 'task_id': tid, 'run_id': runid,
                  'run_sha256': run_hash, 'outcome': outcome,
                  'source': source, 'source_kind': kind,
                  'source_sha256': material_digest(root, source, tid, kind), 'time': now()}
        if damaged:
            result['kind'] = 'damaged'
        stamp = registration_stamp(root, tid)
        result['registered_at'] = stamp
        result['sha256'] = digest({k: v for k, v in result.items() if k != 'sha256'})
        name = stamp + '-' + uuid.uuid4().hex
        rel = f'.harness/reconciliations/{tid}/{runid}/{name}.json'
        write_json(safe(root, rel), result)
        return {'receipt': rel, **result}

def resolved_run(root, tid, runid, summary_path):
    base = safe(root, f'.harness/reconciliations/{tid}/{runid}')
    receipts = sorted(base.glob('*.json'))
    if not receipts:
        return None
    safe(root, str(summary_path.relative_to(root)))
    p = safe(root, str(receipts[-1].relative_to(root)))
    r = load(p)
    require(isinstance(r, dict), '在途处置必须是 JSON 对象')
    require(r.get('sha256') == digest({k:v for k,v in r.items() if k != 'sha256'}), '在途处置校验和不符')
    damaged = r.get('schema_version') == 2 and r.get('kind') == 'damaged'
    require((r.get('schema_version') == 1 or damaged) and r.get('task_id') == tid and r.get('run_id') == runid, '在途处置对象不匹配')
    require(r.get('outcome') in ('finished', 'stopped'), '在途处置结局仍未知')
    current = run_snapshot(root, summary_path.parent) if damaged else digest(summary_path.read_bytes())
    require(r.get('run_sha256') == current, '在途处置与原 RUN 不符')
    require(r.get('source_sha256') == material_digest(root, r.get('source'), tid, r.get('source_kind')), '现场核对材料已改变，需重新核对在途处置')
    require(isinstance(r.get('time'), str), '处置时间缺失')
    require(dt.datetime.fromisoformat(r['time']).tzinfo is not None, '处置时间须含时区')
    return r

def validate_task(t, c):
    require(t.get('schema_version') in (1, *STRUCTURED_TASK_VERSIONS), '未知任务版本')
    require('scan_required' not in t or type(t['scan_required']) is bool, 'scan_required 须为布尔值')
    if t['schema_version'] in STRUCTURED_TASK_VERSIONS:
        require(all(isinstance(t.get(k), list) and all(isinstance(x, dict) for x in t[k]) for k in ('decisions','changes','followups','human_items','risk_routes')), 'v2记录列表无效')
        require(isinstance(t.get('purpose'), dict) and isinstance(t.get('document_sync'), dict), 'v2目标与同步字段缺失')
    for key in ('goal', 'scope', 'authorization', 'next_action'):
        nonempty(t.get(key), key)
    acs = t.get('acceptance')
    require(isinstance(acs, list) and acs, '必须有验收标准')
    seen = set()
    for i, ac in enumerate(acs):
        require(isinstance(ac, dict), f'acceptance[{i}] 应为对象')
        identifier(ac.get('id'), f'acceptance[{i}].id')
        require(ac['id'] not in seen, '验收标准 ID 重复')
        seen.add(ac['id'])
        nonempty(ac.get('text'), '验收标准')
        checks = ac.get('checks')
        require(isinstance(checks, list) and checks, f'acceptance[{i}].checks 必须为非空检查数组；人工材料也需检查存在')
        require(all(isinstance(x, str) for x in checks) and len(set(checks)) == len(checks), f'acceptance[{i}].checks 须为不重复的检查ID数组')
        require(all(x in c['checks'] for x in checks), '验收标准引用未知检查')
        require(type(ac.get('human_required', False)) is bool, 'human_required 必须为布尔值')
        if 'artifact_paths' in ac:
            paths = ac['artifact_paths']
            require(t['schema_version'] == 3 and ac.get('human_required') is True,
                    f'{ac["id"]}: artifact_paths 仅用于 v3 必需人工验收项')
            require(isinstance(paths, list) and paths and all(isinstance(p, str) and p.strip() for p in paths)
                    and len(set(paths)) == len(paths), f'{ac["id"]}: artifact_paths 须为非空、不重复的项目内文件路径')
    if t['schema_version'] == 3:
        require(any('artifact_paths' in ac for ac in acs), 'v3 需要至少一项产物绑定验收')


def artifact_snapshot(root, c, tid, paths):
    files, identities = {}, set()
    status = safe(root, c['authorities']['status'])
    targets = task_write_targets(root, tid)
    for rel in paths:
        path = safe(root, rel)
        require(path.is_file(), f'验收产物缺失或非文件: {rel}')
        require(not status.exists() or not path.samefile(status), f'状态摘要不能作为验收产物: {rel}')
        reject_write_target(path, targets)
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        require(identity not in identities, f'验收产物路径指向重复文件: {rel}')
        identities.add(identity)
        files[rel] = file_digest(path)
    return files

def protect_task_aliases(root, c, t):
    # An atomic replacement would detach a selected hard link, making a retry
    # see an apparently independent input containing the obsolete task bytes.
    task = task_path(root, t['id'])
    if not task.exists() or (task.stat().st_nlink == 1 and not task.is_symlink()):
        return
    paths = {c['authorities'][role] for role in ('requirements', 'validation', 'agent_policy')}
    for cid in task_check_ids(t):
        paths.update(c['checks'][cid]['inputs'])
    for rel in paths:
        source = safe(root, rel)
        for member in input_files(root, source) if source.is_dir() else [source]:
            if member.is_file() and member.samefile(task) and (task.is_symlink() or member.resolve() != task.resolve()):
                raise HarnessError(f'任务写回会拆开检查输入别名 {rel} 与 {t["id"]}；先分离输入再重试')


def write_task(root, c, t, body):
    protect_task_aliases(root, c, t)
    t['updated_at'] = now()
    newblock = '```harness-task\n' + json.dumps(t, ensure_ascii=False, indent=2) + '\n```'
    updated = BLOCK.sub(lambda _: newblock, body, count=1)
    sp, prior = render_status(root, c, t)
    atomic(task_path(root, t['id']), updated)
    try:
        atomic(sp, prior)
    except (HarnessError, OSError) as exc:
        raise TaskCommittedError(t, exc) from exc

def sync_status(root, c, tid):
    with lock(root):
        t, _ = read_task(root, tid)
        sp, content = render_status(root, c, t)
        atomic(sp, content)
        return {'task_id': tid, 'task_state': t['state'], 'updated_at': t.get('updated_at'),
                'status_synced': True, 'status_path': str(sp.relative_to(root))}

def render_status(root, c, t):
    sp = safe(root, c['authorities']['status'])
    task = task_path(root, t['id'])
    require(sp.resolve() != task.resolve() and
            not (sp.is_file() and task.is_file() and sp.samefile(task)),
            'status 与当前任务记录冲突；请映射独立状态文件')
    prior = sp.read_text() if sp.exists() else '# 当前工作入口\n'
    rel = os.path.relpath(task_path(root, t['id']), sp.parent)
    section = f'{START}\n当前任务：[{t["id"]}]({rel})\n\n目标：{t["goal"]}\n\n任务执行状态：{TASK_STATE_LABELS.get(t["state"], t["state"])}\n\n下一动作：{t["next_action"]}\n\n详细验收、验证和人工验收以任务记录为准。\n{END}'
    if t.get('schema_version') in STRUCTURED_TASK_VERSIONS:
        snapshot = human_summary(t, assess(root, c, t))
        extra = [f'更新于：{t["updated_at"]}']
        if snapshot['user_outcome'] != t['goal']:
            extra.append(f'用户结果：{snapshot["user_outcome"] or "未填写"}')
        extra.append('当前检查：' + ('条件满足' if snapshot['evidence_conditions_met'] else '存在缺口'))
        if snapshot['next_reason']: extra.append(f'下一步原因：{snapshot["next_reason"]}')
        extra.extend('缺口：' + x for x in snapshot['gaps'])
        extra.extend(f'待人判断：{x.get("question")}；建议：{x.get("recommendation")}；材料：{x.get("materials")}' for x in snapshot['human_items'])
        section = section.replace(END, '\n'.join(extra) + '\n' + END)
    if START in prior or END in prior:
        require(prior.count(START) == 1 and prior.count(END) == 1 and prior.index(START) < prior.index(END), '状态托管区损坏，请先修复')
        prior = prior[:prior.index(START)] + section + prior[prior.index(END)+len(END):]
    else:
        prior = prior.rstrip() + '\n\n' + section + '\n'
    return sp, prior

def begin(root, c, spec):
    require(isinstance(spec, dict), '任务规格必须是 JSON 对象')
    t = dict(spec)
    identifier(t.get('id'), 'id')
    version = spec.get('schema_version', 2)
    require(version in STRUCTURED_TASK_VERSIONS, '新建任务使用 schema_version=2 或 3；旧任务显式迁移')
    t.update(schema_version=version, state='in_progress', created_at=now(), human_acceptance={})
    v2_defaults(t)
    common = set(c.get('gates', {}).get('task', []))
    if common:
        common -= task_check_ids(t)
    if common:
        identity = 'PROJECT-GATES'
        while identity in {x.get('id') for x in t['acceptance']}:
            identity += '-1'
        t['acceptance'] = [*t['acceptance'], {'id': identity, 'text': '项目已配置的共同任务检查通过且证据有效',
                                            'checks': sorted(common), 'human_required': False}]
    validate_task(t, c)
    errors = task_structure_errors(t)
    require(not errors, '任务结构无效: ' + '；'.join(errors))
    with lock(root):
        gaps = doctor(root, c, task_check_ids(t), t['id'])['gaps']
        require(not gaps, '任务前置未就绪：' + '；'.join(gaps))
        require(not task_path(root, t['id']).exists(), '任务已存在；使用 resume，不覆盖')
        write_task(root, c, t, '# ' + t['id'] + '\n\n```harness-task\n{}\n```\n\n## 执行事实与决定\n\n任务建立。实施后在此记录实际差异、决定及后续事项。\n')
    return t

def input_files(root, directory, write_targets=None):
    """Follow project-local directory aliases without silently losing dependencies."""
    files, pending = [], [(directory, frozenset())]
    visited_directories = set()
    while pending:
        current, ancestors = pending.pop()
        try:
            resolved = safe(root, str(current.relative_to(root))).resolve()
        except (RuntimeError, OSError) as exc:
            raise HarnessError(f'输入目录无法解析: {current.relative_to(root)}: {exc}') from exc
        require(resolved not in ancestors, f'输入目录存在符号链接循环: {current.relative_to(root)}')
        if write_targets:
            visited_directories.add(resolved)
        lineage = ancestors | {resolved}
        for child in current.iterdir():
            if child.name in ('__pycache__', '.DS_Store'):
                continue
            safe(root, str(child.relative_to(root)))
            require(child.exists(), f'相关输入缺失或链接失效: {child.relative_to(root)}')
            if child.is_dir():
                pending.append((child, lineage))
            elif child.is_file():
                files.append(child)
    # Diagnose invalid or cyclic inputs before comparing legal directory aliases.
    for visited in sorted(visited_directories):
        reject_write_target(visited, write_targets)
    return sorted(files)


def rule_sections(path, titles):
    """Compatibility entrypoint retaining HarnessError for existing consumers."""
    try:
        return markdown_support.rule_sections(path, titles)
    except markdown_support.MarkdownError as exc:
        raise HarnessError(str(exc)) from exc

def test_counts_pass(counts, chk):
    require(isinstance(counts, dict), '计数报告必须是 JSON 对象')
    require(all(type(counts.get(k)) is int and counts[k] >= 0 for k in ('total', 'failed', 'errors', 'skipped')), '计数报告字段无效')
    require(counts['failed'] + counts['errors'] + counts['skipped'] <= counts['total'], '计数报告不一致')
    require(counts['total'] > counts['skipped'] and counts['failed'] == 0 and counts['errors'] == 0, '零测试、全跳过、失败或异常不能通过')
    if counts['skipped']:
        skipped = counts.get('skipped_tests')
        require(isinstance(skipped, list) and all(isinstance(x, str) and x for x in skipped)
                and len(skipped) == counts['skipped'] and len(set(skipped)) == len(skipped), '跳过用例身份缺失或与计数不一致')
        require(set(skipped) <= set(chk.get('optional_tests', [])), '存在未预先列为可选的必需测试跳过')
    elif 'skipped_tests' in counts:
        require(counts['skipped_tests'] == [], '跳过用例身份与零跳过计数不一致')

def fingerprints(root, c, t, cid):
    chk = c['checks'][cid]
    entry_gaps = entry_input_gaps(root, cid, chk)
    require(not entry_gaps, '；'.join(entry_gaps))
    paths = set(chk['inputs']) | {c['authorities'][k] for k in ('requirements', 'validation', 'agent_policy')}
    explicit = set()
    targets = task_write_targets(root, t['id'])
    for rel in chk['inputs']:
        p = safe(root, rel)
        try:
            members = input_files(root, p, targets) if p.is_dir() else [p]
            for member in members:
                if member.exists():
                    reject_write_target(member, targets)
                explicit.add(member.resolve())
        except HarnessError as exc:
            raise HarnessError(f'{cid}: {exc}') from exc
    scoped = {}
    for role in ('requirements', 'validation', 'agent_policy'):
        path = safe(root, c['authorities'][role]).resolve()
        if path.is_file():
            reject_write_target(path, targets)
        titles = chk.get('rule_sections', {}).get(role)
        if path not in scoped:
            scoped[path] = titles
        elif scoped[path] is not None:
            scoped[path] = sorted(set(scoped[path]) | set(titles)) if titles is not None else None
    files, file_modes = {}, {}
    for rel in sorted(paths):
        p = safe(root, rel)
        require(p.exists(), f'相关输入缺失: {rel}')
        if p.is_dir():
            members = input_files(root, p)
            files[rel + '/'] = [str(x.relative_to(root)) for x in members]
        else:
            members = [p]
        for x in members:
            safe(root, str(x.relative_to(root)))
            titles = scoped.get(x.resolve()) if x.resolve() not in explicit else None
            files[str(x.relative_to(root))] = digest(rule_sections(x, titles) if titles else x.read_bytes())
            file_modes[str(x.relative_to(root))] = x.stat().st_mode & 0o111
    environment = {'python': sys.version, 'platform': sys.platform}
    environment.update({k: digest(os.environ.get(k)) for k in chk.get('environment', [])})
    check_contract = contract(t)
    if chk.get('independent_acceptance'):
        check_contract['acceptance'] = [ac for ac in t['acceptance'] if cid in ac['checks']]
    result = {'files': files, 'file_modes': file_modes, 'environment': environment, 'check': digest(chk),
            'contract': digest(check_contract), 'confirmation': digest(c.get('confirmation_source')),
            'runner': digest({'harness': file_digest(Path(__file__)),
                              'markdown_support': file_digest(Path(markdown_support.__file__))})}
    adapter = packaged_adapter_identity(root, chk['argv'])
    if adapter is not None:
        result['packaged_adapter'] = adapter
    scan = scan_coverage.evaluate(root, task_path(root, t['id']))
    if scan['present']:
        result['scan'] = scan['fingerprint']
        result['scan_runner'] = digest((PACKAGE/'scripts/scan_coverage.py').read_bytes())
    return result

def seal(root, run, rec):
    require(rec.get('schema_version') == 2, '新写入 RUN 须为 v2；历史回执不改写')
    payload = {k:v for k,v in rec.items() if k != 'receipt_sha256'}
    write_json(safe(root, run + '/summary.json'), {**payload, 'receipt_sha256': digest(payload)})

def stop_process_group(proc):
    """Bound cleanup of this execution's group, including descendants of an exited leader."""
    try:
        for signum in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, signum)
            except ProcessLookupError:
                proc.poll()
                return None
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                proc.poll()  # Reap the leader, but do not confuse its exit with group exit.
                try:
                    os.killpg(proc.pid, 0)
                except ProcessLookupError:
                    proc.poll()
                    return None
                except PermissionError:
                    # An exiting group can briefly be unqueryable on macOS.
                    # Retry within the deadline; EPERM never proves it stopped.
                    pass
                time.sleep(0.05)
        return '清理时限内未确认进程组消失'
    except (OSError, KeyboardInterrupt) as exc:
        return str(exc) or '清理被再次中断'

def execute_process(root, argv, env, timeout, logpath, rec, on_started):
    """Shared foreground process lifecycle for checks and dependent actions."""
    proc = None
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        with logpath.open('wb') as log:
            try:
                proc = subprocess.Popen(argv, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                rec['child_pid'] = proc.pid
                on_started(rec)
                rec['exit_code'] = proc.wait(timeout=timeout)
                rec['overall_status'] = 'passed' if rec['exit_code'] == 0 else 'failed'
                # A foreground check must finish its own group before sealing output.
                try:
                    os.killpg(proc.pid, 0)
                except ProcessLookupError:
                    group_finished = True
                except OSError:
                    # A failed probe (including EPERM) cannot establish completion.
                    group_finished = False
                else:
                    group_finished = False
                if not group_finished:
                    rec['overall_status'] = 'running'
                    rec['reason'] = 'descendants_after_parent_exit；本次进程组停止状态未知'
                    cleanup_error = stop_process_group(proc)
                    if cleanup_error is None:
                        rec['overall_status'] = 'interrupted'
                        rec['reason'] = 'descendants_after_parent_exit'
                    else:
                        rec['reason'] += '：' + cleanup_error
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                reason = 'timeout' if isinstance(exc, subprocess.TimeoutExpired) else 'signal_or_interrupt'
                rec['overall_status'] = 'running'
                rec['reason'] = reason + '；本次进程组停止状态未知，先核对现场再追加处置'
                if proc is not None:
                    cleanup_error = stop_process_group(proc)
                    rec['exit_code'] = proc.returncode
                    if cleanup_error is None:
                        rec['overall_status'] = 'interrupted'
                        rec['reason'] = reason
                    else:
                        rec['reason'] += '：' + cleanup_error
            except (OSError, HarnessError) as exc:
                rec['overall_status'] = 'error'
                rec['reason'] = str(exc)
                if proc is not None:
                    cleanup_error = stop_process_group(proc)
                    rec['exit_code'] = proc.returncode
                    if cleanup_error is not None:
                        rec['overall_status'] = 'running'
                        rec['reason'] += '；停止状态未知：' + cleanup_error
    finally:
        signal.signal(signal.SIGTERM, previous)


def verify(root, c, tid, cid):
    identifier(cid)
    with lock(root):
        t, _ = read_task(root, tid)
        if c is None:
            c = config(root, task_check_ids(t))
        validate_task(t, c)
        require(t['schema_version'] in STRUCTURED_TASK_VERSIONS, '旧任务继续执行前须 migrate-task')
        require(t['state'] == 'in_progress',
                f'任务须为进行中；暂停或结束后先显式恢复并核对范围；核对现场后运行 resume {tid} --activate，再执行 verify')
        require(cid in {x for ac in t['acceptance'] for x in ac['checks']}, '检查不在当前任务验收范围')
        chk = c['checks'][cid]
        initial = fingerprints(root, c, t, cid)
        stamp = registration_stamp(root, tid)
        runid = 'RUN-' + stamp + '-' + uuid.uuid4().hex[:8]
        run = f'.harness/evidence/{tid}/{runid}'
        rec = {'schema_version': 2, 'task_id': tid, 'run_id': runid, 'check_id': cid,
               'started_at': now(), 'registered_at': stamp, 'finished_at': None, 'argv': chk['argv'], 'cwd': str(root),
               'overall_status': 'running', 'verification_status': 'unverified', 'exit_code': None,
               'inputs': initial, 'validity': 'indeterminate', 'counts': None, 'reason': '', 'pid': os.getpid()}
        safe(root, run).mkdir(parents=True, exist_ok=False)
        seal(root, run, rec)
    env = os.environ.copy()
    env['AI_PROJECT_HARNESS_REPORT'] = str(safe(root, run + '/test-report.json'))
    env['AI_PROJECT_HARNESS_OPTIONAL_TESTS'] = json.dumps(chk.get('optional_tests', []))
    try:
        execute_process(root, chk['argv'], env, chk.get('timeout', 300),
                        safe(root, run + '/output.log'), rec, lambda value: seal(root, run, value))
        if chk['kind'] == 'tests' and rec['overall_status'] in ('passed', 'failed'):
            try:
                counts = load(safe(root, run + '/test-report.json'))
                require(isinstance(counts, dict), '计数报告必须是 JSON 对象')
                require(all(type(counts.get(k)) is int and counts[k] >= 0 for k in ('total', 'failed', 'errors', 'skipped')), '计数报告字段无效')
                require(counts['failed'] + counts['errors'] + counts['skipped'] <= counts['total'], '计数报告不一致')
                rec['counts'] = counts
                if (counts['total'] == 0 or counts['skipped'] == counts['total']) and rec['exit_code'] == 0:
                    rec['overall_status'] = 'skipped'
                else:
                    try:
                        test_counts_pass(counts, chk)
                    except HarnessError as exc:
                        rec['overall_status'] = 'failed'
                        rec['reason'] = str(exc)
                rec['report_sha256'] = digest(safe(root, run + '/test-report.json').read_bytes())
            except HarnessError as exc:
                rec['overall_status'] = 'error'
                rec['reason'] = str(exc)
        try:
            current_t, _ = read_task(root, tid)
            rec['validity'] = 'valid' if fingerprints(root, config(root, task_check_ids(current_t)), current_t, cid) == initial else 'invalidated'
        except HarnessError as exc:
            rec['validity'] = 'indeterminate'
            rec['reason'] += str(exc)
        rec['verification_status'] = 'verified' if rec['overall_status'] == 'passed' and rec['validity'] == 'valid' else 'unverified'
    finally:
        rec['finished_at'] = None if rec['overall_status'] == 'running' else now()
        logpath = safe(root, run + '/output.log')
        rec['log_sha256'] = file_digest(logpath) if logpath.exists() else None
        seal(root, run, rec)
    return {'run': run, **rec}

def gate_inputs(root, c, ids):
    """Same declared inputs, without creating a synthetic task or acceptance state."""
    paths = {'.harness/project.json', *c['authorities'].values()}
    for cid in ids:
        entry_gaps = entry_input_gaps(root, cid, c['checks'][cid])
        require(not entry_gaps, '；'.join(entry_gaps))
        paths.update(c['checks'][cid]['inputs'])
    files = {}
    for rel in sorted(paths):
        p = safe(root, rel)
        require(p.exists(), '检查入口输入缺失: ' + rel)
        members = input_files(root, p) if p.is_dir() else [p]
        if p.is_dir():
            files[rel + '/'] = [str(x.relative_to(root)) for x in members]
        for member in members:
            files[str(member.relative_to(root))] = {'sha256': file_digest(member),
                                                   'mode': member.stat().st_mode & 0o111}
    for cid in ids:
        adapter = packaged_adapter_identity(root, c['checks'][cid]['argv'])
        if adapter is not None:
            files[f'@packaged_adapter/{cid}'] = {'sha256': adapter}
    return paths, files

def gate(root, stage, source='worktree', ref=None):
    """Run configured checks on the actual worktree/index/commit, not on old RUNs."""
    require(stage in ('task', 'commit', 'delivery'), '未知检查关口')
    require((stage == 'task' and source == 'worktree' and ref is None)
            or (stage == 'commit' and source == 'index' and ref is None)
            or (stage == 'delivery' and source == 'commit' and isinstance(ref, str) and ref),
            'task使用worktree；commit使用index；delivery使用commit并明确--ref')
    require(os.environ.get('AI_SDLC_GATE_ROOT') != str(root), '同一项目检查不能递归调用gate')
    snapshot_tool = load_packaged_script('evidence_snapshot')
    identity, selected = None, None
    if source == 'worktree':
        c = load(safe(root, '.harness/project.json'))
    else:
        initial = snapshot_tool.snapshot(root, source, ['.harness/project.json'], ref)
        identity = initial['identity']
        c = json.loads(snapshot_tool.git(root, 'show', identity + ':.harness/project.json'))
    require(isinstance(c, dict), '项目配置必须为对象')
    require(isinstance(c.get('gates', {}), dict), 'gates须为对象')
    ids = c.get('gates', {}).get(stage, [])
    require(isinstance(ids, list) and ids, f'未配置gates.{stage}；先核对项目等效保护并配置所需检查')
    temporary = Path(tempfile.mkdtemp(prefix='ai-sdlc-gate-')).resolve()
    preserve = False
    result = {'stage': stage, 'source': source, 'identity': identity, 'checks': [], 'conditions_met': False,
              'runner_sha256': digest(Path(__file__).read_bytes()),
              'snapshot_runner_sha256': digest((PACKAGE/'scripts/evidence_snapshot.py').read_bytes()),
              'boundary': '仅执行所配置检查；不代替任务验收、语义审阅、授权或平台信任，不是安全隔离。'}
    try:
        check_root = root
        if source != 'worktree':
            require(isinstance(c.get('authorities'), dict) and isinstance(c.get('checks'), dict), '缺少项目映射')
            paths = {'.harness/project.json', *c['authorities'].values()}
            for cid in ids:
                require(cid in c['checks'], '关口引用未知检查: ' + str(cid))
                paths.update(c['checks'][cid]['inputs'])
            selected = snapshot_tool.snapshot(root, source, list(paths), identity if source == 'commit' else None)
            require(selected['identity'] == identity, '选择输入期间暂存对象变化，核对后重试')
            check_root = snapshot_tool.export_snapshot(root, selected, temporary/'source')
        validate_config(check_root, c, set(ids))
        _, before = gate_inputs(check_root, c, ids)
        result['inputs_sha256'] = digest(before)
        for number, cid in enumerate(ids):
            chk = c['checks'][cid]
            argv = []
            for position, argument in enumerate(chk['argv']):
                prefix, separator, value = argument.partition('=') if argument.startswith('-') else ('', '', argument)
                path = Path(value)
                if source != 'worktree' and path.is_absolute():
                    resolved = path.resolve()
                    relative = (path.relative_to(root) if path.is_relative_to(root) else
                                resolved.relative_to(root) if resolved.is_relative_to(root) else None)
                    if relative is not None:
                        # Only an external Python runtime may stay outside the snapshot.
                        external_python = (position == 0 and not resolved.is_relative_to(root)
                                           and re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', path.name))
                        if not external_python:
                            replacement = check_root / relative
                            require(replacement.exists(), '绝对项目参数未纳入检查输入: ' + value)
                            value = str(replacement)
                argv.append(prefix + separator + value)
            log, report = temporary/f'{number}.log', temporary/f'{number}.json'
            env = dict(os.environ)
            # Git hooks export repository variables; don't redirect snapshot checks to the original index.
            for name in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR',
                         'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_PREFIX'):
                env.pop(name, None)
            env.update(AI_PROJECT_HARNESS_REPORT=str(report), AI_PROJECT_HARNESS_OPTIONAL_TESTS=json.dumps(chk.get('optional_tests', [])),
                       AI_SDLC_GATE_ROOT=str(check_root), AI_SDLC_PROJECT_ROOT=str(root), AI_SDLC_INPUT_SOURCE=source,
                       AI_SDLC_INPUT_IDENTITY=identity or '',
                       PYTHONDONTWRITEBYTECODE='1')
            rec = {'check_id': cid, 'argv': argv, 'overall_status': 'running', 'exit_code': None, 'counts': None, 'reason': ''}
            execute_process(check_root, argv, env, chk.get('timeout', 300), log, rec, lambda _: None)
            if chk['kind'] == 'tests' and rec['overall_status'] in ('passed', 'failed'):
                try:
                    counts = load(report)
                    rec['counts'] = counts
                    test_counts_pass(counts, chk)
                except HarnessError as exc:
                    rec['overall_status'], rec['reason'] = 'failed', str(exc)
            rec['log_sha256'] = file_digest(log)
            with log.open('rb') as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - 8000))
                rec['output_tail'] = stream.read().decode('utf-8', errors='replace')
            # Keep the complete command output in the caller's stderr/CI/RUN log; JSON stays on stdout.
            with log.open('rb') as stream:
                for chunk in iter(lambda: stream.read(65536), b''):
                    if hasattr(sys.stderr, 'buffer'):
                        sys.stderr.buffer.write(chunk)
                    else:
                        sys.stderr.write(chunk.decode('utf-8', errors='replace'))
            preserve |= rec['overall_status'] == 'running'
            result['checks'].append(rec)
            if rec['overall_status'] != 'passed':
                return result
        require(gate_inputs(check_root, c, ids)[1] == before, '检查执行期间相关输入变化，不能放行')
        if source != 'worktree':
            current = snapshot_tool.snapshot(root, source, selected['paths'], identity if source == 'commit' else None)
            require(current['files_sha256'] == selected['files_sha256'], '检查执行期间暂存相关输入变化，不能放行')
            result['current_identity'] = current['identity']
        result['conditions_met'] = True
        return result
    finally:
        if preserve:
            result['retained_directory'] = str(temporary)
        else:
            import shutil
            shutil.rmtree(temporary)

def run_after(root, c, tid, checks, argv, timeout=300):
    """Optional fresh-check chain. Authorization and sufficient scope remain caller duties."""
    require(isinstance(checks, list) and checks and len(set(checks)) == len(checks),
            '须显式选择非空且不重复的检查范围')
    require(argv and all(isinstance(x, str) and x for x in argv), '依赖动作 argv 不能为空')
    require(isinstance(timeout, (int, float)) and 0 < timeout <= 86400, '动作 timeout 无效')
    t, _ = read_task(root, tid)
    validate_task(t, c)
    require(t['schema_version'] in STRUCTURED_TASK_VERSIONS, '旧任务继续执行前须 migrate-task')
    require(t['state'] == 'in_progress', '任务须为进行中；先核对现场再恢复')
    for cid in checks:
        identifier(cid)
        require(cid in task_check_ids(t), f'检查不在当前任务验收范围: {cid}')
    # Existing unknown execution must be reconciled, not hidden by a new successful RUN.
    base = safe(root, f'.harness/evidence/{tid}')
    for directory in sorted(base.iterdir()) if base.exists() else []:
        if not directory.is_dir():
            continue
        resolution = resolved_run(root, tid, directory.name, directory/'summary.json')
        if resolution and resolution.get('kind') == 'damaged':
            continue
        old = read_run(root, tid, directory)
        require(old.get('overall_status') != 'running' or resolution is not None,
                f'{directory.name}: 在途结局未知，先核对现场并 reconcile-run')
    action = f'.harness/actions/{tid}/ACTION-' + uuid.uuid4().hex
    path = safe(root, action)
    path.mkdir(parents=True, exist_ok=False)
    rec = {'task_id': tid, 'argv': argv, 'cwd': str(root), 'checks': [],
           'started_at': now(), 'finished_at': None, 'action_started': False,
           'overall_status': 'checking', 'exit_code': None, 'reason': ''}
    def save():
        write_json(path/'summary.json', rec)
    save()
    try:
        for cid in checks:
            # Reload definitions and task before each check; never silently broaden selection.
            run = verify(root, None, tid, cid)
            rec['checks'].append({'check_id': cid, 'run': run['run']})
            save()
            require(run['verification_status'] == 'verified', f'{cid}: 本次检查失败或未知；依赖动作未启动')
        current, _ = read_task(root, tid)
        current_c = config(root, task_check_ids(current))
        validate_task(current, current_c)
        require(current['state'] == 'in_progress', '任务状态变化；依赖动作未启动')
        for item in rec['checks']:
            require(item['check_id'] in task_check_ids(current), '任务检查范围变化')
            directory = safe(root, item['run'])
            run = read_run(root, tid, directory)
            require(run.get('check_id') == item['check_id'], 'RUN 检查对象不匹配')
            detail, gap = assess_check(root, current_c, current, item['check_id'], directory, run)
            require(detail['conditions_met'], f'{item["check_id"]}: {gap}；依赖动作未启动')
        rec['overall_status'] = 'running'
        save()  # Persist intent before launch. Crash here requires inspecting the action, not replaying.
        def started(value):
            rec['action_started'] = True
            save()
        execute_process(root, argv, os.environ.copy(), timeout, path/'output.log', rec, started)
    except (HarnessError, OSError, ValueError, TypeError, KeyError) as exc:
        rec['overall_status'] = 'blocked' if not rec['action_started'] else 'error'
        rec['reason'] = str(exc)
    finally:
        rec['finished_at'] = None if rec['overall_status'] == 'running' else now()
        logpath = path/'output.log'
        rec['log_sha256'] = file_digest(logpath) if logpath.exists() else None
        save()
    return {'action': action, **rec}


def fingerprint_changes(before, after):
    """Explain identity changes without returning values (including env hashes)."""
    if not isinstance(before, dict):
        return [{'kind': 'fingerprint', 'name': 'inputs', 'change': 'unavailable'}]
    changes = []
    for group in ('files', 'file_modes', 'environment'):
        old, new = before.get(group, {}), after.get(group, {})
        if not isinstance(old, dict):
            changes.append({'kind': 'fingerprint', 'name': group, 'change': 'unavailable'})
            continue
        for name in sorted(old.keys() | new.keys()):
            if name not in old or name not in new or old[name] != new[name]:
                kind = ('directory' if group == 'files' and name.endswith('/') else
                        'file' if group == 'files' else 'file_mode' if group == 'file_modes' else 'environment')
                changes.append({'kind': kind, 'name': name,
                                'change': 'added' if name not in old else 'removed' if name not in new else 'modified'})
    for name in ('check', 'contract', 'confirmation', 'runner', 'scan', 'scan_runner', 'packaged_adapter'):
        if before.get(name) != after.get(name):
            changes.append({'kind': name, 'name': name, 'change': 'modified'})
    return changes


def diagnostic(code, message, action, kind, identity, evidence_refs=()):
    """Describe an existing assessment result; suggestions never execute it."""
    return {'code': code, 'message': message, 'action': action,
            'subject': {'kind': kind, 'id': identity}, 'evidence_refs': list(evidence_refs)}


def assess_check(root, c, t, cid, directory, rec):
    """One check evaluation supplies both the legacy gate and its explanation."""
    result = {'run_id': rec['run_id'] if rec else None,
              'execution_status': rec.get('overall_status', 'unknown') if rec else 'not_run',
              'evidence_status': 'missing' if rec is None else 'unverified',
              'conditions_met': False, 'log': None, 'diagnostics': []}
    def explain(code, message, action, changes=None):
        refs = [str((directory/'summary.json').relative_to(root))] if directory else []
        item = diagnostic(code, message, action, 'check', cid, refs)
        if changes: item['changes'] = changes
        result['diagnostics'].append(item)
    if rec is None:
        gap = '缺少执行证据'
        explain('missing_run', gap, f'核对执行前置后运行 verify {t["id"]} {cid}。')
        return result, gap
    result['log'] = str((directory/'output.log').relative_to(root))
    current, input_error = None, None
    try:
        current = fingerprints(root, c, t, cid)
    except (HarnessError, OSError) as exc:
        input_error = str(exc)
    changes = fingerprint_changes(rec.get('inputs'), current) if current is not None else []
    if changes or rec.get('validity') == 'invalidated':
        result['evidence_status'] = 'stale'
        explain('inputs_changed', '相关输入变化，证据已失效' if changes else '执行期间输入曾变化，该次证据仍失效',
                f'核对列出的变化及当前验证对象；仍需此检查时重新运行 verify {t["id"]} {cid}。', changes)
    elif input_error or rec.get('validity') != 'valid':
        result['evidence_status'] = 'unknown'
        explain('inputs_unavailable', input_error or '执行时输入有效性未确定', '补齐或核对相关输入及环境后重新评估；不使用旧通过代替。')
    # Keep the original gate order and messages for existing consumers.
    stage = 'execution'
    try:
        require(rec.get('overall_status') == 'passed' and rec.get('verification_status') == 'verified' and rec.get('exit_code') == 0, '最近执行未通过或未结束')
        stage = 'inputs'
        if input_error: raise HarnessError(input_error)
        require(rec.get('validity') == 'valid' and rec.get('inputs') == current, '相关输入变化，证据已失效')
        stage = 'log'
        require(file_digest(directory/'output.log') == rec.get('log_sha256'), '日志损坏或缺失')
        if c['checks'][cid]['kind'] == 'tests':
            stage = 'counts'
            counts = rec.get('counts') or {}
            test_counts_pass(counts, c['checks'][cid])
            stage = 'report'
            require(digest((directory/'test-report.json').read_bytes()) == rec.get('report_sha256'), '测试计数报告损坏')
    except (HarnessError, OSError) as exc:
        gap = str(exc)
        if stage == 'inputs' and changes and gap == '相关输入变化，证据已失效':
            shown = '、'.join(f'{INPUT_CHANGE_LABELS[x["kind"]]} {x["name"]}' for x in changes[:5])
            gap += f'；变化：{shown}'
            if len(changes) > 5:
                gap += f' 等{len(changes)}项（完整清单见 diagnostics）'
        if stage in ('log', 'report', 'counts'):
            result['evidence_status'] = 'invalid'
            explain('invalid_' + stage, gap, '核对该 RUN 原始日志与报告，保留损坏记录；重新取得有效证据。')
        elif stage == 'execution' and (rec.get('overall_status') != 'passed' or not result['diagnostics']):
            running = rec.get('overall_status') == 'running'
            explain('execution_unfinished' if running else 'execution_failed', gap,
                    '先核对现场与副作用；仅在确认结局后按 reconcile-run 追加处置，不盲目重放。' if running else
                    f'查看日志及 RUN 摘要，修复失败或补齐环境后运行 verify {t["id"]} {cid}；不回退旧成功。')
        return result, gap
    result.update(conditions_met=True, evidence_status='valid')
    return result, None


def action_diagnostics(root, tid):
    """Read action observations without changing delivery conditions or originals."""
    result = []
    base = f'.harness/actions/{tid}'
    advice = '先核对动作回执、关联RUN、实际进程及副作用；在任务正文记录结局和材料。保留原件，不盲目重试；相同argv不能证明是同一业务操作。'
    def add(code, message, identity, refs):
        result.append(diagnostic(code, message, advice, 'action', identity, refs))
    try:
        path = safe(root, base)
        directories = sorted(path.iterdir()) if path.exists() else []
    except (HarnessError, OSError) as exc:
        add('action_observation_unavailable', f'无法读取动作观察：{exc}', tid, [base])
        return result
    for directory in directories:
        ref = f'{base}/{directory.name}/summary.json'
        try:
            directory = safe(root, f'{base}/{directory.name}')
            require(directory.is_dir(), '动作观察不是目录')
            rec = load(safe(root, ref))
            require(isinstance(rec, dict) and rec.get('task_id') == tid, '动作记录对象不匹配')
            status = rec.get('overall_status')
            require(status in ('checking', 'running', 'passed', 'failed', 'blocked', 'error', 'interrupted'), '动作记录状态无效')
            if status in ('checking', 'running'):
                add('action_unresolved', f'{directory.name}: 动作仍在进行或中断后结局未知；启动标记不能排除启动窗口。', directory.name, [ref])
        except (HarnessError, OSError, ValueError, TypeError) as exc:
            add('invalid_action_observation', f'{directory.name}: 无法判定动作观察：{exc}', directory.name, [ref])
    return result


def assess(root, c, t):
    validate_task(t, c)
    gaps, global_diagnostics = [], []
    task_ref = str(task_path(root, t['id']).relative_to(root))
    def add_gap(message, code, action, kind='task', identity=None, refs=None):
        gaps.append(message)
        global_diagnostics.append(diagnostic(code, message, action, kind, identity or t['id'],
                                             [task_ref] if refs is None else refs))
    missing_common = set(c.get('gates', {}).get('task', [])) - task_check_ids(t)
    if missing_common:
        add_gap('遗漏项目共同检查: ' + ', '.join(sorted(missing_common)), 'project_gate_missing',
                '按现行项目gates.task补齐任务检查映射并执行；不能删掉项目义务来放行。',
                refs=['.harness/project.json', task_ref])
    for gap in doctor(root, c, task_check_ids(t), t['id'])['gaps']:
        add_gap(gap, 'project_prerequisite', '核对项目映射、实际文件与现行授权，补齐该共同前置后重新评估。',
                'project', '.harness/project.json', ['.harness/project.json'])
    rgaps, materials = record_gaps(root, t)
    for gap in rgaps:
        add_gap(gap, 'task_record_gap', '核对任务对应字段与引用材料，按现行依据补齐；草稿不代替真实处置。')
    scan = scan_coverage.evaluate(root, task_path(root, t['id']))
    if t.get('scan_required') and not scan['present']:
        add_gap('已声明正式扫描，缺少 harness-scan 覆盖块', 'scan_record_missing',
                '按已确认扫描范围建立真实覆盖记录；不能以普通任务通过替代扫描义务。')
    for gap in scan['gaps']:
        add_gap('扫描覆盖: ' + gap, 'scan_coverage_gap', '核对任务覆盖块、专项与引用证据，补齐适用调查或明确未完成。')
    if scan['present']:
        materials['harness-scan'] = digest(scan['fingerprint'])
    if t['schema_version'] in STRUCTURED_TASK_VERSIONS and t.get('state') == 'completed' and not t.get('review_source'):
        add_gap('已完成任务缺审阅材料', 'review_source_missing', '核对实际差异与语义审阅，记录真实审阅材料后重新核对交付。')
    if t['schema_version'] in STRUCTURED_TASK_VERSIONS and t.get('review_source'):
        review_code = 'review_material_changed'
        try:
            require(material_digest(root, t['review_source'], t['id'], t.get('review_kind', 'file')) == t.get('review_sha256'), '审阅材料已改变，需重新审阅并完成')
            if t.get('review_record_sha256'):
                review_code = 'review_record_changed'
                require(digest(review_record(t)) == t['review_record_sha256'], '受审任务记录已改变，需重新审阅并完成')
        except (HarnessError, OSError) as exc:
            add_gap(str(exc), review_code, '核对受审对象变化，重新审阅实际差异及语义，再沿close完成核对；不只替换指纹。',
                    refs=[task_ref, t['review_source']])
    selected = {}
    base = safe(root, f'.harness/evidence/{t["id"]}')
    names = {p.name for p in base.iterdir() if p.is_dir()} if base.exists() else set()
    dispositions = safe(root, f'.harness/reconciliations/{t["id"]}')
    if dispositions.exists():
        names.update(p.name for p in dispositions.iterdir() if p.is_dir())
    dirs = [base/name for name in sorted(names, reverse=True)]
    records, reconciliations, damaged_after, registered_after = [], {}, None, None
    for directory in dirs:
        try:
            safe(root, str(directory.relative_to(root)))
            p = directory/'summary.json'
            resolution = resolved_run(root, t['id'], directory.name, p)
            if resolution is not None:
                reconciliations[directory.name] = resolution['sha256']
                if resolution.get('kind') == 'damaged':
                    registered = resolution.get('registered_at')
                    if registered:
                        registered_after = max(registered_after or registered, registered)
                    cutoff = dt.datetime.fromisoformat(resolution['time'])
                    damaged_after = max(damaged_after, cutoff) if damaged_after else cutoff
                    continue
            rec = read_run(root, t['id'], directory)
            if rec.get('overall_status') == 'running':
                if resolution is None:
                    add_gap(f'{directory.name}: 执行仍在进行或中断后结局未知，先核对现场并 reconcile-run',
                            'run_unresolved', '先核对实际进程、回执与副作用；确认结局后按reconcile-run追加处置，不盲目重放。',
                            'run', directory.name, [str(p.relative_to(root))])
            records.append((directory, rec))
        except (HarnessError, OSError, ValueError, TypeError) as exc:
            add_gap(f'无效执行回执 {directory.name}: {exc}', 'invalid_run_receipt',
                    '先核对现场与原回执，保留原件；按损坏回执流程追加处置并取得所需新证据，不直接重试未知操作。',
                    'run', directory.name, [str((directory/'summary.json').relative_to(root))])
    # Newly registered attempts are authoritative even when an old receipt has
    # a manually named directory. Old attempts keep their previous relative order.
    records.sort(key=lambda pair: pair[1].get('registered_at') or '', reverse=True)
    if damaged_after is not None:
        for cid in task_check_ids(t):
            matches = [r for _, r in records if r.get('check_id') == cid]
            try:
                latest = matches[0] if matches else {}
                stamp = latest.get('registered_at')
                if stamp and registered_after:
                    fresh = stamp > registered_after
                else:
                    fresh = bool(matches) and not registered_after and dt.datetime.fromisoformat(latest['started_at']) > damaged_after
            except (KeyError, ValueError, TypeError):
                fresh = False
            if not fresh:
                add_gap(f'{cid}: 损坏回执的检查归属不可依赖，须在最后一次损坏处置后重新 verify',
                        'damaged_run_recheck', f'核对现场及最后一次损坏处置后，在当前授权与环境内重新verify {t["id"]} {cid}。',
                        'check', cid, [str(dispositions.relative_to(root))])
    global_gaps = list(gaps)
    check_results, acceptance_results, reviewed_checks = {}, [], {}
    for ac in t['acceptance']:
        for cid in ac['checks']:
            if cid in selected:
                continue
            matches = [(p, r) for p, r in records if r.get('check_id') == cid]
            if not matches:
                selected[cid] = None
                detail, gap = assess_check(root, c, t, cid, None, None)
            else:
                directory, rec = matches[0]
                selected[cid] = rec['run_id']
                detail, gap = assess_check(root, c, t, cid, directory, rec)
            check_results[cid] = detail
            if gap:
                gaps.append(f'{cid}: {gap}')
            else:
                reviewed_checks[cid] = digest(rec['inputs'])
        human_status, human_diagnostics = 'not_required', []
        artifacts = {}
        artifact_error = None
        if 'artifact_paths' in ac:
            try:
                artifacts = artifact_snapshot(root, c, t['id'], ac['artifact_paths'])
            except (HarnessError, OSError) as exc:
                artifact_error = str(exc)
        artifact_fingerprint = digest(artifacts) if artifacts else None
        if ac.get('human_required'):
            h = t.get('human_acceptance', {}).get(ac['id'], {})
            binding_gap = None
            if artifact_error:
                binding_gap = ('human_artifact_unavailable', artifact_error)
            elif artifact_fingerprint and h.get('artifact_fingerprint') != artifact_fingerprint:
                binding_gap = ('human_artifact_changed' if h.get('artifact_fingerprint') else 'human_artifact_unconfirmed',
                               '当前验收产物缺少对应确认或已改变')
            if h.get('status') != 'accepted' or not h.get('source') or h.get('contract') != digest(contract(t)) or binding_gap:
                human_status = 'pending'
                reasons = []
                def human_gap(code, message, action):
                    reasons.append(message)
                    human_diagnostics.append(diagnostic(code, message, action, 'acceptance', ac['id'], [task_ref]))
                if h.get('status') != 'accepted':
                    human_gap('human_confirmation_missing', '未记录 status=accepted，须先取得真实人工确认',
                              '向相应负责人提供结果与材料，取得真实确认后记录；开发AI不能自行签署。')
                if not h.get('source'):
                    human_gap('human_source_missing', '缺少 source，须记录真实确认来源',
                              '核对已发生的人工确认及其真实来源；没有确认时先取得确认，不补造来源。')
                if not h.get('contract'):
                    human_gap('human_scope_missing', '缺少 contract；确认适用于当前范围后，使用 JSON close.contract 或 resume.assessment.contract 记录指纹',
                              '先核对真实确认适用于当前任务标准，再记录本次评估的contract，不从缺字段推断已确认。')
                elif h.get('contract') != digest(contract(t)):
                    human_gap('human_scope_changed', 'contract 与当前任务标准不匹配；先核对原确认是否适用，必要时重新确认，不直接替换指纹',
                              '核对原确认与范围变化；必要时向负责人重新确认，再更新记录，不直接替换指纹。')
                if binding_gap:
                    code, message = binding_gap
                    human_gap(code, message, '核对并展示实际产物快照，取得针对该快照的确认后记录原指纹。')
                gaps.append(f'{ac["id"]}: 必需人工验收未确认、无来源或范围已改变；' + '；'.join(reasons))
            else:
                human_status = 'recorded'
        met = not global_gaps and human_status != 'pending' and all(check_results[cid]['conditions_met'] for cid in ac['checks'])
        acceptance_results.append({'id': ac['id'], 'text': ac['text'], 'checks': ac['checks'],
                                   'human_status': human_status, 'conditions_met': met, 'diagnostics': human_diagnostics})
        if 'artifact_paths' in ac:
            acceptance_results[-1].update(artifact_files=artifacts, artifact_fingerprint=artifact_fingerprint)
    review_inputs = None
    if len(reviewed_checks) == len(selected):
        review_inputs = digest({'checks': reviewed_checks, 'artifacts': {
            item['id']: item['artifact_fingerprint'] for item in acceptance_results if 'artifact_fingerprint' in item}})
        previous = t.get('review_inputs_sha256')
        if previous and review_inputs != previous:
            add_gap('受审输入已改变，须重新核对实际差异并更新审阅材料', 'review_inputs_changed',
                    '重新审阅当前对象并更新材料，随后运行 close --complete。')
            global_gaps.append(gaps[-1])
            for item in acceptance_results:
                item['conditions_met'] = False
    return {'task_id': t['id'], 'time': now(), 'conditions_met': not gaps, 'gaps': gaps, 'runs': selected,
            'global_gaps': global_gaps, 'global_diagnostics': global_diagnostics,
            'action_diagnostics': action_diagnostics(root, t['id']),
            'check_results': check_results, 'acceptance_results': acceptance_results,
            'record_fingerprint': digest({'task': {k:v for k,v in t.items() if k not in ('state','updated_at','next_action','next_reason')}, 'materials': materials, 'reconciliations': reconciliations}),
            'coverage': f'v{t["schema_version"]}' if t['schema_version'] in STRUCTURED_TASK_VERSIONS else 'legacy',
            'review_inputs_sha256': review_inputs,
            'contract': digest(contract(t)), 'boundary': '机械条件检查；不证明人工来源真实性、需求语义正确或平台强制阻断。'}

CLOSE_GAP_PREFIX = '处理交付缺口：'


def blocked_recovery(tid):
    return f'blocked 状态可直接更新内容；需执行 verify 时，先核对现场并运行 resume {tid} --activate'


def close(root, c, tid, complete=False, review_source=None):
    with lock(root):
        t, body = read_task(root, tid)
        if complete:
            require(t['schema_version'] in STRUCTURED_TASK_VERSIONS, '旧任务先 migrate-task；普通 close 可核对原件')
            require(t['state'] != 'cancelled', '已取消任务不能完成')
        assessed = dict(t)
        if complete and t['schema_version'] in STRUCTURED_TASK_VERSIONS:
            for key in ('review_source','review_sha256','review_kind','review_record_sha256','review_inputs_sha256'):
                assessed.pop(key, None)
            assessed['state'] = 'in_progress'
        result = assess(root, c, assessed)
        if complete:
            try:
                nonempty(review_source, '真实差异及语义审阅来源')
                if t['schema_version'] in STRUCTURED_TASK_VERSIONS:
                    require(safe(root, review_source).resolve() != safe(root, c['authorities']['status']).resolve(), '状态摘要不能作为审阅材料；请引用任务正文或独立审阅文件')
                    review_kind = source_kind(root, review_source, tid)
                    result['review_sha256'] = material_digest(root, review_source, tid, review_kind)
                    if result['conditions_met'] and t.get('review_inputs_sha256') not in (None, result['review_inputs_sha256']):
                        require(result['review_sha256'] != t.get('review_sha256'),
                                '受审输入已改变；重新审阅当前对象并更新审阅材料')
            except HarnessError as exc:
                raise HarnessError(f'{exc}；--review-source 须为项目内已有的非空审阅文件路径，可引用任务正文；不能直接填写会话原话') from exc
            if not result['conditions_met']:
                t['state'] = 'blocked'
                recovery = blocked_recovery(tid)
                t['next_action'] = CLOSE_GAP_PREFIX + '; '.join(result['gaps']) + '；' + recovery
                result['boundary'] += ' ' + recovery
            else:
                t['state'] = 'completed'
                t['next_action'] = '当前工程任务已完成；后续工作按新授权建立任务。'
                t['review_source'] = review_source
                if t['schema_version'] in STRUCTURED_TASK_VERSIONS:
                    t.update(review_sha256=result['review_sha256'], review_kind=review_kind,
                             review_record_sha256=digest(review_record(t)),
                             review_inputs_sha256=result['review_inputs_sha256'])
            try:
                write_task(root, c, t, body)
            except TaskCommittedError as exc:
                exc.result['receipt_pending'] = True
                followup = f'随后运行 close {tid}（不加 --complete，仅补交付回执）'
                exc.result['error'] += '；' + followup
                exc.result['next_action'] += '；' + followup
                raise
        try:
            if complete and result['conditions_met']:
                result['record_fingerprint'] = assess(root, c, t)['record_fingerprint']
            result['task_state'] = t['state']
            path = f'.harness/close/{tid}/{registration_stamp(root, tid)}.json'
            write_json(safe(root, path), result)
        except (HarnessError, OSError) as exc:
            if complete:
                raise TaskCommittedError(t, exc, status_synced=True) from exc
            raise
        result['receipt'] = path
        return result

def handoff_blocks(document):
    """Read explicit top-level machine fences, leaving examples inert."""
    blocks, fence, body = [], None, []
    source = markdown_support.markdown_structure(document, preserve_fences=True)
    for line in source.splitlines(keepends=True):
        text = line.rstrip()
        if fence:
            marker, label = fence
            if re.fullmatch(r' {0,3}' + re.escape(marker[0]) + '{' + str(len(marker)) + ',}', text):
                if label == 'harness-handoff':
                    blocks.append(''.join(body))
                fence = None
            else:
                body.append(line)
        else:
            require(not re.match(r'^ {0,3}</?[A-Za-z][\w-]*(?:[ \t>]|$)', text),
                    '承接来源含 HTML 块，须选明确的 Markdown 来源')
            match = markdown_support.opening_fence(text)
            if match:
                fence = (match[2], match[3].strip() if not match[1] else '')
                body = []
    require(not fence or fence[1] != 'harness-handoff', '承接数据块围栏未关闭')
    return blocks


def handoff(root, source=None):
    """List recoverable tasks and explicitly recorded follow-on evidence."""
    links = {}
    if source:
        document = safe(root, source).read_text()
        blocks = handoff_blocks(document)
        require(len(blocks) == 1, '承接来源须含一个 harness-handoff 数据块')
        entries = json.loads(blocks[0])
        require(isinstance(entries, list), '承接来源须为数组')
        for entry in entries:
            require(isinstance(entry, dict), '承接条目须为对象')
            prior, successor = entry['task'], entry['successor']
            read_task(root, prior)
            follow_on, _ = read_task(root, successor)
            require(prior != successor, '承接任务须不同于原任务')
            nonempty(entry.get('scope'), '承接范围')
            evidence = entry.get('evidence')
            nonempty(evidence, '承接依据')
            path = safe(root, evidence)
            require(path.is_file() and path.stat().st_size > 0, '承接依据缺失或为空')
            coverage = entry.get('coverage')
            require(coverage in ('partial', 'complete'), '承接范围须声明 partial 或 complete')
            links.setdefault(prior, []).append({
                'successor': successor, 'successor_state': follow_on['state'],
                'scope': entry['scope'], 'evidence': evidence, 'coverage': coverage,
            })
    tasks, unreadable = [], []
    directory = safe(root, 'docs/tasks')
    for path in sorted(directory.glob('*.md')):
        try:
            if not re.search(r'^```harness-task\b', safe(root, str(path.relative_to(root))).read_text(), re.M):
                continue
            task, _ = read_task(root, path.stem)
        except (HarnessError, OSError, UnicodeError) as exc:
            unreadable.append({'path': str(path.relative_to(root)), 'error': str(exc)})
            continue
        if task.get('state') in ('in_progress', 'blocked', 'interrupted'):
            tasks.append({'task_id': task['id'], 'state': task['state'], 'goal': task['goal'],
                          'next_action': task['next_action'], 'handoffs': links.get(task['id'], [])})
    return {'tasks': tasks, 'source': source, 'unreadable': unreadable,
            'boundary': '无承接依据须核对；已有承接仅覆盖所述范围，保留原任务状态并核对承接证据。'}


def resume(root, c, tid, activate=False):
    with lock(root):
        t, body = read_task(root, tid)
        if activate:
            require(t['schema_version'] in STRUCTURED_TASK_VERSIONS, '旧任务继续执行前须 migrate-task')
            require(t['state'] != 'cancelled', '已取消任务需新建有明确授权的任务')
            if t['state'] == 'completed':
                t['next_action'] = '核对恢复原因、现行任务范围和证据，继续当前授权内尚未完成的工作。'
            generated_blocked_action = (t['state'] == 'blocked'
                                        and t['next_action'].startswith(CLOSE_GAP_PREFIX)
                                        and t['next_action'].endswith('；' + blocked_recovery(tid)))
            t['state'] = 'in_progress'
            if generated_blocked_action:
                gaps = assess(root, c, t)['gaps']
                t['next_action'] = (CLOSE_GAP_PREFIX + '; '.join(gaps) if gaps else
                                    '复核当前实际差异和有效证据，按任务验收范围继续交付。')
            write_task(root, c, t, body)
        assessment = assess(root, c, t)
        return {'task': t, 'assessment': assessment, 'summary': human_summary(t, assessment), 'task_record': str(task_path(root, tid)),
                'note': '核对现场和在途操作后再运行；resume 不执行测试、不重发副作用。'}

def readable_assessment(assessment):
    execution = {'not_run': '未执行', 'passed': '通过', 'failed': '失败', 'error': '异常',
                 'skipped': '跳过/零测试', 'running': '进行中或结局未知', 'interrupted': '已中断'}
    evidence = {'missing': '缺失', 'valid': '有效', 'stale': '已失效', 'invalid': '损坏或不合格',
                'unknown': '无法判定', 'unverified': '未验证'}
    humans = {'not_required': '不要求', 'pending': '待确认或需重新确认', 'recorded': '已记录确认（未核实来源真实性）'}
    kinds = {**INPUT_CHANGE_LABELS, 'directory': '目录清单', 'scan': '扫描覆盖与引用'}
    changes = {'added': '新增', 'removed': '移除', 'modified': '变化', 'unavailable': '无法比较'}
    lines = ['交付机械条件：' + ('已满足' if assessment['conditions_met'] else '有缺口')]
    lines.extend('共同缺口：' + gap for gap in assessment['global_gaps'])
    for d in assessment.get('global_diagnostics', []):
        lines.append(f'共同处置 [{d["code"]} / {d["subject"]["kind"]} {d["subject"]["id"]}]：{d["action"]}')
        if d['evidence_refs']: lines.append('  核对材料：' + '、'.join(d['evidence_refs']))
    for d in assessment.get('action_diagnostics', []):
        lines.append(f'动作核对提醒 [{d["code"]} / {d["subject"]["id"]}]：{d["message"]}')
        lines.append('  处置：' + d['action'])
        lines.append('  核对材料：' + '、'.join(d['evidence_refs']))
    for ac in assessment['acceptance_results']:
        lines.append(f'验收 {ac["id"]}：{ac["text"]}；检查：{", ".join(ac["checks"]) or "仅人工"}；'
                     f'机械条件：{"满足" if ac["conditions_met"] else "有缺口"}；人工：{humans[ac["human_status"]]}')
        if ac['human_status'] == 'pending':
            lines.extend('  原因：' + gap for gap in assessment['gaps'] if gap.startswith(ac['id'] + ':'))
            lines.extend(f'  人工处置 [{d["code"]}]：{d["action"]}' for d in ac.get('diagnostics', []))
    for cid, item in assessment['check_results'].items():
        lines.append(f'检查 {cid}：执行{execution.get(item["execution_status"], "未知")}；'
                     f'证据{evidence[item["evidence_status"]]}；RUN：{item["run_id"] or "无"}')
        if item['log']: lines.append('  日志：' + item['log'])
        for d in item['diagnostics']:
            lines.append('  原因：' + d['message'])
            for change in d.get('changes', []):
                lines.append(f'    {kinds[change["kind"]]} {change["name"]}：{changes[change["change"]]}')
            lines.append('  处置：' + d['action'])
    lines.append(assessment['boundary'])
    return lines


def readable_close(result):
    return '\n'.join([f'任务：{result["task_id"]}', f'任务执行状态：{TASK_STATE_LABELS.get(result["task_state"], result["task_state"])}',
                      *readable_assessment(result), f'交付回执：{result["receipt"]}'])


def readable_resume(result):
    t, assessment = result['task'], result['assessment']
    lines = [f'任务：{t["id"]}', f'目标：{t["goal"]}', f'范围：{t["scope"]}',
             f'任务执行状态：{TASK_STATE_LABELS.get(t["state"], t["state"])}',
             f'下一动作：{t["next_action"]}', f'任务记录：{result["task_record"]}']
    if t['schema_version'] in STRUCTURED_TASK_VERSIONS:
        outcome = result['summary']['user_outcome']
        if outcome != t['goal']:
            lines.append(f'用户结果：{outcome or "未填写"}')
        lines.append(f'更新于：{t.get("updated_at")}')
        if t.get('next_reason'): lines.append(f'下一步原因：{t["next_reason"]}')
        lines += [f'待人判断：{x.get("question") or "未填写"}；建议：{x.get("recommendation") or "未填写"}；材料：{x.get("materials") or "未填写"}' for x in t['human_items']]
    lines.extend(readable_assessment(assessment))
    lines.append(result['note'])
    return '\n'.join(lines)

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default='.', help='目标项目目录')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('adopt', help='预览或实际建立项目文件，已有文件不覆盖')
    p.add_argument('--mapping'); p.add_argument('--apply', action='store_true')
    sub.add_parser('doctor', help='检查接入、配置、真实内容与引用')
    p = sub.add_parser('begin', help='从 JSON 规格建立唯一任务记录'); p.add_argument('--spec', required=True)
    p.add_argument('--scan-required', action='store_true', help='显式声明本任务必须有扫描覆盖块，不从正文猜测')
    p = sub.add_parser('verify', help='实际执行项目配置的检查并保存独立 RUN'); p.add_argument('task'); p.add_argument('check')
    p = sub.add_parser('run-after', help='本次指定检查全部有效后执行已授权动作；可选且不授予权限')
    p.add_argument('task'); p.add_argument('--check', action='append', required=True)
    p.add_argument('--timeout', type=float, default=300, help='依赖动作超时秒数')
    p.add_argument('--action', dest='argv', nargs=argparse.REMAINDER, required=True, help='最后传入动作 argv，无隐式 shell')
    p = sub.add_parser('gate', help='复用项目检查，核对实际任务工作树/暂存对象/固定交付提交')
    p.add_argument('--stage', choices=['task', 'commit', 'delivery'], required=True)
    p.add_argument('--source', choices=['worktree', 'index', 'commit'], required=True)
    p.add_argument('--ref')
    p = sub.add_parser('close', help='重新核对交付条件；可据实标记完成'); p.add_argument('task'); p.add_argument('--complete', action='store_true'); p.add_argument('--review-source', help='项目内已有的非空审阅文件路径，可引用任务正文；不是会话原话')
    p.add_argument('--format', choices=['json','text'], default='json', help='文本验收视图或完整 JSON；不改变判定与命令副作用')
    p = sub.add_parser('pause', help='保存中断状态及下一动作'); p.add_argument('task'); p.add_argument('--next', required=True)
    p = sub.add_parser('handoff', help='只读列出进行中、阻塞和中断任务及明确承接')
    p.add_argument('--source', help='承接依据所在项目内 Markdown 文件')
    p = sub.add_parser('resume', help='读取任务、证据与下一动作'); p.add_argument('task'); p.add_argument('--activate', action='store_true')
    p.add_argument('--format', choices=['json','text'], default='json', help='文本摘要或完整 JSON；不改变执行状态')
    p = sub.add_parser('migrate-task', help='旧任务升级预览；--apply 保留原件并写入'); p.add_argument('task'); p.add_argument('--apply', action='store_true')
    p = sub.add_parser('reconcile-run', help='现场核对后追加历史在途 RUN 处置，不改写原件或代替验证')
    p.add_argument('task'); p.add_argument('run'); p.add_argument('--outcome', choices=['finished','stopped'], required=True); p.add_argument('--source', required=True)
    p.add_argument('--damaged', action='store_true', help='已核对现场的损坏回执；保留原件，当前必需检查须重新执行')
    p = sub.add_parser('sync-status', help='仅从任务记录重建状态摘要，不改变任务或重放执行'); p.add_argument('task')
    p = sub.add_parser('update', help='用带更新时间的完整 JSON 快照更新任务'); p.add_argument('task'); p.add_argument('--spec', required=True)
    a = parser.parse_args(argv)
    root = Path(a.root).resolve()
    try:
        require(root.is_dir(), '目标项目目录不存在')
        if a.command == 'adopt':
            result = adopt(root, a.mapping, a.apply)
        elif a.command == 'handoff':
            result = handoff(root, a.source)
        elif a.command == 'gate':
            result = gate(root, a.stage, a.source, a.ref)
        else:
            spec = load(Path(a.spec)) if a.command == 'begin' else None
            if a.command == 'begin' and a.scan_required:
                require(isinstance(spec, dict), '任务规格必须是 JSON 对象')
                spec['scan_required'] = True
            selection = None if a.command == 'doctor' else task_check_ids(spec if spec is not None else read_task(root, a.task)[0])
            c = config(root, selection)
            if a.command == 'doctor': result = doctor(root, c)
            elif a.command == 'begin': result = begin(root, c, spec)
            elif a.command == 'migrate-task': result = migrate_task(root, c, a.task, a.apply)
            elif a.command == 'update': result = update_task(root, c, a.task, load(Path(a.spec)))
            elif a.command == 'verify': result = verify(root, None, a.task, a.check)
            elif a.command == 'run-after':
                result = run_after(root, c, a.task, a.check, a.argv, a.timeout)
            elif a.command == 'close': result = close(root, c, a.task, a.complete, a.review_source)
            elif a.command == 'reconcile-run': result = reconcile_run(root, c, a.task, a.run, a.outcome, a.source, a.damaged)
            elif a.command == 'sync-status': result = sync_status(root, c, a.task)
            elif a.command == 'resume': result = resume(root, c, a.task, a.activate)
            else:
                nonempty(a.next, '下一动作')
                with lock(root):
                    t, body = read_task(root, a.task)
                    require(t['schema_version'] in STRUCTURED_TASK_VERSIONS, '旧任务继续执行前须 migrate-task')
                    require(t['state'] not in ('completed', 'cancelled'), '已结束任务不能暂停')
                    t['state'], t['next_action'] = 'interrupted', a.next
                    write_task(root, c, t, body)
                    result = t
        if a.command == 'resume' and a.format == 'text':
            print(readable_resume(result))
        elif a.command == 'close' and a.format == 'text':
            print(readable_close(result))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        if a.command == 'verify': return 0 if result['verification_status'] == 'verified' else 1
        if a.command == 'run-after': return 0 if result['overall_status'] == 'passed' else 1
        if a.command == 'gate': return 0 if result['conditions_met'] else 1
        if a.command == 'close': return 0 if result['conditions_met'] else 1
        if a.command == 'doctor': return 0 if result['ready'] else 1
        return 0
    except TaskCommittedError as exc:
        print(json.dumps(exc.result, ensure_ascii=False), file=sys.stderr)
        return 2
    except (HarnessError, KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(json.dumps({'error': str(exc), 'status': 'error'}, ensure_ascii=False), file=sys.stderr)
        return 2

if __name__ == '__main__':
    sys.exit(main())
