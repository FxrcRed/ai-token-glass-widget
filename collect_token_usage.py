import contextlib
import ctypes
from ctypes import wintypes
import datetime
import io
import json
import os
import re
import sqlite3
import threading
from collections import defaultdict

try:
    import compression.zstd as _zstd_mod
except Exception:
    _zstd_mod = None

try:
    import zstandard as _zstd_ext
except Exception:
    _zstd_ext = None


LOCAL_TZ = datetime.datetime.now().astimezone().tzinfo
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_archive_path():
    env_path = os.environ.get("TOKEN_GLASS_ARCHIVE_PATH", "").strip()
    if env_path:
        return os.path.abspath(os.path.expanduser(env_path))
    local_archive = os.path.join(SCRIPT_DIR, "history_archive.json")
    if os.path.isfile(local_archive):
        return local_archive
    sidecar_archive = os.path.join(
        os.path.expanduser("~"),
        ".gemini",
        "config",
        "sidecars",
        "daily-token-report",
        "history_archive.json",
    )
    if os.path.isfile(sidecar_archive):
        return sidecar_archive
    return local_archive


def _resolve_dashboard_html_path():
    env_path = os.environ.get("TOKEN_GLASS_DASHBOARD_HTML", "").strip()
    if env_path:
        return os.path.abspath(os.path.expanduser(env_path))
    home = os.path.expanduser("~")
    for candidate_dir in (os.path.join(home, "Desktop"), os.path.join(home, "OneDrive", "Desktop")):
        if os.path.isdir(candidate_dir):
            return os.path.join(candidate_dir, "token-dashboard.html")
    return os.path.join(SCRIPT_DIR, "token-dashboard.html")


ARCHIVE_PATH = _resolve_archive_path()
DESKTOP_HTML_PATH = _resolve_dashboard_html_path()
ALL_SOURCES = ("cc", "cx", "ag", "dsh")
ACTIVE_SOURCES = ("cx", "ag", "dsh")
MAX_DECOMPRESSED_BYTES = 128 * 1024 * 1024  # 128 MiB cap per session file
_ARCHIVE_LOCK = threading.Lock()
_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_KERNEL32 = None
if os.name == "nt":
    try:
        _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _KERNEL32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        _KERNEL32.CreateMutexW.restype = wintypes.HANDLE
        _KERNEL32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        _KERNEL32.WaitForSingleObject.restype = wintypes.DWORD
        _KERNEL32.ReleaseMutex.argtypes = [wintypes.HANDLE]
        _KERNEL32.ReleaseMutex.restype = wintypes.BOOL
        _KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
        _KERNEL32.CloseHandle.restype = wintypes.BOOL
    except Exception:
        _KERNEL32 = None


@contextlib.contextmanager
def _cross_process_lock(name="Local\\DailyTokenReport_ArchiveLock_v1", timeout_ms=15000):
    """Serialize archive/HTML writes across both threads and separate OS processes (widget + midnight sidecar)."""
    with _ARCHIVE_LOCK:
        if _KERNEL32 is None:
            yield
            return
        handle = _KERNEL32.CreateMutexW(None, False, name)
        if not handle:
            raise OSError(f"Failed to acquire cross-process mutex: {name}")
        acquired = False
        try:
            WAIT_OBJECT_0 = 0x00000000
            WAIT_ABANDONED = 0x00000080
            res = _KERNEL32.WaitForSingleObject(handle, int(timeout_ms))
            if res not in (WAIT_OBJECT_0, WAIT_ABANDONED):
                raise TimeoutError(f"Timed out waiting for cross-process lock: {name}")
            acquired = True
            yield
        finally:
            if acquired:
                _KERNEL32.ReleaseMutex(handle)
            _KERNEL32.CloseHandle(handle)


def _atomic_write_text(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _safe_int(val):
    if isinstance(val, bool) or val is None:
        return 0
    try:
        n = int(val)
        return n if n > 0 else 0
    except (TypeError, ValueError):
        return 0


def _validate_iso_day(candidate):
    if not isinstance(candidate, str) or not _ISO_DAY_RE.match(candidate):
        return None
    try:
        datetime.date.fromisoformat(candidate)
        return candidate
    except ValueError:
        return None


def _iter_session_lines(path, max_bytes=MAX_DECOMPRESSED_BYTES):
    """Stream text lines from plain or zstd-compressed session files with a strict decompressed byte cap."""
    is_zstd = path.endswith(".zstd") or path.endswith(".zst")
    if is_zstd:
        f_bin = None
        if _zstd_mod is not None and hasattr(_zstd_mod, "open"):
            raw_stream = _zstd_mod.open(path, "rb")
        elif _zstd_ext is not None:
            f_bin = open(path, "rb")
            raw_stream = _zstd_ext.ZstdDecompressor().stream_reader(f_bin)
        else:
            return

        total_bytes = 0
        remainder = b""
        try:
            while True:
                chunk = raw_stream.read(65536)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    break
                buf = remainder + chunk
                parts = buf.splitlines()
                if buf.endswith((b"\n", b"\r")):
                    remainder = b""
                else:
                    remainder = parts.pop() if parts else buf
                for raw_line in parts:
                    yield raw_line.decode("utf-8", errors="ignore")
            if remainder and total_bytes <= max_bytes:
                yield remainder.decode("utf-8", errors="ignore")
        finally:
            try:
                raw_stream.close()
            except Exception:
                pass
            if f_bin is not None:
                try:
                    f_bin.close()
                except Exception:
                    pass
    else:
        total_bytes = 0
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                total_bytes += len(line)
                if total_bytes > max_bytes:
                    break
                yield line.rstrip("\r\n")


def empty_bucket():
    return {"total": 0, "cache_read": 0, "cache_write": 0, "new_in": 0, "out": 0, "has_detail": False}


def add_bucket(dst, src):
    dst["total"] += _safe_int(src.get("total"))
    dst["cache_read"] += _safe_int(src.get("cache_read"))
    dst["cache_write"] += _safe_int(src.get("cache_write"))
    dst["new_in"] += _safe_int(src.get("new_in"))
    dst["out"] += _safe_int(src.get("out"))
    if src.get("has_detail"):
        dst["has_detail"] = True


def to_local_day(ts):
    if not ts or isinstance(ts, bool):
        return None
    if isinstance(ts, (int, float)):
        try:
            sec = ts / 1000.0 if ts > 1e11 else ts
            return datetime.datetime.fromtimestamp(sec, LOCAL_TZ).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(ts, str) and len(ts) >= 19:
        try:
            dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return dt.astimezone(LOCAL_TZ).strftime("%Y-%m-%d")
        except Exception:
            return _validate_iso_day(ts[:10])
    if isinstance(ts, str) and len(ts) >= 10:
        return _validate_iso_day(ts[:10])
    return None


def norm_path(p):
    p = os.path.abspath(p)
    if p.startswith("\\\\?\\"):
        p = p[4:]
    return os.path.normcase(os.path.normpath(p))


def _file_sig(path):
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size)


