"""Run python -m yince --help from the repository root."""
import argparse
import json
import sys
from pathlib import Path


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "forward":
        from .forward import main as forward
        return forward(args[1:])
    if args and args[0] == "agent":
        from .agent import main as agent
        return agent(args[1:])
    parser = argparse.ArgumentParser(prog="python -m yince")
    sub = parser.add_subparsers(dest="cmd",required=True)
    bench = sub.add_parser("benchmark")
    bench.add_argument("--preset",choices=("quick","full"),default="quick")
    bench.add_argument("--source",type=Path,help="Directory containing the two frozen full_*_deans_60 runs")
    bench.add_argument("--output",type=Path)
    verifier = sub.add_parser("verify")
    verifier.add_argument("summary",type=Path)
    verifier.add_argument("--source",type=Path)
    sub.add_parser("audit")
    sub.add_parser("legacy")
    sub.add_parser("agent")
    sub.add_parser("forward")
    options = parser.parse_args(args)
    from .data import OUTPUT
    if options.cmd=="verify":
        from .benchmark import verify
        verify(options.summary,options.source)
    elif options.cmd=="benchmark":
        from .benchmark import execute
        folder = options.output or OUTPUT
        execute(options.preset,folder,options.source)
        return suite(folder)
    elif options.cmd=="legacy":
        from .legacy import run
        print(run())
    else:
        return suite(OUTPUT)


def suite(folder):
    from .audit import run_suite
    result = run_suite()
    path = folder/"audit"/"summary.json"
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(result,indent=2,allow_nan=False),encoding="utf8")
    print("synthetic audit", {k:v for k,v in result.items() if k!="cases"})
    return int(bool(result["fp"] or result["fn"]))


if __name__=="__main__":
    raise SystemExit(main())

