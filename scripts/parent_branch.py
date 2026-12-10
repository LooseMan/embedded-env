#!/usr/bin/env python3
# カレントブランチの特定と派生ブランチの安全な再帰 rebase
"""Git ブランチの派生関係を調べ、安全な再帰 rebase を行う。"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


CREATED_FROM_RE = re.compile(r"branch: Created from (.+)$")
CHECKOUT_RE = re.compile(r"moving from (.+) to (.+)$")


@dataclass(frozen=True)
class ParentResult:
    current: str
    parent: str | None
    source: str


@dataclass(frozen=True)
class RebaseItem:
    branch: str
    parent: str


def git(*args: str, check: bool = True) -> str:
    """現在のリポジトリで Git を実行し、標準出力を返す。"""
    completed = subprocess.run(
        ["git", *args], check=False, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if check and completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "git command failed")
    return completed.stdout.strip()


def git_path(path: str) -> Path:
    """Git 管理領域内のファイルパスを返す。"""
    return Path(git("rev-parse", "--git-path", path))


def current_branch() -> str:
    """カレントブランチ名を返す。"""
    branch = git("branch", "--show-current")
    if not branch:
        raise RuntimeError("HEAD が detached のため、カレントブランチを特定できません")
    return branch


def local_branches() -> list[str]:
    """ローカルブランチ一覧を返す。"""
    return git("for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()


def parent_from_reflog(branch: str) -> str | None:
    """ブランチ作成または checkout の reflog から派生元を返す。"""
    entries = git("reflog", "show", "--format=%H%x09%gs", branch, check=False).splitlines()
    creation_commit = None
    for entry in entries:
        _, _, subject = entry.partition("\t")
        match = CREATED_FROM_RE.search(subject)
        if match and match.group(1) not in {"HEAD", ""}:
            return match.group(1)
        if match and match.group(1) == "HEAD":
            creation_commit = entry.split("\t", 1)[0]

    # ブランチ作成時のコミットと HEAD の checkout 記録を照合する。
    head_entries = git("reflog", "--format=%H%x09%gs", "HEAD", check=False).splitlines()
    for entry in head_entries:
        commit, _, subject = entry.partition("\t")
        match = CHECKOUT_RE.search(subject)
        if (
            match and match.group(2) == branch and match.group(1) != branch
            and (creation_commit is None or commit == creation_commit)
        ):
            return match.group(1)

    # reflog の照合ができない古いブランチでは、最後の checkout 記録を使う。
    for entry in head_entries:
        _, _, subject = entry.partition("\t")
        match = CHECKOUT_RE.search(subject)
        if match and match.group(2) == branch and match.group(1) != branch:
            return match.group(1)
    return None


def merge_base_parent(branch: str, candidates: list[str]) -> str | None:
    """reflog がない場合に、派生元候補を merge-base から推定する。"""
    scored: list[tuple[int, int, str]] = []
    for candidate in candidates:
        base = git("merge-base", candidate, branch, check=False)
        if not base:
            continue
        branch_distance = int(git("rev-list", "--count", f"{base}..{branch}", check=False) or "0")
        candidate_distance = int(git("rev-list", "--count", f"{base}..{candidate}", check=False) or "0")
        scored.append((candidate_distance, branch_distance, candidate))
    if not scored:
        return None
    return sorted(scored)[0][2]


def identify(branch: str | None = None) -> ParentResult:
    """指定ブランチ、またはカレントブランチの派生元を特定する。"""
    branch = branch or current_branch()
    candidates = [item for item in local_branches() if item != branch]
    parent = parent_from_reflog(branch)
    if parent not in candidates:
        parent = merge_base_parent(branch, candidates)
        source = "merge-base" if parent else "unavailable"
    else:
        source = "reflog"
    return ParentResult(branch, parent, source)


def build_plan(base: str) -> list[RebaseItem]:
    """ベースブランチから到達できる派生ブランチを親順に並べる。"""
    branches = local_branches()
    if base not in branches:
        raise RuntimeError(f"ベースブランチが存在しません: {base}")
    # 起点より祖先側にあるブランチは、派生元の推定結果がたまたま
    # 一致しても、この起点からの派生ブランチには含めない。
    descendants = [
        branch for branch in branches
        if branch != base and subprocess.run(
            ["git", "merge-base", "--is-ancestor", branch, base],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode != 0
    ]
    parents = {branch: identify(branch).parent for branch in descendants}
    children: dict[str, list[str]] = {}
    for branch, parent in parents.items():
        if parent is not None:
            children.setdefault(parent, []).append(branch)

    plan: list[RebaseItem] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(parent: str) -> None:
        if parent in visiting:
            raise RuntimeError(f"派生関係が循環しています: {parent}")
        visiting.add(parent)
        for child in sorted(children.get(parent, [])):
            if child in visited:
                continue
            plan.append(RebaseItem(child, parent))
            visited.add(child)
            visit(child)
        visiting.remove(parent)

    visit(base)
    return plan


def print_plan(base: str, plan: list[RebaseItem]) -> None:
    """実行前に、対象ブランチと処理順を表示する。"""
    print(f"起点ブランチ: {base}")
    if not plan:
        print("派生ブランチはありません")
        return
    print("rebase 実行順:")
    for number, item in enumerate(plan, 1):
        print(f"  {number}. {item.branch} ← {item.parent}")


def select_base() -> str:
    """ローカルブランチ一覧から、rebase の起点を対話形式で選択する。"""
    branches = sorted(local_branches())
    if not branches:
        raise RuntimeError("ローカルブランチがありません")
    print("rebase の起点ブランチを選択してください:")
    for number, branch in enumerate(branches, 1):
        marker = " *" if branch == current_branch() else ""
        print(f"  {number}. {branch}{marker}")
    answer = input("番号を入力してください [1-{}]: ".format(len(branches))).strip()
    try:
        number = int(answer)
    except ValueError as exc:
        raise RuntimeError("番号を入力してください") from exc
    if not 1 <= number <= len(branches):
        raise RuntimeError("一覧にある番号を選択してください")
    return branches[number - 1]


def ensure_clean_worktree() -> None:
    """追跡対象ファイルに未保存の変更がないことを確認する。"""
    # 未追跡ファイルは rebase の対象外なので確認対象から除外する。
    if git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("追跡対象ファイルに未コミットの変更があります。rebase 前に退避またはコミットしてください")
    if git("rebase", "--show-current-patch", check=False):
        raise RuntimeError("既に rebase が実行中です。abort または継続処理を先に行ってください")


def state_file() -> Path:
    """undo 用の状態を保存する Git 管理領域内のパスを返す。"""
    return git_path("parent-branch-rebase-state.json")


def save_state(state: dict) -> None:
    """undo 用の状態を保存する。"""
    path = state_file()
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_state() -> dict:
    """保存済みの undo 情報を読み込む。"""
    path = state_file()
    if not path.exists():
        raise RuntimeError("取り消し可能な rebase の記録がありません")
    return json.loads(path.read_text(encoding="utf-8"))


def confirm_plan(base: str, plan: list[RebaseItem]) -> bool:
    """表示済みの実行計画について、対話形式で確認する。"""
    print_plan(base, plan)
    if not plan:
        return False
    answer = input("この順序で rebase を実行します。続行しますか？ [y/N] ").strip().lower()
    return answer in {"y", "yes"}


def rebase_tree(base: str) -> int:
    """確認後に派生ブランチを親順で rebase する。"""
    plan = build_plan(base)
    if not confirm_plan(base, plan):
        print("キャンセルしました")
        return 0
    ensure_clean_worktree()

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    original_branch = current_branch()
    backups: dict[str, str] = {}
    for item in plan:
        backup = f"refs/parent-branch-rebase/{timestamp}/{item.branch}"
        git("update-ref", backup, git("rev-parse", item.branch))
        backups[item.branch] = backup
    save_state({
        "base": base, "original_branch": original_branch, "backups": backups,
        "plan": [asdict(item) for item in plan], "started_at": timestamp,
    })

    try:
        for item in plan:
            print(f"rebase: {item.branch} onto {item.parent}")
            git("switch", item.branch)
            subprocess.run(["git", "rebase", item.parent], check=True)
        git("switch", original_branch)
    except (OSError, subprocess.CalledProcessError) as exc:
        print("rebase を中断しました。`abort` で現在の rebase を取り消せます。", file=sys.stderr)
        return exc.returncode if isinstance(exc, subprocess.CalledProcessError) else 1
    print("完了しました。必要なら `undo` で実行前の状態へ戻せます。")
    return 0


def abort_rebase() -> int:
    """実行中の rebase を取り消す。"""
    if not git("rebase", "--show-current-patch", check=False):
        print("実行中の rebase はありません")
        return 0
    subprocess.run(["git", "rebase", "--abort"], check=True)
    print("実行中の rebase を取り消しました")
    return 0


def undo_rebase() -> int:
    """バックアップ ref を使って最後の再帰 rebase を取り消す。"""
    ensure_clean_worktree()
    state = load_state()
    original = state["original_branch"]
    for branch, backup in state["backups"].items():
        if branch == current_branch():
            git("reset", "--hard", backup)
        else:
            git("branch", "--force", branch, backup)
    git("switch", original)
    for backup in state["backups"].values():
        git("update-ref", "-d", backup)
    state_file().unlink()
    print("rebase 前の状態へ戻しました")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """コマンドライン引数を定義する。"""
    parser = argparse.ArgumentParser(
        description="引数なしで起点選択から再帰 rebase を対話実行する"
    )
    subparsers = parser.add_subparsers(dest="command")
    identify_parser = subparsers.add_parser("identify", help="ブランチと派生元を表示する")
    identify_parser.add_argument("branch", nargs="?", help="対象ブランチ。省略時はカレントブランチ")
    identify_parser.add_argument("--json", action="store_true", help="JSON で出力する")
    subparsers.add_parser("rebase", help="起点を選択し、計画確認後に再帰 rebase を実行する")
    subparsers.add_parser("abort", help="実行中の rebase を取り消す")
    subparsers.add_parser("undo", help="最後に実行した再帰 rebase を取り消す")
    return parser


def main(argv: list[str] | None = None) -> int:
    """コマンドを実行する。"""
    args = build_parser().parse_args(argv)
    # 引数なしの場合は、このツールの主目的である再帰 rebase を開始する。
    command = args.command or "rebase"
    try:
        if command == "identify":
            result = identify(args.branch)
            if args.json:
                print(json.dumps(asdict(result), ensure_ascii=False))
            else:
                print(f"current branch: {result.current}")
                print(f"parent branch:  {result.parent or 'unknown'}")
                print(f"source:         {result.source}")
            return 0
        if command == "rebase":
            base = select_base()
            return rebase_tree(base)
        if command == "abort":
            return abort_rebase()
        if command == "undo":
            return undo_rebase()
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