def _parse_claude_file(path):
    days = defaultdict(empty_bucket)
    models = defaultdict(int)
    records = {}
    unkeyed = []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"usage"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                usage = msg.get("usage")
                if not isinstance(usage, dict):
                    continue
                inp = _safe_int(usage.get("input_tokens"))
                cw = _safe_int(usage.get("cache_creation_input_tokens"))
                cr = _safe_int(usage.get("cache_read_input_tokens"))
                out = _safe_int(usage.get("output_tokens"))
                if not (inp or cw or cr or out):
                    continue
                model = str(msg.get("model") or "unknown")
                ts = obj.get("timestamp") or ""
                mid = msg.get("id")
                rid = obj.get("requestId")
                rec = (inp, cw, cr, out, model, ts)
                if mid or rid:
                    key = (str(rid or ""), str(mid or ""))
                    prev = records.get(key)
                    if prev is None or (
                        out >= prev[3]
                        and (inp + cw + cr + out) >= (prev[0] + prev[1] + prev[2] + prev[3])
                    ):
                        records[key] = rec
                else:
                    unkeyed.append(rec)
    except Exception:
        return {}, {}, 0, False

    all_recs = list(records.values()) + unkeyed
    for inp, cw, cr, out, model, ts in all_recs:
        tot = inp + cw + cr + out
        models[model] += tot
        d = to_local_day(ts)
        if d:
            b = days[d]
            b["total"] += tot
            b["cache_read"] += cr
            b["cache_write"] += cw
            b["new_in"] += inp
            b["out"] += out
            b["has_detail"] = True
    return dict(days), dict(models), len(all_recs), True


def collect_claude(claude_dir, cache=None):
    days = defaultdict(empty_bucket)
    models = defaultdict(int)
    files_cnt = 0
    responses_cnt = 0

    projects_dir = os.path.join(claude_dir, "projects")
    if not os.path.isdir(projects_dir):
        return days, models, {"files": 0, "responses": 0}

    file_cache = cache.setdefault("cc_files", {}) if cache is not None else None
    seen_paths = set()

    for root, _, files in os.walk(projects_dir):
        for fn in files:
            if not fn.endswith(".jsonl"):
                continue
            files_cnt += 1
            path = os.path.join(root, fn)
            seen_paths.add(path)
            try:
                sig = _file_sig(path)
            except OSError:
                continue
            if file_cache is not None and path in file_cache and file_cache[path][0] == sig:
                f_days, f_models, f_resp = file_cache[path][1]
            else:
                f_days, f_models, f_resp, ok = _parse_claude_file(path)
                if ok and file_cache is not None:
                    file_cache[path] = (sig, (f_days, f_models, f_resp))
            responses_cnt += f_resp
            for d, b in f_days.items():
                add_bucket(days[d], b)
            for m, v in f_models.items():
                models[m] += v

    if file_cache is not None:
        for stale in list(file_cache.keys()):
            if stale not in seen_paths:
                del file_cache[stale]

    return days, models, {"files": files_cnt, "responses": responses_cnt}


