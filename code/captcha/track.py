
from __future__ import annotations

import hashlib
import json
import random
import time
from typing import Any

from .constants import CAPTCHA_SDK_VERSION, DEVICE_PLACEHOLDER

_APP_VERIFY_DEVICE_KEYS = frozenset(DEVICE_PLACEHOLDER) - {"dbs_prefix"}




DEFAULT_DBS_AGE_MS = 1_473_965
DEFAULT_C_OPT_OFFSET_MS = 2_760
DEFAULT_REQT_MS = 1_477
DEFAULT_REST_MS = 115
DEFAULT_VREQT_MS = 6
DEFAULT_VREST_MS = 236
DEFAULT_SQT_MS = 1_723
DEFAULT_DGYRO_OFFSET_MS = 90


# 设备身份字段必须由当前画像提供；缺失即报错，
# 严禁静默回退 KB2000（与 app_call/业务请求的设备自相矛盾必被判失败）。
_REQUIRED_DEVICE_KEYS = ("dss", "bav", "dme", "dbra", "dhw", "iaid")


def _app_verify_device(device: dict | None) -> dict:
    dev = {k: v for k, v in DEVICE_PLACEHOLDER.items() if k != "dbs_prefix"}
    for key, value in (device or {}).items():
        if key in _APP_VERIFY_DEVICE_KEYS and value is not None:
            dev[key] = value
    missing = [k for k in _REQUIRED_DEVICE_KEYS
               if not str(dev.get(k) or "").strip()]
    if missing:
        raise ValueError(
            "app_verify 设备信息缺少 %s：请传入完整设备画像，"
            "不允许回退写死的 KB2000" % ", ".join(missing))
    return dev


def compute_ck(sld: str, dgyro: str) -> str:
    n = len(sld.split("|")) % 32
    h1 = hashlib.md5(sld.encode()).hexdigest()
    return h1[n:] + hashlib.md5((h1[:n] + dgyro).encode()).hexdigest()[:n]


def build_c(sld: str, dgyro: str, ver: str = CAPTCHA_SDK_VERSION, opt: int = 0,
            reqt: int = DEFAULT_REQT_MS, rest: int = DEFAULT_REST_MS,
            vreqt: int = DEFAULT_VREQT_MS, vrest: int = DEFAULT_VREST_MS,
            sqt: int = DEFAULT_SQT_MS) -> str:
    return (f"ver={ver}|opt={opt}|reqt={reqt}|rest={rest}|vreqt={vreqt}|"
            f"vrest={vrest}|sqt={sqt}|ck={compute_ck(sld, dgyro)}")


def gen_dgyro(rng=None, t0: int | None = None, n: int = 30) -> str:
    rng = rng or random
    t0 = t0 or int(time.time() * 1000)
    step = 0.0011
    g = [round(rng.randint(-2, 2) * step, 4) for _ in range(3)]
    out = ["%d,%s,%s,%s" % (t0, g[0], g[1], g[2])]
    for _ in range(n):


        dt = rng.randint(1, 10)
        g = [round(max(-0.0077, min(0.0077, v + rng.randint(-2, 2) * step)), 4)
             for v in g]
        out.append("%d,%s,%s,%s" % (dt, g[0], g[1], g[2]))
    return "|".join(out)


def track_duration_ms(sld: str) -> int:
    return sum(int(p.split(",", 1)[0].split("=")[1]) for p in sld.split("|")[1:])


def _insert_k(parts: list[str], moves: list[tuple[int, float, float]],
              k_after: int = 2, k_dt_ms: int = 3,
              move_s: float = 0.019607844) -> list[str]:
    if not moves:
        return parts
    idx = min(max(int(k_after), 0), len(moves) - 1)
    target = max(1, int(k_dt_ms))
    donors: list[int] = []
    available = 0
    for i in range(idx, len(moves)):
        if moves[i][0] > 0:
            donors.append(i)
            available += moves[i][0]
            if available >= target:
                break
    if available <= 0:
        return parts
    k_dt = min(target, available)


    remaining = k_dt
    for pos, i in enumerate(donors):
        dt, x, y = moves[i]
        if pos == len(donors) - 1:
            take = min(dt, remaining)
        else:
            take = min(dt, int(round(dt * k_dt / available)))
            take = min(take, remaining)
        moves[i] = (dt - take, x, y)
        remaining -= take
    out = list(parts)
    for i, (m_dt, m_x, m_y) in enumerate(moves):
        if i == idx:
            out.append("t=%d,e=k,x=0.0,y=0.0,s=0.0,p=0.0" % k_dt)
        out.append("t=%d,e=s,x=%.5f,y=%.5f,s=%.9f,p=1.0"
                   % (m_dt, m_x, m_y, move_s))
    return out


