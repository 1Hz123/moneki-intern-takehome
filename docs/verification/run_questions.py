"""验收例题：按 questions.jsonl 打真实服务，逐条判定 PASS / FAIL。

用法（服务要先起来）：

    cd starter
    .venv\\Scripts\\python.exe -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8000

    # 另开一个终端，仓库根目录
    python docs/verification/run_questions.py
    python docs/verification/run_questions.py --base http://127.0.0.1:8000 --only 指标

只用标准库，不依赖项目里的包，评审机器上直接能跑。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUESTIONS = HERE / "questions.jsonl"


def fetch(url: str, payload: dict | None = None) -> dict:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def dig(payload: dict, dotted: str):
    node = payload
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return "<缺失>"
        node = node[part]
    return node


def check_chat(case: dict, base: str) -> tuple[bool, list[str]]:
    payload = fetch(base + "/api/chat", {"question": case["question"]})
    answer = " ".join(str(payload.get("answer", "")).split())
    expect = case["expect"]
    problems: list[str] = []

    if expect.get("type") and payload.get("answer_type") != expect["type"]:
        problems.append(f"类型是 {payload.get('answer_type')}，期望 {expect['type']}")
    for needle in expect.get("contains", []):
        if needle not in answer:
            problems.append(f"缺少「{needle}」")
    for needle in expect.get("not_contains", []):
        if needle in answer:
            problems.append(f"不该出现「{needle}」")
    cited = {
        item.get("doc_id") if isinstance(item, dict) else item
        for item in (payload.get("citations") or [])
    }
    for doc_id in expect.get("citations", []):
        if doc_id not in cited:
            problems.append(f"引用里没有 {doc_id}（实际 {sorted(cited)}）")
    return (not problems), problems or [answer[:90]]


def check_http(case: dict, base: str) -> tuple[bool, list[str]]:
    payload = fetch(base + case["path"])
    problems: list[str] = []
    for dotted, want in case["expect"].get("equals", {}).items():
        got = dig(payload, dotted)
        if isinstance(want, float):
            if not isinstance(got, (int, float)) or abs(float(got) - want) > 0.011:
                problems.append(f"{dotted} = {got}，期望 {want}")
        elif got != want:
            problems.append(f"{dotted} = {got}，期望 {want}")
    # 清洗台账里的键必须还在（值为 0 也算通过），用来盯住口径字段没被改动
    removed = dig(payload, "cleaning_report.removed")
    for key in case["expect"].get("removed_keys", []):
        if not isinstance(removed, dict) or key not in removed:
            problems.append(f"cleaning_report.removed 里没有 {key} 键")
    return (not problems), problems or ["OK"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--only", default=None, help="只跑某个分组，例如 指标 / 历史版本 / 边界")
    parser.add_argument(
        "--questions",
        default=str(QUESTIONS),
        help="题库文件，默认 docs/verification/questions.jsonl；换数据集时指到 questions_alt.jsonl",
    )
    args = parser.parse_args()
    base = args.base.rstrip("/")
    questions = Path(args.questions)

    cases = [
        json.loads(line)
        for line in questions.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.only:
        cases = [case for case in cases if case["group"] == args.only]

    passed = 0
    failed: list[tuple[str, list[str]]] = []
    for case in cases:
        label = f"{case['id']} [{case['group']}] {case.get('question') or case.get('path')}"
        try:
            if case["kind"] == "chat":
                ok, detail = check_chat(case, base)
            else:
                ok, detail = check_http(case, base)
        except urllib.error.HTTPError as exc:
            ok, detail = False, [f"HTTP {exc.code}"]
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, [f"请求失败：{exc}"]

        if ok:
            passed += 1
            print(f"PASS {label}")
        else:
            failed.append((label, detail))
            print(f"FAIL {label}")
            for item in detail:
                print(f"     - {item}")

    print(f"\n合计 {passed} PASS / {len(failed)} FAIL / {len(cases)} 条")
    if failed:
        print("失败明细：")
        for label, detail in failed:
            print(f"  - {label}")
            for item in detail:
                print(f"      {item}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