def _parse_codex_jsonl_file(rpath, fallback_ts=None):
    days = defaultdict(empty_bucket)
    prev = None
    cur_model = "unknown"
    tot_added = 0
    found = False
    try:
        with open(rpath, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"turn_context"' in line or '"session_meta"' in line:
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            payload_m = obj.get("payload")
                            m = payload_m.get("model") if isinstance(payload_m, dict) else None
                            if m:
                                cur_model = str(m)
                    except Exception:
                        pass
                if '"token_count"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                payload = obj.get("payload")
                if not isinstance(payload, dict) or payload.get("type") != "token_count":
                    continue
                info = payload.get("info")
                tu = info.get("total_token_usage") if isinstance(info, dict) else None
                if not isinstance(tu, dict):
                    continue
                t_in = _safe_int(tu.get("input_tokens"))
                t_cac = _safe_int(tu.get("cached_input_tokens"))
                t_cw = _safe_int(tu.get("cache_write_input_tokens"))
                t_out = _safe_int(tu.get("output_tokens"))
                t_tot = _safe_int(tu.get("total_tokens")) or (t_in + t_out)
                cur = (t_in, t_cac, t_cw, t_out, t_tot)
                if prev is None:
                    d_in, d_cac, d_cw, d_out, d_tot = cur
                else:
                    if cur == prev:
                        continue
                    d_in = max(0, t_in - prev[0])
                    d_cac = max(0, t_cac - prev[1])
                    d_cw = max(0, t_cw - prev[2])
                    d_out = max(0, t_out - prev[3])
                    d_tot = max(0, t_tot - prev[4])
                prev = cur
                if not d_tot:
                    continue
                found = True
                tot_added += d_tot
                d = to_local_day(obj.get("timestamp")) or to_local_day(fallback_ts)
                if d:
                    b = days[d]
                    b["total"] += d_tot
                    b["cache_read"] += d_cac
                    b["cache_write"] += d_cw
                    b["new_in"] += max(0, d_in - d_cac)
                    b["out"] += d_out
                    b["has_detail"] = True
    except Exception:
        return {}, 0, cur_model, False, False
    return dict(days), tot_added, cur_model, found, True


def collect_codex(codex_dir, cache=None):
    days = defaultdict(empty_bucket)
    models = defaultdict(int)
    total_threads = 0
    detailed_threads = 0
    seen_rollouts = set()
    seen_basenames = set()

    file_cache = cache.setdefault("cx_files", {}) if cache is not None else None
    seen_cache_keys = set()

    def get_parsed(rpath, fallback_ts=None):
        np = norm_path(rpath)
        key = (np, fallback_ts or 0)
        seen_cache_keys.add(key)
        try:
            sig = _file_sig(rpath)
        except OSError:
            return {}, 0, "unknown", False
        if file_cache is not None and key in file_cache and file_cache[key][0] == sig:
            return file_cache[key][1]
        f_days, tot_added, cur_model, found, ok = _parse_codex_jsonl_file(rpath, fallback_ts)
        res = (f_days, tot_added, cur_model, found)
        if ok and file_cache is not None:
            file_cache[key] = (sig, res)
        return res

    state_db = os.path.join(codex_dir, "state_5.sqlite")
    if os.path.isfile(state_db):
        conn = None
        try:
            escaped_db = state_db.replace("%", "%25").replace("?", "%3F").replace("#", "%23")
            conn = sqlite3.connect(f"file:{escaped_db}?mode=ro", uri=True, timeout=5.0)
            rows = conn.execute(
                "SELECT id, rollout_path, created_at, updated_at, tokens_used, model FROM threads"
            ).fetchall()
        except Exception:
            rows = []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

        codex_root_norm = norm_path(codex_dir)
        total_threads = len(rows)
        for _, rpath, created_at, updated_at, tok, model in rows:
            tok = _safe_int(tok)
            m = str(model) if model else "unknown"
            if tok > 0:
                models[m] += tok
            rpath_valid = False
            if isinstance(rpath, str) and rpath and rpath.lower().endswith(".jsonl") and os.path.isfile(rpath):
                np = norm_path(rpath)
                try:
                    rpath_valid = os.path.commonpath([codex_root_norm, np]) == codex_root_norm
                except ValueError:
                    rpath_valid = False
            if rpath_valid:
                seen_rollouts.add(np)
                seen_basenames.add(os.path.basename(np))
                detailed_threads += 1
                f_days, _, _, parsed = get_parsed(rpath, updated_at or created_at)
                if parsed:
                    for d, b in f_days.items():
                        add_bucket(days[d], b)
                elif tok > 0:
                    d = to_local_day(updated_at) or to_local_day(created_at)
                    if d:
                        days[d]["total"] += tok
            elif tok > 0:
                d = to_local_day(updated_at) or to_local_day(created_at)
                if d:
                    days[d]["total"] += tok

    for sub in ("sessions", "archived_sessions"):
        sub_dir = os.path.join(codex_dir, sub)
        if not os.path.isdir(sub_dir):
            continue
        for root, _, files in os.walk(sub_dir):
            for fn in files:
                if not fn.endswith(".jsonl"):
                    continue
                p = norm_path(os.path.join(root, fn))
                bn = os.path.basename(p)
                if p in seen_rollouts or bn in seen_basenames:
                    continue
                seen_rollouts.add(p)
                seen_basenames.add(bn)
                f_days, extra_tot, extra_model, _ = get_parsed(p, None)
                if extra_tot > 0:
                    total_threads += 1
                    detailed_threads += 1
                    models[extra_model] += extra_tot
                    for d, b in f_days.items():
                        add_bucket(days[d], b)

    if file_cache is not None:
        for stale in list(file_cache.keys()):
            if stale not in seen_cache_keys:
                del file_cache[stale]

    return days, models, {"threads": total_threads, "detailed_threads": detailed_threads}


def _parse_antigravity_file(path):
    days = defaultdict(empty_bucket)
    models = defaultdict(int)
    steps = 0
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if "input_tokens" not in line and "output_tokens" not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                inp = _safe_int(obj.get("input_tokens"))
                cac = _safe_int(obj.get("cache_read_tokens"))
                out = _safe_int(obj.get("output_tokens"))
                if not (inp or cac or out):
                    continue
                steps += 1
                tot = inp + cac + out
                m = str(obj.get("model") or "unknown")
                models[m] += tot
                d = to_local_day(obj.get("created_at"))
                if d:
                    b = days[d]
                    b["total"] += tot
                    b["cache_read"] += cac
                    b["new_in"] += inp
                    b["out"] += out
                    b["has_detail"] = True
    except Exception:
        return {}, {}, 0, False
    return dict(days), dict(models), steps, True


def collect_antigravity(brain_dir, cache=None):
    days = defaultdict(empty_bucket)
    models = defaultdict(int)
    convs = 0
    steps = 0
    if not os.path.isdir(brain_dir):
        return days, models, {"convs": 0, "steps": 0}

    file_cache = cache.setdefault("ag_files", {}) if cache is not None else None
    seen_paths = set()

    for entry in os.listdir(brain_dir):
        p = os.path.join(brain_dir, entry, ".system_generated", "logs", "transcript.jsonl")
        if not os.path.isfile(p):
            continue
        seen_paths.add(p)
        try:
            sig = _file_sig(p)
        except OSError:
            continue
        if file_cache is not None and p in file_cache and file_cache[p][0] == sig:
            f_days, f_models, f_steps = file_cache[p][1]
        else:
            f_days, f_models, f_steps, ok = _parse_antigravity_file(p)
            if ok and file_cache is not None:
                file_cache[p] = (sig, (f_days, f_models, f_steps))
        if f_steps > 0:
            convs += 1
            steps += f_steps
            for d, b in f_days.items():
                add_bucket(days[d], b)
            for m, v in f_models.items():
                models[m] += v

    if file_cache is not None:
        for stale in list(file_cache.keys()):
            if stale not in seen_paths:
                del file_cache[stale]

    return days, models, {"convs": convs, "steps": steps}


def _parse_deepseek_session_file(path):
    days = defaultdict(empty_bucket)
    models = defaultdict(int)
    calls = 0
    session_id = os.path.basename(os.path.dirname(path))
    try:
        for line in _iter_session_lines(path):
            if not line:
                continue
            if '"type": "session"' in line or '"type":"session"' in line:
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        data_s = obj.get("data")
                        sid = (data_s.get("sessionId") if isinstance(data_s, dict) else None) or obj.get("sessionId")
                        if sid:
                            session_id = str(sid)
                except Exception:
                    pass
                continue
            if "assistant/message" not in line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict) or obj.get("type") != "assistant/message":
                continue
            data = obj.get("data")
            if not isinstance(data, dict):
                continue
            msg = data.get("message")
            msg = msg if isinstance(msg, dict) else {}
            usage = msg.get("usage") or data.get("usage")
            if not isinstance(usage, dict):
                continue
            inp = _safe_int(usage.get("inputTokens") if usage.get("inputTokens") is not None else usage.get("input_tokens"))
            out = _safe_int(usage.get("outputTokens") if usage.get("outputTokens") is not None else usage.get("output_tokens"))
            cr = _safe_int(usage.get("cacheReadTokens") if usage.get("cacheReadTokens") is not None else usage.get("cache_read_tokens"))
            cw = _safe_int(usage.get("cacheWriteTokens") if usage.get("cacheWriteTokens") is not None else usage.get("cache_write_tokens"))
            tot = _safe_int(usage.get("totalTokens") if usage.get("totalTokens") is not None else usage.get("total_tokens")) or (inp + out + cr + cw)
            if not tot:
                continue
            calls += 1
            src = msg.get("source")
            model = str((src.get("model") if isinstance(src, dict) else None) or "deepseek-unknown")
            models[model] += tot
            d = to_local_day(obj.get("time") or obj.get("timestamp"))
            if d:
                b = days[d]
                b["total"] += tot
                b["cache_read"] += cr
                b["cache_write"] += cw
                b["new_in"] += inp
                b["out"] += out
                b["has_detail"] = True
    except Exception:
        return {}, {}, 0, session_id, False
    return dict(days), dict(models), calls, session_id, True


