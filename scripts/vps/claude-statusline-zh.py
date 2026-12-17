#!/usr/bin/python3
"""Two-line Chinese status display for Claude Code on a dark terminal."""

from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
import unicodedata

RESET = "\033[0m"
COLORS = {
    "star": "ED9779", "bright": "F2F6FB", "text": "E0E6EE", "label": "AAC1DB",
    "muted": "8D9CAF", "track": "424E61", "mint": "77D5C3", "gold": "F2C37D", "coral": "FF9579",
}
ANSI = re.compile(r"\033\[[0-9;]*m")
COMPACT_WINDOW = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"


def color(text, name, bold=False):
    if not text:
        return ""
    r, g, b = bytes.fromhex(COLORS[name])
    return f"\033[{'1;' if bold else ''}38;2;{r};{g};{b}m{text}{RESET}"


def usage_color(percent, normal="mint"):
    if percent is None:
        return "muted"
    if percent >= 90:
        return "coral"
    if percent >= 75:
        return "gold"
    return normal


def bar(percent, size):
    # Keep one cell free until the limit is reached, even on a short bar.
    filled = 0
    if percent:
        filled = size if percent >= 100 else max(1, min(size - 1, int(percent * size / 100 + 0.5)))
    return color("▮" * filled, usage_color(percent)) + color("▮" * (size - filled), "track")


def countdown(reset, now, compact=False):
    if reset is None:
        return "—"
    minutes = max(0, math.ceil((reset - now) / 60))
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}天{hours}时"
    if compact:
        return f"{hours}:{minutes:02d}"
    return f"{hours}时{minutes:02d}分" if hours else f"{minutes}分"


def number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(value) and value >= 0:
            return value
    return None


def compact_window(version=None):
    """Prefer the CLI's effective environment, then the adjacent user settings."""
    value = os.environ.get(COMPACT_WINDOW)
    if value is None:
        try:
            settings = json.loads(Path(__file__).with_name("settings.json").read_text(encoding="utf-8"))
            value = (settings.get("env") or {}).get(COMPACT_WINDOW)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, AttributeError) as error:
            print(f"statusline-zh: cannot read compact window from settings: {error}", file=sys.stderr)
            return None
    if value is None:
        return None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([kKmM]?)", str(value).strip())
    if match:
        suffix = match[2].lower()
        cli = re.match(r"^(\d+)\.(\d+)\.(\d+)\b", str(version))
        if suffix and cli and tuple(map(int, cli.groups())) < (2, 1, 304):
            print(f"statusline-zh: {COMPACT_WINDOW} suffix requires Claude Code 2.1.304", file=sys.stderr)
            return None
        limit = float(match[1]) * {"": 1, "k": 1000, "m": 1000000}[suffix]
        if math.isfinite(limit) and limit > 0:
            return max(100000, limit)
    print(f"statusline-zh: ignoring invalid {COMPACT_WINDOW}", file=sys.stderr)
    return None


def terminal_width():
    try:
        columns = int(os.environ.get("COLUMNS", "120"))
    except ValueError:
        columns = 120
    return max(1, columns - 4)