def sld_from_track(track: list[dict], start_x: float, start_y: float,
                   dsf: float = 3.0, n: int = 44, t0: int | None = None) -> tuple[str, int]:
    if not track:
        raise ValueError("empty track")
    n = max(3, int(n))
    t_end = max(float(track[-1].get("t", 0)), n)
    times = [t_end * i / (n - 1) for i in range(n)]
    xs: list[float] = []
    ys: list[float] = []
    j = 0
    for t in times:
        while j + 1 < len(track) and track[j + 1].get("t", 0) < t:
            j += 1
        if j + 1 >= len(track):
            xs.append(float(track[-1].get("x", 0.0)))
            ys.append(float(track[-1].get("y", 0.0)))
            continue
        a, b = track[j], track[j + 1]
        span = max(float(b.get("t", 0)) - float(a.get("t", 0)), 1e-6)
        f = (t - float(a.get("t", 0))) / span
        xs.append(float(a.get("x", 0.0)) + (float(b.get("x", 0.0)) - float(a.get("x", 0.0))) * f)
        ys.append(float(a.get("y", 0.0)) + (float(b.get("y", 0.0)) - float(a.get("y", 0.0))) * f)
    xs[-1] = float(track[-1].get("x", 0.0))
    ys[-1] = float(track[-1].get("y", 0.0))
    t0 = t0 or int(time.time() * 1000)
    parts = ["t=%d,e=d,x=%.4f,y=%.4f,s=0.019607844,p=1.0"
             % (t0, start_x * dsf, start_y * dsf)]
    moves: list[tuple[int, float, float]] = []
    for i in range(1, n):
        dt = max(1, int(round(times[i] - times[i - 1])))
        moves.append((dt, (start_x + xs[i]) * dsf, (start_y + ys[i]) * dsf))
    return "|".join(_insert_k(parts, moves)), t0


def _resample_moves(track: list[dict], n: int) -> list[tuple[int, float, float]]:
    if not track or n <= 0:
        return []
    t_end = max(float(track[-1].get("t", 0)), float(n))
    times = [t_end * i / n for i in range(1, n + 1)]
    out: list[tuple[int, float, float]] = []
    j = 0
    prev_tick = 0
    for index, t in enumerate(times):
        while j + 1 < len(track) and float(track[j + 1].get("t", 0)) < t:
            j += 1
        if j + 1 >= len(track):
            x = float(track[-1].get("x", 0.0))
            y = float(track[-1].get("y", 0.0))
        else:
            a, b = track[j], track[j + 1]
            span = max(float(b.get("t", 0)) - float(a.get("t", 0)), 1e-6)
            f = (t - float(a.get("t", 0))) / span
            x = float(a.get("x", 0.0)) + (float(b.get("x", 0.0)) - float(a.get("x", 0.0))) * f
            y = float(a.get("y", 0.0)) + (float(b.get("y", 0.0)) - float(a.get("y", 0.0))) * f

        tick = int(round(t_end * (index + 1) / n))
        dt = max(1, tick - prev_tick)
        prev_tick += dt
        out.append((dt, x, y))
    if out:
        dt, _x, _y = out[-1]
        out[-1] = (dt, float(track[-1].get("x", 0.0)),
                   float(track[-1].get("y", 0.0)))
    return out