def collect_deepseek(dsh_dir, cache=None):
    days = defaultdict(empty_bucket)
    models = defaultdict(int)
    sessions_cnt = 0
    calls_cnt = 0
    seen_session_ids = set()

    if not os.path.isdir(dsh_dir):
        return days, models, {"sessions": 0, "calls": 0}

    file_cache = cache.setdefault("dsh_files", {}) if cache is not None else None
    seen_paths = set()

    sessions_root = os.path.join(dsh_dir, "sessions")
    if os.path.isdir(sessions_root):
        for root, _, files in os.walk(sessions_root):
            # Prefer .v4.jsonl.zstd over plain .jsonl if both exist in same session folder
            picked = None
            for fn in sorted(files):
                if fn.endswith(".jsonl.zstd") or fn.endswith(".jsonl.zst"):
                    picked = os.path.join(root, fn)
                    break
            if picked is None:
                for fn in sorted(files):
                    if fn.endswith(".jsonl"):
                        picked = os.path.join(root, fn)
                        break
            if not picked:
                continue
            seen_paths.add(picked)
            try:
                sig = _file_sig(picked)
            except OSError:
                continue
            if file_cache is not None and picked in file_cache and file_cache[picked][0] == sig:
                f_days, f_models, f_calls, sid = file_cache[picked][1]
                ok = True
            else:
                f_days, f_models, f_calls, sid, ok = _parse_deepseek_session_file(picked)
                if ok and file_cache is not None:
                    file_cache[picked] = (sig, (f_days, f_models, f_calls, sid))
            if ok:
                folder_id = os.path.basename(root)
                seen_session_ids.add(folder_id)
                if sid:
                    seen_session_ids.add(sid)
            if ok and f_calls > 0:
                sessions_cnt += 1
                calls_cnt += f_calls
                for d, b in f_days.items():
                    add_bucket(days[d], b)
                for m, v in f_models.items():
                    models[m] += v

    # Fallback: session_projcache for any session whose zstd/jsonl log was pruned
    proj_dir = os.path.join(dsh_dir, "storages", "session_projcache", "sessions")
    if os.path.isdir(proj_dir):
        for fn in os.listdir(proj_dir):
            if not fn.endswith(".json"):
                continue
            sid = fn[:-5]
            if sid in seen_session_ids:
                continue
            p = os.path.join(proj_dir, fn)
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    obj = json.load(f)
                if not isinstance(obj, dict):
                    continue
                rec = obj.get("record")
                rec = rec if isinstance(rec, dict) else {}
                rows = rec.get("rows")
                rows = rows if isinstance(rows, dict) else {}
                tu_row = rows.get("tokenUsage")
                tu_val = tu_row.get("val") if isinstance(tu_row, dict) else None
                tu = tu_val.get("totals") if isinstance(tu_val, dict) else None
                if not isinstance(tu, dict):
                    continue
                inp = _safe_int(tu.get("uncachedInputTokens"))
                out = _safe_int(tu.get("outputTokens"))
                cr = _safe_int(tu.get("cacheReadTokens"))
                cw = _safe_int(tu.get("cacheWriteTokens"))
                tot = inp + out + cr + cw
                if not tot:
                    continue
                cu_row = rows.get("costUsage")
                cu = cu_row.get("val") if isinstance(cu_row, dict) else None
                cu = cu if isinstance(cu, dict) else {}
                step_start = cu.get("stepStart")
                ident = rec.get("identity")
                ts = (step_start.get("at") if isinstance(step_start, dict) else None) or (
                    ident.get("createdAt") if isinstance(ident, dict) else None
                )
                d = to_local_day(ts)
                if d:
                    b = days[d]
                    b["total"] += tot
                    b["cache_read"] += cr
                    b["cache_write"] += cw
                    b["new_in"] += inp
                    b["out"] += out
                    b["has_detail"] = True
                by_m = cu.get("byModel")
                if isinstance(by_m, dict) and by_m:
                    for m, mv in by_m.items():
                        if not isinstance(mv, dict):
                            continue
                        mt = (
                            _safe_int(mv.get("input"))
                            + _safe_int(mv.get("output"))
                            + _safe_int(mv.get("cacheRead"))
                            + _safe_int(mv.get("cacheWrite"))
                        )
                        if mt:
                            models[str(m)] += mt
                else:
                    models[str(cu.get("model") or "deepseek-unknown")] += tot
                sessions_cnt += 1
                seen_session_ids.add(sid)
            except Exception:
                continue

    if file_cache is not None:
        for stale in list(file_cache.keys()):
            if stale not in seen_paths:
                del file_cache[stale]

    return days, models, {"sessions": sessions_cnt, "calls": calls_cnt}


def merge_bucket(old_b, new_b):
    if not old_b:
        return dict(new_b)
    old_tot = _safe_int(old_b.get("total"))
    new_tot = _safe_int(new_b.get("total"))
    if new_tot == 0 and old_tot > 0:
        return dict(old_b)
    if old_tot > new_tot:
        # Preserve archived details when partial raw logs for that day were pruned
        if old_b.get("has_detail") or not new_b.get("has_detail"):
            return dict(old_b)
        merged = dict(new_b)
        merged["total"] = old_tot
        return merged
    merged = dict(new_b)
    if old_b.get("has_detail") and not new_b.get("has_detail"):
        merged["cache_read"] = _safe_int(old_b.get("cache_read"))
        merged["cache_write"] = _safe_int(old_b.get("cache_write"))
        merged["new_in"] = _safe_int(old_b.get("new_in"))
        merged["out"] = _safe_int(old_b.get("out"))
        merged["has_detail"] = True
    return merged