def session_metrics(transcript_path):
    """Reuse the local log tail for the branch and speed, without SSH or Git."""
    if not transcript_path:
        return None, None
    transcript = Path(transcript_path)
    try:
        info = transcript.stat()
    except FileNotFoundError:  # A new session may not have a transcript yet.
        return None, None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("transcript is not a regular file")
    fingerprint = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
    cache_dir = Path(__file__).parent / "cache" / "statusline-zh"
    cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = hashlib.sha256(str(transcript.resolve()).encode()).hexdigest()
    cache_file = cache_dir / (key + ".json")
    try:
        cached = json.loads(cache_file.read_text())
    except FileNotFoundError:
        cached = {}
    except ValueError as error:
        print(f"statusline-zh: rebuilding invalid speed cache: {error}", file=sys.stderr)
        cached = {}
    if not isinstance(cached, dict):
        print("statusline-zh: rebuilding speed cache with invalid structure", file=sys.stderr)
        cached = {}
    if cached.get("version") == 2 and cached.get("fingerprint") == fingerprint:
        measurement = cached.get("measurement")
        if measurement is None or (isinstance(measurement, dict) and number(measurement.get("tps")) is not None):
            return measurement, cached.get("branch")
        print("statusline-zh: rebuilding speed cache with invalid measurement", file=sys.stderr)

    requests, latest, branch = {}, None, None
    with transcript.open("rb") as stream:
        start = max(0, info.st_size - 512 * 1024)
        stream.seek(max(0, start - 1))
        partial = start > 0 and stream.read(1) != b"\n"
        stream.seek(start)
        chunk = stream.read(512 * 1024)
    if partial:
        chunk = chunk.partition(b"\n")[2]
    for line in chunk.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            continue  # An actively written final line is not complete yet.
        record = json.loads(line)
        if not isinstance(record, dict):
            raise ValueError("transcript record is not a JSON object")
        if record.get("type") in ("user", "assistant") and not record.get("isSidechain"):
            branch = record.get("gitBranch")
        if record.get("type") == "api-request" and record.get("id"):
            requests[record.get("id")] = record
        elif record.get("type") == "assistant" and not record.get("isSidechain"):
            # Every content block repeats whole-response usage: use the last
            # block timestamp and its token count, never sum repeated blocks.
            latest = None if record.get("isApiErrorMessage") else record

    measurement = None
    if latest:
        reference = latest.get("requestRef")
        request = requests.get(reference) if reference else None
        count = number(((latest.get("message") or {}).get("usage") or {}).get("output_tokens"))
        if request and count is not None and count > 0:
            began = datetime.fromisoformat(request["timestamp"].replace("Z", "+00:00"))
            ended = datetime.fromisoformat(latest["timestamp"].replace("Z", "+00:00"))
            duration = (ended - began).total_seconds()
            if duration > 0:
                measurement = {"output_tokens": count, "duration_ms": duration * 1000,
                               "tps": count / duration, "completed_at": latest["timestamp"]}
    state = {"version": 2, "fingerprint": fingerprint, "measurement": measurement, "branch": branch}
    fd, temporary = tempfile.mkstemp(prefix=".speed-", dir=cache_dir)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(state, stream, allow_nan=False)
        os.replace(temporary, cache_file)  # mkstemp creates a private 0600 file.
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return measurement, branch


def clean(value):
    return " ".join("".join(c for c in str(value) if c.isprintable()).split())


def tokens(value):
    if value < 10000:
        return str(int(value))
    if value >= 1000000:
        return f"{value / 10000:.0f}万"
    return f"{value / 10000:.1f}".removesuffix(".0") + "万"


def width(text):
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
               for c in ANSI.sub("", text))


def shorten(text, columns):
    if columns <= 0:
        return ""
    if width(text) <= columns:
        return text
    used = 0
    for index, char in enumerate(text):
        used += width(char)
        if used >= columns:
            return text[:index] + "…"
    return text


def pad_left(text, columns):
    return " " * max(0, columns - width(text)) + text


def cache_status(cache, now, compact):
    expiry = number(cache.get("expires_at"))
    label = "缓存 "
    if expiry is not None and expiry <= now:
        value, shade = "过期" if compact else "已过期", "coral"
    elif cache.get("warm") and expiry is not None:
        seconds = math.ceil(expiry - now)
        if compact:
            value = f"{seconds // 60}分" if seconds >= 60 else f"{seconds}秒"
        else:
            label = "缓存剩余 "
            value = "%02d分%02d秒" % divmod(seconds, 60)
        shade = "gold" if seconds <= 300 else "mint"
    elif cache.get("warm") is False:
        value, shade = "冷", "muted"
    else:
        value, shade = "—", "muted"

    # Keep the hit rate and throughput in place as the countdown expires.
    pad = " " * max(0, (9 if compact else 17) - width(label + value))
    marker = "" if compact else color("○ " if shade == "muted" else "● ", shade)
    return marker + color(label, "label") + color(value, shade, bold=True) + pad


def performance(data, now, measurement, error, columns):
    compact = columns < 72
    cache = data.get("prompt_cache") or {}
    parts = [cache_status(cache, now, compact)]
    if columns >= 36:
        ratio = number(cache.get("hit_ratio"))
        hit = f"{ratio * 100:.0f}%" if ratio is not None else "—"
        parts.append(color("命中" if compact else "命中率 ", "muted") + color(hit.rjust(4), "text"))
    if columns >= 52:
        speed = "—"
        if measurement:
            rate = measurement["tps"]
            speed = "<0.1" if rate < 0.1 else f"{rate:.1f}" if rate < 1 else f"{rate:.0f}"
        label = color("速度 ", "muted") if columns >= 88 else ""
        value = color("日志异常", "coral") if error else color(speed.rjust(3), "text") + color(" t/s", "muted")
        parts.append(label + value)
    return (" " if compact else "  " if columns < 96 else "    ").join(parts)


