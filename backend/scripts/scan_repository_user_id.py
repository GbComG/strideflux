"""仓储层 user_id 签名约束的静态扫描（D-21）。

规则：`app/repository/` 下所有公开函数（非下划线开头）的第一个位置参数必须是 `user_id`。
退出码：0 = 全部合规；1 = 发现违规。

用法：
    python scripts/scan_repository_user_id.py [--json out.json]
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR / "app" / "repository"


@dataclass
class Violation:
    file: str
    function: str
    line: int
    reason: str


def scan(extra_dirs: list[Path] | None = None, only_dirs: list[Path] | None = None) -> tuple[list[Violation], int]:
    violations: list[Violation] = []
    checked = 0
    targets = list(only_dirs) if only_dirs is not None else [REPO_DIR, *(extra_dirs or [])]
    for directory in targets:
        for path in sorted(directory.rglob("*.py")):
            if path.name == "__init__.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name.startswith("_"):
                        continue
                    args = [a.arg for a in node.args.posonlyargs + node.args.args]
                    if not args:
                        violations.append(
                            Violation(str(path.relative_to(BACKEND_DIR)), node.name, node.lineno, "没有任何位置参数")
                        )
                        continue
                    checked += 1
                    if args[0] != "user_id":
                        violations.append(
                            Violation(
                                str(path.relative_to(BACKEND_DIR)),
                                node.name,
                                node.lineno,
                                f"首参是 {args[0]!r}，不是 'user_id'",
                            )
                        )
    return violations, checked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="仓储层 user_id 签名约束扫描")
    parser.add_argument("--json", type=str, default=None)
    parser.add_argument("--self-test", action="store_true", help="对故意违规的样例目录做扫描，验证扫描器有效")
    args = parser.parse_args(argv)

    dirs: list[Path] = []
    if args.self_test:
        sample = BACKEND_DIR / "tests" / "fixtures" / "repository_violation"
        dirs.append(sample)
        violations, checked = scan(dirs)
        if not violations:
            print("SELF-TEST FAILED：扫描器未能发现故意违规的函数")
            return 1
        print(f"SELF-TEST OK：扫描器从 {checked} 个函数中识别出 {len(violations)} 个违规")
        for v in violations:
            print(f"  - {v.file}:{v.line} {v.function}(): {v.reason}")
        return 0

    violations, checked = scan()
    print(f"扫描 {checked} 个仓储公开函数，违规 {len(violations)} 个")
    for v in violations:
        print(f"  - {v.file}:{v.line} {v.function}(): {v.reason}")
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps({"checked": checked, "violations": [v.__dict__ for v in violations]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
