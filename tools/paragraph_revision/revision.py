"""Offline CLI for the Word paragraph revision engine. No model or application startup."""
import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "package/backend"))
from app.services.paragraph_revision import Example, check_text, learn, revise, signature


def main():
    parser = argparse.ArgumentParser(description="在本地按上下文编辑一段文字，输出候选和原文偏移")
    parser.add_argument("input", type=Path)
    parser.add_argument("--examples", type=Path, nargs=2, metavar=("BEFORE", "AFTER"),
                        help="逐行对应的原稿和改稿，请事先移除待改原段")
    parser.add_argument("--transfer-only", action="store_true", help="只使用例句中匹配的短语")
    parser.add_argument("--protect", action="append", default=[])
    args = parser.parse_args()
    text = args.input.read_text(encoding="utf-8-sig").removesuffix("\n")
    check_text(text)
    examples = []
    if args.examples:
        a, b = [p.read_text(encoding="utf-8-sig").splitlines() for p in args.examples]
        if not a or len(a) != len(b):
            parser.error("两份参考文件应逐行对应且非空")
        if any(text.strip() == line.strip() for line in a):
            parser.error("例句含待改原段，请从两份示例中成对移除该行，避免用答案验证自身")
        examples = learn(zip(a, b), args.protect)
    elif args.transfer_only:
        parser.error("--transfer-only 需要提供 --examples")
    result, edits = revise(text, examples, args.protect, style=not args.transfer_only)
    print(json.dumps({"text": result, "edits": [asdict(e) for e in edits]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