def sld_from_segments(segments: list[list[dict]], start_x: float, start_y: float,
                      dsf: float = 3.0, counts: list[int] | None = None,
                      pause_ms: int = 236, t0: int | None = None,
                      starts: list[tuple[float, float]] | None = None,
                      first_s: float = 0.019607844,
                      second_s: float = 0.043137256,
                      move_s: float = 0.019607844,
                      k_after: int = 0, k_dt_ms: int = 28) -> tuple[str, int]:
    if not segments:
        raise ValueError("empty segments")
    if counts is None:
        counts = [33, 81] if len(segments) == 2 else [max(8, 114 // len(segments))] * len(segments)
    if len(counts) != len(segments):
        raise ValueError("counts 与 segments 数量不一致")
    if starts is not None and len(starts) != len(segments):
        raise ValueError("starts 与 segments 数量不一致")
    t0 = t0 or int(time.time() * 1000)
    seg_x = float(start_x)
    seg_y = float(start_y)
    parts = ["t=%d,e=d,x=%.5f,y=%.5f,s=%.9f,p=1.0"
             % (t0, seg_x * dsf, seg_y * dsf, first_s)]
    for index, track in enumerate(segments):
        moves = _resample_moves(track, int(counts[index]))
        if not moves:
            continue
        if starts is not None:
            seg_x, seg_y = float(starts[index][0]), float(starts[index][1])
        if index > 0:
            parts.append("t=%d,e=d,x=%.5f,y=%.5f,s=%.9f,p=1.0"
                         % (max(1, int(pause_ms)), seg_x * dsf, seg_y * dsf,
                            second_s))
        k_idx = int(k_after) if index > 0 else -1
        if 0 <= k_idx < len(moves):
            k_dt = max(1, min(int(k_dt_ms), max(1, moves[k_idx][0] - 1)))
            dt, mx, my = moves[k_idx]
            moves[k_idx] = (dt - k_dt, mx, my)
        for pos, (dt, mx, my) in enumerate(moves):
            if index > 0 and pos == k_idx:
                parts.append("t=%d,e=k,x=0.0,y=0.0,s=0.0,p=0.0" % k_dt)
            parts.append("t=%d,e=s,x=%.5f,y=%.5f,s=%.9f,p=1.0"
                         % (dt, (seg_x + mx) * dsf, (seg_y + my) * dsf, move_s))
        dt, mx, my = moves[-1]
        seg_x += mx
        seg_y += my
    return "|".join(parts), t0


def sld_from_xys(xys: str, start_x_css: float, y_css: float,
                 dsf: float = 3.0, t0: int | None = None,
                 const_y: bool = False, first_s: float = 0.019607844,
                 move_s: float = 0.019607844, k_after: int = 2,
                 k_dt_ms: int = 3, n: int | None = None,
                 end_event_dt: int | None = None) -> tuple[str, int]:
    pts = [p for p in str(xys).split("|") if p]
    if len(pts) < 2:
        raise ValueError("xys 至少需要 2 个点")
    first = pts[0].split(",")
    f_y = float(first[0]) if first[0] else float(y_css)
    f_x = float(first[1]) if first[1] else float(start_x_css)
    cum = [float(p.split(",")[2]) for p in pts]
    t0 = int(cum[0]) if cum[0] > 1e6 else int(t0 or time.time() * 1000)
    rel_cum = [0.0] + cum[1:]

    raw: list[tuple[float, float, float]] = []
    for i in range(1, len(pts)):
        fields = pts[i].split(",")
        y = f_y if const_y else (float(fields[0]) if fields[0] else f_y)
        disp = float(fields[1]) if len(fields) > 1 and fields[1] else 0.0
        raw.append((rel_cum[i], (f_x + disp) * dsf, y * dsf))

    points = raw
    if n is not None and int(n) > len(raw):


        count = int(n)
        t_first = raw[0][0]
        t_end = raw[-1][0]
        times = [t_first]
        if count > 1:


            span = max(t_end - t_first, 0.0)
            times += [t_first + span * j / (count - 1) for j in range(1, count)]
        points = []
        j = 0
        for t in times:
            while j + 1 < len(raw) and raw[j + 1][0] < t:
                j += 1
            if j + 1 >= len(raw):
                _, x, y = raw[-1]
            else:
                t_a, x_a, y_a = raw[j]
                t_b, x_b, y_b = raw[j + 1]
                f = (t - t_a) / max(t_b - t_a, 1e-6)
                x = x_a + (x_b - x_a) * f
                y = y_a + (y_b - y_a) * f
            points.append((t, x, y))
        points[-1] = raw[-1]

    parts = ["t=%d,e=d,x=%.5f,y=%.5f,s=%.9f,p=1.0"
             % (t0, f_x * dsf, f_y * dsf, first_s)]
    moves: list[tuple[int, float, float]] = []
    prev_tick = 0
    for idx, (t, x, y) in enumerate(points):
        tick = int(round(t))


        tick = max(prev_tick, tick)
        dt = tick - prev_tick
        prev_tick = tick
        moves.append((dt, x, y))
    out = _insert_k(parts, moves, k_after=k_after,
                    k_dt_ms=k_dt_ms, move_s=move_s)
    if end_event_dt is not None and moves:
        _dt, x, y = moves[-1]
        out.append("t=%d,e=u,x=%.5f,y=%.5f,s=0.0,p=0.0"
                   % (max(1, int(end_event_dt)), x, y))
    return "|".join(out), t0


def xys_from_track(track: list[dict], start_x_css: float, start_y_css: float,
                   t0: int, *, y_text: str | None = None) -> str:
    if not track:
        raise ValueError("empty track")
    y = y_text if y_text is not None else f"{float(start_y_css):.2f}"
    parts = [f"{y},{float(start_x_css):g},{int(t0)}"]
    for point in track:
        parts.append(
            f"{y},{float(point.get('x', 0.0)):.2f},"
            f"{int(t0 + float(point.get('t', 0.0)))}"
        )
    return "|".join(parts)


def xys_from_sld_segment(sld: str, segment_index: int = 1,
                         dsf: float = 3.0) -> tuple[str, float]:
    parts = [p for p in str(sld).split("|") if p]
    starts = [i for i, p in enumerate(parts) if "e=d" in p]
    if not starts:
        raise ValueError("sld 没有 e=d")
    seg = int(segment_index)
    if seg < 0 or seg >= len(starts):
        raise ValueError(f"sld 段序号越界: {seg}/{len(starts)}")
    begin = starts[seg]

    def value(point: str, key: str) -> float:
        return float(point.split(key + "=")[1].split(",")[0])

    t_abs = int(value(parts[0], "t"))
    epochs = [t_abs]
    for point in parts[1:]:
        t_abs += int(value(point, "t"))
        epochs.append(t_abs)

    start = parts[begin]
    sx, sy = value(start, "x"), value(start, "y")
    out = [f"{sy / dsf:.2f},{sx / dsf:g},{epochs[begin]}"]
    end_x = sx
    for i in range(begin + 1, len(parts)):
        point = parts[i]
        if "e=d" in point:
            break
        if "e=s" not in point:
            continue
        x, y = value(point, "x"), value(point, "y")
        out.append(f"{y / dsf:.2f},{(x - sx) / dsf:.2f},{epochs[i]}")
        end_x = x
    return "|".join(out), (end_x - sx) / dsf


def compact_xys(xys: str, max_points: int = 17) -> str:
    points = [p for p in str(xys or "").split("|") if p]
    limit = int(max_points)
    if limit <= 0 or len(points) <= limit:
        return "|".join(points)
    if limit == 1:
        return points[-1]
    indices = sorted({round(i * (len(points) - 1) / (limit - 1))
                      for i in range(limit)})
    return "|".join(points[i] for i in indices)


def build_verify_plaintext(session_id: str, sk: str, sld: str, dgyro: str,
                           d: str, user_id: str = "", device: dict | None = None,
                           t0: int | None = None, bcv: str = CAPTCHA_SDK_VERSION,
                           dist_px: float | None = None,
                           payload: dict | None = None) -> dict:
    t0 = t0 or int(time.time() * 1000)
    dev = _app_verify_device(device)
    raw_dev = device or {}

    def meta(key: str, default: int | str) -> int | str:
        value = raw_dev.get(key)
        return default if value is None or value == "" else value



    dbs_prefix = str(meta("dbs_prefix", DEVICE_PLACEHOLDER["dbs_prefix"]))
    dbs_age = int(meta("dbs_age_ms", DEFAULT_DBS_AGE_MS))
    opt_offset = int(meta("opt_offset_ms", DEFAULT_C_OPT_OFFSET_MS))
    pt = dict(dev)
    pt.update({
        "sessionID": session_id,
        "sk": sk,
        "userid": user_id,
        "sld": sld,
        "dgyro": dgyro,
        "d": d,
        "dbs": "%s,%d" % (dbs_prefix, t0 - dbs_age),


        "c": build_c(sld, dgyro, ver=bcv, opt=t0 - opt_offset,
                     reqt=int(meta("reqt", DEFAULT_REQT_MS)),
                     rest=int(meta("rest", DEFAULT_REST_MS)),
                     vreqt=int(meta("vreqt", DEFAULT_VREQT_MS)),
                     vrest=int(meta("vrest", DEFAULT_VREST_MS)),
                     sqt=int(meta("sqt", DEFAULT_SQT_MS))),
    })


    for key in ("pc", "pn"):
        value = (payload or {}).get(key)
        if value:
            pt[key] = value
    return pt


def build_click_verify_plaintext(session_id: str, sk: str, d: str,
                                 payload: dict, user_id: str = "",
                                 device: dict | None = None,
                                 bcv: str = CAPTCHA_SDK_VERSION) -> dict:
    dev = _app_verify_device(device)
    pt = dict(dev)
    pt.update({"sessionID": session_id, "sk": sk, "userid": user_id,
               "bcv": bcv, "d": d})
    for key in ("token", "pts", "xys", "x", "width", "data", "trace", "pc", "pn"):
        value = (payload or {}).get(key)
        if value is not None:
            pt[key] = value
    if "type" in (payload or {}):
        pt["type"] = str(payload["type"])
    return pt


def serialize_plaintext(pt: dict) -> bytes:
    return json.dumps(pt, separators=(",", ":"), ensure_ascii=False).encode()

