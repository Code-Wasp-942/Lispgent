"""实验运行器：三种对照模式（full / tools-only / frozen）。

用法：
    python experiment.py --mode frozen --gens 3
    python experiment.py --mode full --gens 10 --seed 42 --model deepseek-chat
"""
import argparse
import sys

from host.runtime import Runtime, load_config


def main():
    ap = argparse.ArgumentParser(description="Agent 演化实验平台")
    ap.add_argument("--mode", choices=["full", "tools-only", "frozen"],
                    default=None, help="对照组模式（默认取 config.yaml）")
    ap.add_argument("--gens", type=int, default=None, help="演化代数")
    ap.add_argument("--seed", type=int, default=None, help="随机种子")
    ap.add_argument("--model", default=None, help="LLM 模型名")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--experiment", default=None, help="实验名（runs/ 子目录名）")
    ap.add_argument("--mock", action="store_true",
                    help="强制使用离线 mock LLM（覆盖 config.yaml）")
    args = ap.parse_args()

    cfg = load_config(args.config)
    mode = args.mode or cfg.get("mode", "full")
    gens = args.gens or cfg.get("gens", 5)
    if args.seed is not None:
        cfg["seed"] = args.seed
    if args.model:
        cfg["model"] = args.model
    if args.mock:
        cfg["mock_llm"] = True
    name = args.experiment or f"{mode}_seed{cfg.get('seed', 42)}"

    rt = Runtime(cfg, mode, gens, name)
    rt.run()
    if rt.stopped:
        print(f"[宿主] 实验结束（{rt.stopped}）")
    else:
        print("[宿主] 实验正常结束")


if __name__ == "__main__":
    sys.exit(main())