def header(data, now, measurement, error, branch, columns):
    model = data.get("model") or {}
    name = clean(model.get("display_name") or model.get("id") or "模型待更新")
    effort = clean((data.get("effort") or {}).get("level") or "")
    branch = clean(branch or (data.get("worktree") or {}).get("branch") or "")
    metrics = performance(data, now, measurement, error, columns)
    marker = color("✻ ", "star", bold=True)
    room = columns - width(metrics) - 2
    if room < 6:
        return color(shorten(ANSI.sub("", metrics), columns), "text")
    gap = "  " if columns >= 96 else " "
    effort_part = gap + color(effort, "label") if effort else ""
    if width(marker + effort_part) + 4 > room:
        effort_part = ""
    left = marker + color(shorten(name, room - width(marker + effort_part)), "bright", bold=True) + effort_part
    prefix = gap + ("⎇ " if columns >= 60 else "⎇")
    available = room - width(left + prefix)
    if branch and available >= 2:
        left += color(prefix, "muted") + color(shorten(branch, available), "label")
    return left + " " * (columns - width(left + metrics)) + metrics


def progress_rows(context, quotas, columns):
    # Budget for the Chinese labels and timers in terminal cells, not characters.
    if columns >= 92:
        ctx_size, quota_size = 12, 7
    elif columns >= 84:
        ctx_size, quota_size = 9, 6
    elif columns >= 64:
        ctx_size, quota_size = 6, 4
    else:
        ctx_size, quota_size = 5, 3

    parts = []
    for index, (label, pct, detail) in enumerate([context, *quotas]):
        ctx = index == 0
        value = "—" if pct is None else f"{pct:.0f}%"
        part = color(label, "label") + (" " if columns >= 64 else "")
        part += bar(pct, ctx_size if ctx else quota_size)
        part += color(value.rjust(5 if columns >= 92 else 4), usage_color(pct, "bright"), bold=True)
        if ctx and columns >= 76:
            part += " " + color(pad_left(detail, 13), "muted")
        elif not ctx:
            clock_width = (4, 7)[index - 1] if columns < 64 else (7, 8)[index - 1]
            part += color((" ↻ " if columns >= 96 else " ") + pad_left(detail, clock_width), "muted")
        parts.append(part)

    space = columns - sum(map(width, parts))
    if space >= 2:
        return parts[0] + " " * ((space + 1) // 2) + parts[1] + " " * (space // 2) + parts[2]

    # Very narrow terminals wrap at whole metrics, keeping both reset timers.
    lines = []
    for part in parts:
        if width(part) > columns:
            part = color(shorten(ANSI.sub("", part), columns), "text")
        if lines and width(lines[-1] + "  " + part) <= columns:
            lines[-1] += "  " + part
        else:
            lines.append(part)
    return "\n".join(lines)


def main():
    data = json.load(sys.stdin)
    columns = terminal_width()
    now = time.time()
    context = data.get("context_window") or {}
    usage = context.get("current_usage")
    total = None
    if isinstance(usage, dict):
        counts = [number(usage.get(key)) for key in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
        if all(value is not None for value in counts):
            total = sum(counts)
    compact = compact_window(data.get("version"))
    model_limit = number(context.get("context_window_size"))
    limit = min(compact, model_limit) if compact and model_limit else compact or model_limit
    percent = 100 * total / limit if total is not None and limit else None
    counts = (tokens(total) if total is not None else "—") + "/" + (tokens(limit) if limit else "—")
    rate = data.get("rate_limits") or {}
    quotas = []
    for key, label in (("five_hour", "5小时"), ("seven_day", "7天")):
        window = rate.get(key) or {}
        pct = number(window.get("used_percentage"))
        reset = number(window.get("resets_at"))
        if reset is not None and reset <= now:
            pct, reset = None, None
        quotas.append((label, pct, countdown(reset, now, compact=columns < 64)))

    error = False
    try:
        measurement, branch = session_metrics(data.get("transcript_path"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"statusline-zh: speed unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
        measurement, branch, error = None, None, True
    print(header(data, now, measurement, error, branch, columns))
    print(progress_rows(("上下文", percent, counts), quotas, columns))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, AttributeError) as error:
        print("状态栏：数据读取失败")
        print(f"statusline-zh: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(1)