def merge_archive(days_map, models_map, meta):
    with _cross_process_lock():
        archive = {
            "days": {},
            "models": {k: {} for k in ALL_SOURCES},
            "meta": {},
        }
        if os.path.isfile(ARCHIVE_PATH):
            try:
                with open(ARCHIVE_PATH, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
            except Exception as exc:
                # Never overwrite an existing archive with an empty dict on read/parse failure!
                raise RuntimeError(f"Refusing to overwrite unreadable archive {ARCHIVE_PATH}: {exc}") from exc
            if not isinstance(loaded, dict) or not isinstance(loaded.get("days", {}), dict):
                raise RuntimeError(f"Refusing to overwrite malformed archive structure: {ARCHIVE_PATH}")
            archive = loaded

        arc_days = archive.setdefault("days", {})
        all_day_keys = {k for k in arc_days.keys() if _validate_iso_day(k)}
        for src in ALL_SOURCES:
            all_day_keys |= {k for k in days_map[src].keys() if _validate_iso_day(k)}

        new_arc_days = {}
        for d in sorted(all_day_keys):
            old_entry = arc_days.get(d) or {}
            new_arc_days[d] = {
                src: merge_bucket(old_entry.get(src), days_map[src].get(d, empty_bucket()))
                for src in ALL_SOURCES
            }
        archive["days"] = new_arc_days

        arc_models = archive.setdefault("models", {})
        for src in ALL_SOURCES:
            old_map = arc_models.get(src) or {}
            merged_m = dict(old_map)
            for m, val in models_map[src].items():
                if val >= merged_m.get(m, 0):
                    merged_m[m] = val
            arc_models[src] = merged_m

        archive["meta"] = meta
        archive["updated_at"] = datetime.datetime.now(LOCAL_TZ).isoformat()

        _atomic_write_text(ARCHIVE_PATH, json.dumps(archive, ensure_ascii=False, indent=2))
        return archive


def friendly_model_name(raw):
    mapping = {
        "gemini-4-neon-medium": "Gemini 4 Neon (Med)",
        "gemini-4-neon-high": "Gemini 4 Neon (High)",
        "gemini-4-neon-xhigh": "Gemini 4 Neon (xHigh)",
        "gemini-4-neon-low": "Gemini 4 Neon (Low)",
        "gemini-4-hydrogen-xhigh": "Gemini 4 Hydrogen (xHigh)",
        "gemini-4-hydrogen-medium": "Gemini 4 Hydrogen (Med)",
        "gemini-4-hydrogen-tiered-high": "Gemini 4 Hydrogen Tiered",
        "gemini-4-argon-high": "Gemini 4 Argon (High)",
        "claude-sonnet-5-5-medium": "Claude Sonnet 5.5 (Med)",
        "claude-sonnet-5-5-low": "Claude Sonnet 5.5 (Low)",
        "claude-opus-5-5-medium": "Claude Opus 5.5 (Med)",
        "deepseek-flash": "DeepSeek Flash",
        "deepseek-v4-pro": "DeepSeek V4 Pro",
        "deepseek-v4-flash": "DeepSeek V4 Flash",
    }
    return mapping.get(raw, raw)


def build_dashboard_data(archive):
    arc_days = archive["days"]
    now = datetime.datetime.now(LOCAL_TZ)
    today = now.date()
    yesterday = today - datetime.timedelta(days=1)

    sorted_existing = sorted(k for k in arc_days.keys() if _validate_iso_day(k))
    if sorted_existing:
        start_d = datetime.date.fromisoformat(sorted_existing[0])
        end_d = max(datetime.date.fromisoformat(sorted_existing[-1]), today)
    else:
        start_d = today - datetime.timedelta(days=13)
        end_d = today

    continuous_days = []
    cur = start_d
    while cur <= end_d:
        ds = cur.strftime("%Y-%m-%d")
        row = arc_days.get(ds) or {}
        cc = row.get("cc") or empty_bucket()
        cx = row.get("cx") or empty_bucket()
        ag = row.get("ag") or empty_bucket()
        dsh = row.get("dsh") or empty_bucket()
        continuous_days.append(
            {
                "day": ds,
                "cc": cc["total"],
                "cx": cx["total"],
                "ag": ag["total"],
                "dsh": dsh["total"],
                "cc_cr": cc["cache_read"],
                "cc_cw": cc["cache_write"],
                "cc_in": cc["new_in"],
                "cc_out": cc["out"],
                "cx_cr": cx["cache_read"],
                "cx_cw": cx["cache_write"],
                "cx_in": cx["new_in"],
                "cx_out": cx["out"],
                "cx_det": bool(cx.get("has_detail")),
                "ag_cr": ag["cache_read"],
                "ag_in": ag["new_in"],
                "ag_out": ag["out"],
                "dsh_cr": dsh["cache_read"],
                "dsh_cw": dsh["cache_write"],
                "dsh_in": dsh["new_in"],
                "dsh_out": dsh["out"],
            }
        )
        cur += datetime.timedelta(days=1)

    def sum_tool(prefix):
        tot = sum(d[prefix] for d in continuous_days)
        cr = sum(d[f"{prefix}_cr"] for d in continuous_days)
        cw = sum(d.get(f"{prefix}_cw", 0) for d in continuous_days)
        ni = sum(d[f"{prefix}_in"] for d in continuous_days)
        ou = sum(d[f"{prefix}_out"] for d in continuous_days)
        det_tot = cr + cw + ni + ou
        return {
            "total": tot,
            "cache_read": cr,
            "cache_write": cw,
            "new_in": ni,
            "out": ou,
            "detailed_total": det_tot,
            "net": cw + ni + ou,
        }

    totals = {src: sum_tool(src) for src in ALL_SOURCES}
    grand_total = sum(totals[s]["total"] for s in ALL_SOURCES)
    active_grand_total = sum(totals[s]["total"] for s in ACTIVE_SOURCES)
    active_net_total = sum(totals[s]["net"] for s in ACTIVE_SOURCES)

    monthly_map = defaultdict(lambda: {"cc": 0, "cx": 0, "ag": 0, "dsh": 0})
    for d in continuous_days:
        mo = d["day"][:7]
        for s in ALL_SOURCES:
            monthly_map[mo][s] += d[s]
    monthly = [
        {
            "month": mo,
            "cc": v["cc"],
            "cx": v["cx"],
            "ag": v["ag"],
            "dsh": v["dsh"],
            "active_total": v["cx"] + v["ag"] + v["dsh"],
            "total": v["cc"] + v["cx"] + v["ag"] + v["dsh"],
        }
        for mo, v in sorted(monthly_map.items())
    ]

    all_models = []
    for src in ALL_SOURCES:
        for m, val in (archive.get("models", {}).get(src) or {}).items():
            if val > 0:
                all_models.append({"src": src, "model": friendly_model_name(m), "total": val})
    all_models.sort(key=lambda x: x["total"], reverse=True)

    def day_summary(day_key):
        row = arc_days.get(day_key) or {}
        vals = {s: (row.get(s) or {}).get("total", 0) for s in ALL_SOURCES}
        nets = {
            s: ((row.get(s) or {}).get("cache_write", 0)
                + (row.get(s) or {}).get("new_in", 0)
                + (row.get(s) or {}).get("out", 0))
            for s in ALL_SOURCES
        }
        active_tot = vals["cx"] + vals["ag"] + vals["dsh"]
        active_net = nets["cx"] + nets["ag"] + nets["dsh"]
        return {
            "day": day_key,
            **vals,
            "net": nets,
            "active_total": active_tot,
            "active_net": active_net,
            "total": active_tot + vals["cc"],
            "total_net": active_net + nets["cc"],
        }

    return {
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S %z"),
        "date_range": {"min": start_d.strftime("%Y-%m-%d"), "max": end_d.strftime("%Y-%m-%d")},
        "meta": archive.get("meta") or {},
        "grand_total": grand_total,
        "active_grand_total": active_grand_total,
        "active_net_total": active_net_total,
        "totals": totals,
        "yesterday": day_summary(yesterday.strftime("%Y-%m-%d")),
        "today": day_summary(today.strftime("%Y-%m-%d")),
        "days": continuous_days,
        "monthly": monthly,
        "models": all_models,
    }


DASHBOARD_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AI Token 用量看板 · Codex / Antigravity / DeepSeek Harness</title>
  <style>
    :root {
      --bg: #f7f8fa;
      --card: #ffffff;
      --border: #e5e7eb;
      --fg: #111827;
      --muted: #6b7280;
      --subtle: #f3f4f6;
      --cx: #2563eb;
      --ag: #059669;
      --dsh: #6366f1;
      --cc: #d97706;
      --c-cache: #3b82f6;
      --c-write: #8b5cf6;
      --c-newin: #f59e0b;
      --c-out: #10b981;
      --shadow: 0 1px 3px rgba(0, 0, 0, 0.05);
    }
    html[data-theme="dark"] {
      --bg: #0f1117;
      --card: #161922;
      --border: #262b38;
      --fg: #f3f4f6;
      --muted: #9ca3af;
      --subtle: #1f2430;
      --cx: #60a5fa;
      --ag: #34d399;
      --dsh: #818cf8;
      --cc: #f59e0b;
      --c-cache: #60a5fa;
      --c-write: #a78bfa;
      --c-newin: #fbbf24;
      --c-out: #34d399;
      --shadow: 0 1px 4px rgba(0, 0, 0, 0.3);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--fg);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      font-size: 14px;
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }
    .wrap { max-width: 1140px; margin: 0 auto; padding: 24px 20px 44px; }
    .header {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 12px; margin-bottom: 20px;
    }
    .title { font-size: 22px; font-weight: 700; margin: 0; letter-spacing: -0.02em; }
    .subtitle { font-size: 13px; color: var(--muted); margin-top: 2px; }
    .btn {
      background: var(--card); color: var(--fg); border: 1px solid var(--border);
      padding: 6px 12px; border-radius: 8px; font-size: 12px; font-weight: 500;
      cursor: pointer; transition: all 120ms ease;
    }
    .btn:hover { background: var(--subtle); }
    .btn.active { background: var(--fg); color: var(--bg); border-color: var(--fg); }
    .btn.hist-on { border-color: var(--cc); color: var(--cc); }
    .kpi-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 14px; margin-bottom: 18px;
    }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 12px; padding: 16px 18px; box-shadow: var(--shadow);
    }
    .kpi-label { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); font-weight: 500; }
    .dot { width: 9px; height: 9px; border-radius: 3px; display: inline-block; flex-shrink: 0; }
    .kpi-val { font-size: 26px; font-weight: 700; margin: 6px 0 4px; font-variant-numeric: tabular-nums; letter-spacing: -0.02em; }
    .kpi-sub { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
    .panel-head {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 10px; margin-bottom: 14px;
    }
    .panel-title { font-size: 15px; font-weight: 600; margin: 0; }
    .btn-group { display: inline-flex; flex-wrap: wrap; gap: 6px; }
    .readout {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 10px; margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border);
      font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums;
    }
    .readout strong { color: var(--fg); }
    .two-col { display: grid; grid-template-columns: 1.15fr 1fr; gap: 16px; margin-top: 18px; }
    @media (max-width: 900px) { .two-col { grid-template-columns: 1fr; } }
    .model-row {
      display: grid; grid-template-columns: 185px 1fr 105px; align-items: center;
      gap: 10px; padding: 6px 0; font-size: 13px;
    }
    .model-name { display: flex; align-items: center; gap: 7px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
    .track { height: 10px; background: var(--subtle); border-radius: 5px; overflow: hidden; }
    .fill { height: 100%; border-radius: 5px; }
    .model-num { text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }
    .model-num span { color: var(--muted); font-weight: 400; font-size: 12px; margin-left: 4px; }
    .cache-card {
      background: var(--subtle); border: 1px solid var(--border);
      border-radius: 10px; padding: 12px 14px; margin-bottom: 10px;
    }
    .cache-card:last-child { margin-bottom: 0; }
    .cache-bar { height: 12px; border-radius: 6px; overflow: hidden; display: flex; margin: 8px 0; background: var(--border); }
    .cache-stats { display: flex; flex-wrap: wrap; gap: 8px 14px; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
    .cache-stats strong { color: var(--fg); }
    .legend { display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: var(--muted); margin-top: 10px; }
    .legend-item { display: inline-flex; align-items: center; gap: 5px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
    th, td { padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: right; }
    th:first-child, td:first-child { text-align: left; }
    th { color: var(--muted); font-weight: 500; font-size: 12px; }
    tr:last-child td { border-bottom: none; }
    .bar-col { cursor: pointer; }
    .bar-col .hl { opacity: 0; transition: opacity 100ms ease; }
    .bar-col:hover .hl, .bar-col[data-sel="true"] .hl { opacity: 0.12; }
    .footer { margin-top: 18px; font-size: 12px; color: var(--muted); display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <div>
        <h1 class="title">AI Token 用量总看板</h1>
        <div id="subhead" class="subtitle"></div>
      </div>
      <div class="btn-group">
        <button id="hist-toggle" class="btn">含历史数据（Claude）：关</button>
        <button id="theme-toggle" class="btn">切换深色 / 浅色</button>
      </div>
    </div>

    <div id="kpi-grid" class="kpi-grid"></div>

    <div class="card">
      <div class="panel-head">
        <h2 class="panel-title">每日 Token 消耗趋势（含缓存）</h2>
        <div class="btn-group">
          <div id="range-btns" class="btn-group">
            <button class="btn active" data-range="30">近 30 天</button>
            <button class="btn" data-range="14">近 14 天</button>
            <button class="btn" data-range="all">全部历史</button>
          </div>
          <div id="src-btns" class="btn-group" style="margin-left: 6px;"></div>
        </div>
      </div>
      <div id="daily-svg"></div>
      <div id="daily-readout" class="readout"></div>
    </div>

    <div class="two-col">
      <div class="card">
        <div class="panel-head">
          <h2 class="panel-title">模型分布排行</h2>
          <div id="model-src-btns" class="btn-group"></div>
        </div>
        <div id="models-list"></div>
      </div>

      <div class="card">
        <div class="panel-head">
          <h2 class="panel-title">缓存命中与净消耗结构</h2>
        </div>
        <div id="cache-box"></div>
        <div class="legend">
          <span class="legend-item"><span class="dot" style="background:var(--c-cache)"></span>缓存命中读取</span>
          <span class="legend-item"><span class="dot" style="background:var(--c-write)"></span>缓存写入</span>
          <span class="legend-item"><span class="dot" style="background:var(--c-newin)"></span>普通新输入</span>
          <span class="legend-item"><span class="dot" style="background:var(--c-out)"></span>模型输出</span>
        </div>
      </div>
    </div>

    <div class="card" style="margin-top: 18px;">
      <div class="panel-head">
        <h2 class="panel-title">按月汇总</h2>
      </div>
      <div style="overflow-x:auto;">
        <table>
          <thead id="monthly-head"></thead>
          <tbody id="monthly-body"></tbody>
        </table>
      </div>
    </div>

    <div class="footer">
      <div id="footer-left"></div>
      <div>本地离线生成 · 自动合并历史永久存档（旧日志被清理后历史数据不丢失）</div>
    </div>
  </div>

  <script>
    const DATA = __DATA_JSON__;

    const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const savedTheme = localStorage.getItem("token_dash_theme");
    document.documentElement.dataset.theme = savedTheme || (prefersDark ? "dark" : "light");
    document.getElementById("theme-toggle").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("token_dash_theme", next);
    });

    let includeHistory = false;
    let activeRange = "30";
    let activeSrc = "all";
    let modelSrc = "all";
    let selDayKey = null;

    function escapeHtml(str) {
      return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }
    function fmtTok(n) {
      if (!n) return "0";
      if (n >= 1e8) return (n / 1e8).toFixed(2) + " 亿";
      if (n >= 1e4) return (n / 1e4).toFixed(0) + " 万";
      return n.toLocaleString("zh-CN");
    }
    function fmtAxis(n) {
      if (n === 0) return "0";
      if (n >= 1e8) return (n / 1e8).toFixed(1).replace(/\.0$/, "") + "亿";
      if (n >= 1e4) return (n / 1e4).toFixed(n >= 1e5 ? 0 : 1).replace(/\.0$/, "") + "万";
      if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k";
      return String(Math.round(n));
    }
    function niceAxisMax(maxRaw) {
      if (!maxRaw || maxRaw <= 0) return 1;
      const exp = Math.pow(10, Math.floor(Math.log10(maxRaw)));
      const frac = maxRaw / exp;
      const nice = frac <= 1 ? 1 : frac <= 1.5 ? 1.5 : frac <= 2 ? 2 : frac <= 3 ? 3 : frac <= 5 ? 5 : 10;
      return nice * exp;
    }
    function pct(part, whole) {
      return whole ? ((part / whole) * 100).toFixed(1) + "%" : "0.0%";
    }
    function colorOf(s) {
      return s === "cx" ? "var(--cx)" : s === "ag" ? "var(--ag)" : s === "dsh" ? "var(--dsh)" : "var(--cc)";
    }

    function renderAll() {
      const histBtn = document.getElementById("hist-toggle");
      histBtn.textContent = includeHistory ? "含历史数据（Claude）：开" : "含历史数据（Claude）：关";
      histBtn.classList.toggle("hist-on", includeHistory);

      document.getElementById("subhead").textContent =
        `统计区间：${DATA.date_range.min} 至 ${DATA.date_range.max} · 最后更新：${DATA.generated_at}`;
      const yTot = includeHistory ? DATA.yesterday.total : DATA.yesterday.active_total;
      const tTot = includeHistory ? DATA.today.total : DATA.today.active_total;
      document.getElementById("footer-left").textContent =
        `昨日（${DATA.yesterday.day}）合计 ${fmtTok(yTot)} · 今日（${DATA.today.day}）截至更新 ${fmtTok(tTot)}`;

      const sumTotal = includeHistory ? DATA.grand_total : DATA.active_grand_total;
      const sumNet = DATA.active_net_total + (includeHistory ? DATA.totals.cc.net : 0);
      const base = sumTotal || 1;

      const kpis = [
        {
          label: includeHistory ? "四家累计总计（含历史 Claude）" : "活跃三家累计总计（含缓存）",
          dot: null,
          val: fmtTok(sumTotal),
          sub: `已知净消耗 ${fmtTok(sumNet)} · 昨日 ${fmtTok(yTot)}`
        },
        {
          label: "Codex",
          dot: "var(--cx)",
          val: fmtTok(DATA.totals.cx.total),
          sub: `占比 ${pct(DATA.totals.cx.total, base)} · 净消耗 ${fmtTok(DATA.totals.cx.net)}`
        },
        {
          label: "Antigravity",
          dot: "var(--ag)",
          val: fmtTok(DATA.totals.ag.total),
          sub: `占比 ${pct(DATA.totals.ag.total, base)} · 净消耗 ${fmtTok(DATA.totals.ag.net)}`
        },
        {
          label: "DeepSeek Harness",
          dot: "var(--dsh)",
          val: fmtTok(DATA.totals.dsh.total),
          sub: `占比 ${pct(DATA.totals.dsh.total, base)} · 净消耗 ${fmtTok(DATA.totals.dsh.net)}`
        }
      ];
      if (includeHistory) {
        kpis.push({
          label: "Claude Code（历史归档）",
          dot: "var(--cc)",
          val: fmtTok(DATA.totals.cc.total),
          sub: `占比 ${pct(DATA.totals.cc.total, base)} · 净消耗 ${fmtTok(DATA.totals.cc.net)}`
        });
      }
      document.getElementById("kpi-grid").innerHTML = kpis.map(k => `
        <div class="card">
          <div class="kpi-label">${k.dot ? `<span class="dot" style="background:${k.dot}"></span>` : ""}${k.label}</div>
          <div class="kpi-val">${k.val}</div>
          <div class="kpi-sub">${k.sub}</div>
        </div>
      `).join("");

      if (!includeHistory && activeSrc === "cc") activeSrc = "all";
      if (!includeHistory && modelSrc === "cc") modelSrc = "all";

      const srcDefs = [
        ["all", "全部"],
        ["cx", "Codex"],
        ["ag", "Antigravity"],
        ["dsh", "DeepSeek"]
      ];
      if (includeHistory) srcDefs.push(["cc", "Claude"]);

      document.getElementById("src-btns").innerHTML = srcDefs.map(([k, lbl]) =>
        `<button class="btn ${activeSrc === k ? "active" : ""}" data-src="${k}">${lbl}</button>`
      ).join("");
      document.querySelectorAll("#src-btns .btn").forEach(btn => {
        btn.addEventListener("click", () => {
          activeSrc = btn.dataset.src;
          selDayKey = null;
          renderAll();
        });
      });

      document.getElementById("model-src-btns").innerHTML = srcDefs.map(([k, lbl]) =>
        `<button class="btn ${modelSrc === k ? "active" : ""}" data-msrc="${k}">${lbl}</button>`
      ).join("");
      document.querySelectorAll("#model-src-btns .btn").forEach(btn => {
        btn.addEventListener("click", () => {
          modelSrc = btn.dataset.msrc;
          renderModels();
          document.querySelectorAll("#model-src-btns .btn").forEach(b => b.classList.toggle("active", b === btn));
        });
      });

      renderDaily();
      renderModels();
      renderCache();
      renderMonthly();
    }

    function getFilteredDays() {
      const days = DATA.days;
      if (activeRange === "14") return days.slice(-14);
      if (activeRange === "30") return days.slice(-30);
      return days;
    }

    function renderDaily() {
      const list = getFilteredDays();
      const vals = list.map(d => {
        const cx = activeSrc === "all" || activeSrc === "cx" ? d.cx : 0;
        const ag = activeSrc === "all" || activeSrc === "ag" ? d.ag : 0;
        const dsh = activeSrc === "all" || activeSrc === "dsh" ? d.dsh : 0;
        const cc = includeHistory && (activeSrc === "all" || activeSrc === "cc") ? d.cc : 0;
        return { day: d.day, raw: d, cx, ag, dsh, cc, total: cx + ag + dsh + cc };
      });
      const maxRaw = Math.max(...vals.map(v => v.total), 1);
      const yMax = niceAxisMax(maxRaw);

      let peakDay = vals[0]?.day;
      let peakVal = -1;
      vals.forEach(v => { if (v.total > peakVal) { peakVal = v.total; peakDay = v.day; } });
      if (!selDayKey || !vals.some(v => v.day === selDayKey)) selDayKey = peakDay;

      const W = 980, H = 260;
      const padL = 52, padR = 14, padT = 16, padB = 30;
      const cw = W - padL - padR, ch = H - padT - padB;
      const colW = cw / Math.max(vals.length, 1);
      const barW = Math.max(4, Math.min(28, colW * 0.68));
      const ticks = [0, 0.25, 0.5, 0.75, 1].map(r => r * yMax);
      const labelStep = vals.length > 35 ? Math.ceil(vals.length / 12) : vals.length > 18 ? 3 : 1;

      let svg = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;">`;
      ticks.forEach(t => {
        const y = padT + ch - (t / yMax) * ch;
        svg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="var(--border)" stroke-dasharray="${t === 0 ? '' : '3 3'}" />`;
        svg += `<text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="12" fill="var(--muted)">${fmtAxis(t)}</text>`;
      });

      vals.forEach((v, i) => {
        const center = padL + colW * i + colW / 2;
        const x = center - barW / 2;
        let curY = padT + ch;
        const isSel = v.day === selDayKey;
        svg += `<g class="bar-col" data-day="${escapeHtml(v.day)}" data-sel="${isSel}">`;
        svg += `<rect class="hl" x="${(padL + colW * i + 1).toFixed(1)}" y="${padT}" width="${Math.max(2, colW - 2).toFixed(1)}" height="${ch}" rx="3" fill="var(--fg)" />`;
        for (const [val, col] of [[v.cc, "var(--cc)"], [v.cx, "var(--cx)"], [v.ag, "var(--ag)"], [v.dsh, "var(--dsh)"]]) {
          const hRaw = (val / yMax) * ch;
          if (hRaw > 0.4) {
            const h = Math.max(1.5, hRaw);
            curY -= h;
            svg += `<rect x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="2" fill="${col}" />`;
          }
        }
        if (i % labelStep === 0 || i === vals.length - 1) {
          svg += `<text x="${center.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="12" fill="${isSel ? 'var(--fg)' : 'var(--muted)'}" font-weight="${isSel ? '600' : '400'}">${escapeHtml(v.day.slice(5))}</text>`;
        }
        svg += `</g>`;
      });
      svg += `</svg>`;
      const wrap = document.getElementById("daily-svg");
      wrap.innerHTML = svg;

      const byDay = Object.fromEntries(vals.map(v => [v.day, v]));
      wrap.querySelectorAll(".bar-col").forEach(el => {
        const day = el.dataset.day;
        const pick = () => {
          selDayKey = day;
          wrap.querySelectorAll(".bar-col").forEach(n => { n.dataset.sel = n.dataset.day === day ? "true" : "false"; });
          updateReadout(byDay[day]);
        };
        el.addEventListener("mouseenter", pick);
        el.addEventListener("click", pick);
      });
      if (byDay[selDayKey]) updateReadout(byDay[selDayKey]);
    }

    function updateReadout(v) {
      const r = v.raw;
      const parts = [
        `<strong>${escapeHtml(v.day)}</strong>`,
        `当日合计 <strong>${fmtTok(v.total)}</strong>`
      ];
      if (activeSrc === "all" || activeSrc === "cx") parts.push(`Codex <strong>${fmtTok(r.cx)}</strong>`);
      if (activeSrc === "all" || activeSrc === "ag") parts.push(`Antigravity <strong>${fmtTok(r.ag)}</strong>`);
      if (activeSrc === "all" || activeSrc === "dsh") parts.push(`DeepSeek <strong>${fmtTok(r.dsh)}</strong>`);
      if (includeHistory && (activeSrc === "all" || activeSrc === "cc")) parts.push(`Claude <strong>${fmtTok(r.cc)}</strong>`);
      document.getElementById("daily-readout").innerHTML =
        `<div style="display:flex;flex-wrap:wrap;gap:8px 16px;">${parts.join("")}</div>` +
        `<div>悬停或点击任意日期柱子查看详情</div>`;
    }

    function renderModels() {
      const list = DATA.models
        .filter(m => (includeHistory || m.src !== "cc") && (modelSrc === "all" || m.src === modelSrc))
        .slice(0, 10);
      const sum = list.reduce((a, b) => a + b.total, 0) || 1;
      const max = list[0]?.total || 1;
      document.getElementById("models-list").innerHTML = list.map(m => {
        const safeModel = escapeHtml(m.model);
        return `
        <div class="model-row">
          <div class="model-name" title="${safeModel}">
            <span class="dot" style="background:${colorOf(m.src)}"></span>
            <span style="overflow:hidden;text-overflow:ellipsis;">${safeModel}</span>
          </div>
          <div class="track"><div class="fill" style="width:${Math.max(2, (m.total / max) * 100).toFixed(1)}%;background:${colorOf(m.src)}"></div></div>
          <div class="model-num">${fmtTok(m.total)}<span>${pct(m.total, sum)}</span></div>
        </div>
      `;
      }).join("");
    }

    function renderCache() {
      const items = [
        { name: `Codex（有明细 ${fmtTok(DATA.totals.cx.detailed_total)} / 共 ${fmtTok(DATA.totals.cx.total)}）`, t: DATA.totals.cx },
        { name: "Antigravity（全量明细）", t: DATA.totals.ag },
        { name: "DeepSeek Harness（全量明细）", t: DATA.totals.dsh }
      ];
      if (includeHistory) {
        items.push({ name: "Claude Code（历史全量）", t: DATA.totals.cc });
      }
      document.getElementById("cache-box").innerHTML = items.map(({ name, t }) => {
        const base = t.detailed_total || 1;
        const pCR = (t.cache_read / base) * 100;
        const pCW = (t.cache_write / base) * 100;
        const pNI = (t.new_in / base) * 100;
        const pOU = (t.out / base) * 100;
        return `
          <div class="cache-card">
            <div style="display:flex;justify-content:space-between;gap:8px;font-size:13px;font-weight:600;">
              <span>${name}</span>
              <span style="font-variant-numeric:tabular-nums;">净消耗 ${fmtTok(t.net)}</span>
            </div>
            <div class="cache-bar">
              <div style="width:${pCR.toFixed(2)}%;background:var(--c-cache)" title="缓存命中 ${pCR.toFixed(1)}%"></div>
              ${t.cache_write > 0 ? `<div style="width:${Math.max(1, pCW).toFixed(2)}%;background:var(--c-write)" title="缓存写入 ${pCW.toFixed(1)}%"></div>` : ""}
              <div style="width:${Math.max(0.8, pNI).toFixed(2)}%;background:var(--c-newin)" title="普通新输入 ${pNI.toFixed(1)}%"></div>
              <div style="width:${Math.max(0.8, pOU).toFixed(2)}%;background:var(--c-out)" title="模型输出 ${pOU.toFixed(1)}%"></div>
            </div>
            <div class="cache-stats">
              <span>缓存命中 <strong>${fmtTok(t.cache_read)}</strong> (${pCR.toFixed(1)}%)</span>
              ${t.cache_write > 0 ? `<span>缓存写入 <strong>${fmtTok(t.cache_write)}</strong></span>` : ""}
              <span>新输入 <strong>${fmtTok(t.new_in)}</strong></span>
              <span>输出 <strong>${fmtTok(t.out)}</strong></span>
            </div>
          </div>
        `;
      }).join("");
    }

    function renderMonthly() {
      document.getElementById("monthly-head").innerHTML = `
        <tr>
          <th>月份</th>
          <th>Codex</th>
          <th>Antigravity</th>
          <th>DeepSeek</th>
          ${includeHistory ? "<th>Claude (历史)</th>" : ""}
          <th>月度合计</th>
        </tr>
      `;
      document.getElementById("monthly-body").innerHTML = DATA.monthly.map(m => `
        <tr>
          <td><strong>${escapeHtml(m.month)}</strong></td>
          <td>${fmtTok(m.cx)}</td>
          <td>${fmtTok(m.ag)}</td>
          <td>${fmtTok(m.dsh)}</td>
          ${includeHistory ? `<td>${fmtTok(m.cc)}</td>` : ""}
          <td><strong>${fmtTok(includeHistory ? m.total : m.active_total)}</strong></td>
        </tr>
      `).join("");
    }

    document.getElementById("hist-toggle").addEventListener("click", () => {
      includeHistory = !includeHistory;
      selDayKey = null;
      renderAll();
    });
    document.querySelectorAll("#range-btns .btn").forEach(btn => {
      btn.addEventListener("click", () => {
        activeRange = btn.dataset.range;
        document.querySelectorAll("#range-btns .btn").forEach(b => b.classList.toggle("active", b === btn));
        selDayKey = null;
        renderDaily();
      });
    });

    renderAll();
  </script>
</body>
</html>
"""


def _json_for_script_tag(data):
    return (
        json.dumps(data, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def write_dashboard_html(data):
    html = DASHBOARD_TEMPLATE.replace("__DATA_JSON__", _json_for_script_tag(data))
    with _cross_process_lock():
        _atomic_write_text(DESKTOP_HTML_PATH, html)


class IncrementalTokenCollector:
    """Thread-safe incremental token collector reusing file mtime+size cache."""

    def __init__(self):
        self._cache = {}
        self._lock = threading.Lock()

    def collect(self, write_html=True):
        with self._lock:
            home = os.path.expanduser("~")
            cc_days, cc_models, cc_meta = collect_claude(os.path.join(home, ".claude"), self._cache)
            cx_days, cx_models, cx_meta = collect_codex(os.path.join(home, ".codex"), self._cache)
            ag_days, ag_models, ag_meta = collect_antigravity(
                os.path.join(home, ".gemini", "antigravity", "brain"), self._cache
            )
            dsh_days, dsh_models, dsh_meta = collect_deepseek(os.path.join(home, ".dsh"), self._cache)

            archive = merge_archive(
                {"cc": cc_days, "cx": cx_days, "ag": ag_days, "dsh": dsh_days},
                {"cc": cc_models, "cx": cx_models, "ag": ag_models, "dsh": dsh_models},
                {"cc": cc_meta, "cx": cx_meta, "ag": ag_meta, "dsh": dsh_meta},
            )
            data = build_dashboard_data(archive)
            if write_html:
                try:
                    write_dashboard_html(data)
                except Exception:
                    pass
            return data


def main():
    collector = IncrementalTokenCollector()
    data = collector.collect(write_html=True)

    summary = {
        "dashboard_html": DESKTOP_HTML_PATH,
        "archive_json": ARCHIVE_PATH,
        "generated_at": data["generated_at"],
        "date_range": data["date_range"],
        "active_grand_total": data["active_grand_total"],
        "active_net_total": data["active_net_total"],
        "grand_total": data["grand_total"],
        "yesterday": data["yesterday"],
        "today": data["today"],
        "totals": data["totals"],
        "recent_14_days": data["days"][-14:],
        "monthly": data["monthly"],
        "top_models": data["models"][:12],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
