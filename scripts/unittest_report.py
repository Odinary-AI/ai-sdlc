#!/usr/bin/env python3
"""Run real unittest discovery and write the harness count protocol."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

class CountedResult(unittest.TextTestResult):
    """Count terminal outcomes, including individual subtests and fixture errors."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = 0
        self.subtest_parents = set()

    def addSuccess(self, test):
        super().addSuccess(test)
        if test not in self.subtest_parents:
            self.passed += 1

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.passed += 1

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        self.subtest_parents.add(test)
        if err is None:
            self.passed += 1

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        parent = getattr(test, 'test_case', None)
        if parent is not None:
            self.subtest_parents.add(parent)

    def counts(self, *, include_skip_ids=True):
        failed = len(self.failures) + len(self.unexpectedSuccesses)
        errors = len(self.errors)
        skipped = len(self.skipped)
        counts = dict(total=self.passed + failed + errors + skipped, failed=failed,
                      errors=errors, skipped=skipped)
        if skipped and include_skip_ids:
            counts['skipped_tests'] = [test.id() for test, _ in self.skipped]
        return counts


def run_uncached(load_suite):
    original_prefix = sys.pycache_prefix
    original_write_setting = sys.dont_write_bytecode
    with tempfile.TemporaryDirectory(prefix='ai-sdlc-pycache-') as cache:
        try:
            sys.pycache_prefix = cache
            sys.dont_write_bytecode = True
            return unittest.TextTestRunner(verbosity=2, resultclass=CountedResult).run(load_suite())
        finally:
            sys.pycache_prefix = original_prefix
            sys.dont_write_bytecode = original_write_setting


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--start', default='tests', help='测试目录，相对目标项目 cwd')
    p.add_argument('--pattern', default='test_*.py')
    p.add_argument('--report', help='指定输出路径，已有文件会被替换；保留历史请使用新路径。verify 注入的位置优先；未指定时生成唯一报告路径')
    a = p.parse_args()
    sys.path.insert(0, str(Path.cwd()))
    counts = {'total':0, 'failed':0, 'errors':0, 'skipped':0}
    successful = False
    try:
        result = run_uncached(lambda: unittest.defaultTestLoader.discover(a.start, pattern=a.pattern))
        successful = result.wasSuccessful()
        counts = result.counts()
    except (ImportError, OSError) as exc:
        print(f'无法发现测试: {exc}', file=sys.stderr)
        counts.update(total=1, errors=1)
    report = Path(os.environ.get('AI_PROJECT_HARNESS_REPORT') or a.report or f'.harness/reports/{uuid.uuid4().hex}.json')
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(counts, indent=2)+'\n')
    print(json.dumps({'report':str(report), **counts}))
    try:
        optional = json.loads(os.environ.get('AI_PROJECT_HARNESS_OPTIONAL_TESTS', '[]'))
        allowed = isinstance(optional, list) and all(isinstance(x, str) for x in optional)
        allowed = allowed and set(counts.get('skipped_tests', [])) <= set(optional)
    except ValueError:
        allowed = False
    return 0 if successful and counts['total'] > counts['skipped'] and allowed else 1

if __name__=='__main__':
    sys.exit(main())
