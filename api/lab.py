"""Fixed, read-only local research publications. Never expose commands or raw paths."""
from datetime import datetime, timezone
from pathlib import Path
import json

BASE = Path(__file__).resolve().parents[1] / "model-test" / "outputs" / "yince"


def project(value, keys):
    if not isinstance(value,dict):
        raise ValueError("expected object")
    return {key:value[key] for key in keys.split() if key in value}


def publication(base=BASE):
    snapshot = base / "published.json"
    if snapshot.is_file():
        if snapshot.stat().st_size > 8_000_000:
            raise ValueError("Unexpected public snapshot size")
        result = json.loads(snapshot.read_bytes())
        if not isinstance(result.get("published_at"), str) or result["forward"]["live"]["models"] != []:
            raise ValueError("Invalid public snapshot")
        return result
    return local_results(base)


def local_results(base):
    result = {}
    for section in ("full","quick","legacy","audit","agent","forward"):
        try:
            path = base / section / "summary.json"
            if path.stat().st_size > 8_000_000:
                raise ValueError("unexpected size")
            raw = json.loads(path.read_text(encoding="utf8"))
            if not isinstance(raw,dict):
                raise ValueError("invalid document")
            if section in {"quick","full"}:
                data = project(raw,"protocol source fingerprint run")
                data["markets"] = [project(m,"market included universe cost_rate sessions symbol_days quality folds excluded metrics dates curves") for m in raw["markets"]]
            elif section=="legacy":
                data = project(raw,"rows groups fixed_positions unique_scores matched_groups max_return_error fixed_half_mean_sharpe changed_prefix checked_prefix replacement_changed_prefix comparison corrected_changed_prefix corrected_checked_prefix corrected_groups corrected_rows source_window")
            elif section=="forward":
                data = project(raw,"generated_at status mode")
                data["live"] = project(raw["live"],"decisions executions latest_date watchlist models")
                data["replay"] = project(raw["replay"],"aggregate status")
                data["replay"]["periods"] = {r["market"]:[r["start"],r["end"],r["days"]]
                                             for r in raw["replay"].get("models",[])}
                data["alert_count"] = len(raw.get("alerts",[]))
                data["excluded_count"] = len(raw["replay"].get("excluded",[]))
            elif section=="agent":
                data = project(raw,"engine model task_count conditions")
            else:
                data = project(raw,"tp tn fp fn seconds cases")
            json.dumps(data,allow_nan=False)
            result[section] = data
        except (OSError,KeyError,ValueError,TypeError):
            result[section] = None
    try:
        study = json.loads((base / "agent" / "study.json").read_text(encoding="utf8"))
        if result.get("agent") and result["agent"]["model"]==study["model"]:
            result["agent"]["study"] = dict(affected=[r["affected"] for r in study["blocks"]],
                reviewer=study["roles"]["reviewer"]["response"]["choice"],verdict=study["verdict"])
    except (OSError,KeyError,TypeError,ValueError):
        pass
    try:
        stats = json.loads((base / "robustness" / "summary.json").read_bytes())
        if result.get("full") and stats["fingerprint"] == result["full"]["fingerprint"]:
            rows = stats["comparisons"]["20"]
            if len(rows) == 60:
                result["full"]["adjustment"] = dict(
                    total=len(rows), unadjusted=sum(r["p"]<=.05 for r in rows),
                    adjusted=sum(r["holm"]<=.05 for r in rows), repetitions=stats["repetitions"])
    except (OSError,KeyError,TypeError,ValueError):
        pass
    try:
        sealed = json.loads((base / "researcher" / "momentum" / "summary.json").read_bytes())
        if result.get("agent") and sealed.get("status")=="sealed":
            result["agent"]["loop"] = project(sealed,"trials calls tokens actions choice verdict holdout_reads")
    except (OSError,KeyError,AttributeError,TypeError,ValueError):
        pass
    return result


def export_snapshot(destination, base=BASE):
    """Prepare a read-only release. No local updates or individual positions."""
    result = local_results(base)
    if not all(result.get(k) for k in ("full", "legacy", "agent", "audit", "forward")):
        raise ValueError("Missing local studies")
    if not result["full"].get("adjustment") or not result["agent"].get("loop"):
        raise ValueError("Incomplete paired checks or agent study")
    result["published_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result["forward"]["live"]["models"] = []
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    temporary.write_text(encoded, encoding="utf8")
    temporary.replace(destination)


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "output" / "yince-published.json"
    export_snapshot(target)
    print(target)
