"""zee | Friday close validation. Only a fixed status can leave the runner."""
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import quote_core as core


ROOT = Path(__file__).resolve().parent
PROVIDERS = ("sina", "tencent")
MAX_BODY = 200_000
REPO = "andrew670005/fyp-stock-workbench"
UTC = timezone.utc


def session_state(contract, observed):
    """Gate network use on both certified calendars and the Shanghai clock."""
    local = core._utc(observed).astimezone(core.CHINA)
    day = local.date().isoformat()
    calendars = [contract["calendars"][exchange] for exchange in ("XSHG", "XSHE")]
    for calendar in calendars:
        bounds = calendar["official_overlap"]
        if not bounds["start"] <= day <= bounds["end"]:
            return "calendar_unavailable"
    if local.weekday() != 4:
        return "outside_window"
    sessions = [day in calendar["dates"] for calendar in calendars]
    if sessions == [False, False]:
        return "holiday"
    if not all(sessions):
        return "calendar_unavailable"
    return "ready" if local.time() >= time(16) else "outside_window"


def check_close(contract, bodies, observed):
    """Require two complete seven-stock batches, each carrying its own close."""
    if set(bodies) != set(PROVIDERS) or len(contract["stocks"]) != 7:
        raise ValueError("Incomplete close.")
    items = [dict(stock, asset_type="stock") for stock in contract["stocks"]]
    parsed = {}
    for provider in PROVIDERS:
        stamp = observed[provider] if isinstance(observed, dict) else observed
        if session_state(contract, stamp) != "ready":
            raise ValueError("Outside the verified close.")
        batch = core.parse_quotes(provider, bodies[provider], items, stamp)
        core.validate_session(batch, contract["calendars"], stamp, contract["market"])
        parsed[provider] = batch
    check = core.cross_check(parsed["sina"], parsed["tencent"], contract["max_timestamp_skew_seconds"])
    if check["count"] != 7 or any(row["comparison_mode"] != "same_closed_session_not_simultaneous"
                                  for row in check["details"]):
        raise ValueError("One or more updates precede the close cutoff.")


def read_bounded(url, limit, timeout, referer=None):
    headers = {"User-Agent": "Mozilla/5.0 (zee stock workbench)"}
    if referer:
        headers["Referer"] = referer
    elif url.startswith("https://api.github.com/") and os.environ.get("ACTIONS_READ_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["ACTIONS_READ_TOKEN"]
    with urlopen(Request(url, headers=headers), timeout=timeout) as response:
        data = response.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError("Invalid response size.")
    return data


def eligible_run(contract, now):
    """Use public run metadata to prevent closely spaced network attempts across runners.

    Look at both live triggers. A previous attempt can have received a rate-limit
    response, so wait out the longer project interval before contacting either feed.
    A re-run cannot make a second request under the same run ID.
    """
    if (os.environ.get("GITHUB_REPOSITORY") != REPO or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_EVENT_NAME") not in ("schedule", "workflow_dispatch")
            or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
        return False
    current = int(os.environ["GITHUB_RUN_ID"])
    floor = now - timedelta(seconds=max(2400, contract["cooldown_seconds"]))
    for event in ("schedule", "workflow_dispatch"):
        query = urlencode({"event": event, "branch": "main", "per_page": 10})
        url = f"https://api.github.com/repos/{REPO}/actions/workflows/weekly-close.yml/runs?{query}"
        runs = json.loads(read_bounded(url, 500_000, 10))["workflow_runs"]
        if not isinstance(runs, list):
            raise ValueError("Unavailable run history.")
        for run in runs:
            if run["id"] == current or run["status"] == "queued":
                continue
            if run["status"] != "completed" or core._utc(run["updated_at"]) >= floor:
                return False
    return True


def source_worker(source, contract):
    """Fetch one bounded raw response in an isolated worker."""
    symbols = ",".join(core._symbol(dict(s, asset_type="stock")) for s in contract["stocks"])
    return read_bounded(core.ENDPOINTS[source] + symbols, MAX_BODY, contract["timeout_seconds"],
                        "https://finance.sina.com.cn/")


def live(contract):
    now = datetime.now(UTC)
    state = session_state(contract, now)
    if state != "ready":
        return state
    try:
        if not eligible_run(contract, now):
            return "cooldown"
    except Exception:
        return "history_unavailable"
    stamps, bodies, digests = {}, {}, {}
    with tempfile.TemporaryDirectory(prefix="zee-close-") as folder:
        for source in PROVIDERS:
            try:
                worker_env = dict(os.environ, ZEE_INTERNAL_SOURCE="1")
                worker_env.pop("ACTIONS_READ_TOKEN", None)
                subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--source", source],
                               cwd=folder, env=worker_env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                               timeout=contract["timeout_seconds"] + 2)
            except (OSError, subprocess.SubprocessError):
                return source + "_unavailable"
            bodies[source] = (Path(folder) / source).read_bytes()
            stamps[source] = datetime.now(UTC)
            digests[source] = hashlib.sha256(bodies[source]).digest()
        check_close(contract, bodies, stamps)
        saved = {s: (Path(folder) / s).read_bytes() for s in PROVIDERS}
        if any(hashlib.sha256(saved[s]).digest() != digests[s] for s in PROVIDERS):
            return "rejected"
        check_close(contract, saved, stamps)
    return "verified"


def main(args):
    try:
        contract = json.loads((ROOT / "contract.json").read_text(encoding="utf-8"))
        if len(args) == 2 and args[0] == "--source" and args[1] in PROVIDERS:
            # The worker writes only inside its parent's temporary directory.
            if os.environ.get("ZEE_INTERNAL_SOURCE") != "1":
                raise ValueError("Private worker required.")
            (Path.cwd() / args[1]).write_bytes(source_worker(args[1], contract))
            return 0
        if args:
            raise ValueError("Unexpected arguments.")
        status = live(contract)
    except Exception:
        status = "rejected"
    print(status)
    return 0 if status in ("verified", "holiday", "outside_window") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
