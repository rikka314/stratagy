"""Summarize local trial exports without embedding comments or collecting identifiers."""
import argparse
import json
from hashlib import sha256
from pathlib import Path
from statistics import median

ACTIONS = ("market", "model", "probe", "forward")


def summarize(directory):
    seen, durations = set(), []
    counts = dict.fromkeys(ACTIONS, 0)
    rejected, duplicates, completed = 0, 0, 0
    for file in sorted(directory.glob("yince-feedback-*.json")):
        try:
            if file.stat().st_size > 64000:
                raise ValueError
            raw = file.read_bytes()
            fingerprint = sha256(raw).digest()
            if fingerprint in seen:
                duplicates += 1
                continue
            event = json.loads(raw)
            if not isinstance(event,dict) or event["schema"] != 1:
                raise ValueError
            actions, elapsed = event["firstActions"], event["elapsed"]
            if not isinstance(actions,dict) or type(elapsed) is not int or elapsed<0:
                raise ValueError
            if any(type(t) is not int or t<0 or t>elapsed for t in actions.values()):
                raise ValueError
            seen.add(fingerprint)
            durations.append(elapsed)
            for step in ACTIONS:
                counts[step] += int(step in actions)
            completed += int(all(step in actions for step in ACTIONS))
        except (ValueError,KeyError,OSError,TypeError):
            rejected += 1
    return dict(exports=len(durations), rejected=rejected, identical_copies=duplicates,
                completed=completed, actions=counts,
                median_seconds_to_export=median(durations) if durations else None)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("expect a directory containing exports")
    print(json.dumps(summarize(args.directory), indent=2))

