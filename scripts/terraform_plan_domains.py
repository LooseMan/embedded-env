#!/usr/bin/env python3
"""Terraform の plan を JSON 化し、管理対象 libvirt_domain 名を表示する。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator


SCRIPT_DIR = Path(__file__).resolve().parent
REPOSITORY_ROOT = SCRIPT_DIR.parent
DEFAULT_TERRAFORM_DIR = REPOSITORY_ROOT / "terraform" / "two-libvirt-vm"
DEFAULT_PLAN_FILE = DEFAULT_TERRAFORM_DIR / "tmp"
DEFAULT_JSON_FILE = DEFAULT_TERRAFORM_DIR / "all-noPC1.json"


def run(command: list[str], *, cwd: Path) -> None:
    """コマンドを表示して実行する。"""
    print(f"+ {' '.join(command)}", flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def run_capture(command: list[str], *, cwd: Path) -> str:
    """標準出力を受け取って返す。"""
    print(f"+ {' '.join(command)} > output", flush=True)
    result = subprocess.run(
        command,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def iter_objects(value: Any) -> Iterator[dict[str, Any]]:
    """jq の ``.. | objects`` 相当で、配下の辞書を再帰的に返す。"""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from iter_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from iter_objects(child)


def managed_domain_names(plan: dict[str, Any]) -> Iterator[str]:
    """planned_values.root_module から管理対象 libvirt_domain 名を抽出する。"""
    root_module = plan.get("planned_values", {}).get("root_module", {})
    for resource in iter_objects(root_module):
        if resource.get("type") != "libvirt_domain":
            continue
        if resource.get("mode") != "managed":
            continue

        values = resource.get("values")
        if isinstance(values, dict) and isinstance(values.get("name"), str):
            yield values["name"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--terraform-dir",
        type=Path,
        default=DEFAULT_TERRAFORM_DIR,
        help=f"Terraform 作業ディレクトリ (既定: {DEFAULT_TERRAFORM_DIR})",
    )
    parser.add_argument(
        "--plan-file",
        type=Path,
        default=DEFAULT_PLAN_FILE,
        help=f"terraform plan の出力ファイル (既定: {DEFAULT_PLAN_FILE})",
    )
    parser.add_argument(
        "--json-file",
        type=Path,
        default=DEFAULT_JSON_FILE,
        help=f"terraform show -json の出力ファイル (既定: {DEFAULT_JSON_FILE})",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    terraform_dir = args.terraform_dir.resolve()
    plan_file = args.plan_file.resolve()
    json_file = args.json_file.resolve()

    try:
        run(["terraform", "plan", f"-out={plan_file}"], cwd=terraform_dir)
        plan_json = run_capture(["terraform", "show", "-json", str(plan_file)], cwd=terraform_dir)
        json_file.write_text(plan_json, encoding="utf-8")
        plan = json.loads(plan_json)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    for name in managed_domain_names(plan):
        print(name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
