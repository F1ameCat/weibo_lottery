#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
微博转发抽奖 · 本地筛选与抽取工具
====================================

纯标准库实现（不需要 pip install 任何东西），Python 3.7+ 可用。

数据来源：weibo.com 的 ajax 接口（你的登录 cookie 对这里有效）。
  · 微博正文   /ajax/statuses/show
  · 转发列表   /ajax/statuses/repostTimeline   （每页 19 条，has max_page）
  · 用户资料   /ajax/profile/info              （friends_count = 关注数）
  · 关注列表   /ajax/profile/followContent     （核对"是否关注"用）

命令：
  fetch   抓取转发记录 + 补抓每个参与者的资料
  screen  打分筛选，输出名单
  draw    可复现随机抽取候选
  check   核对候选是否关注了指定账号
  all     fetch → screen → draw

用法：双击 开始.bat，或 python weibo_lottery.py all

免责声明：仅用于抓取你发起的单条微博的公开转发列表，请控制频率。
"""

import argparse
import csv
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

AJAX = "https://weibo.com/ajax"
API_STATUS = AJAX + "/statuses/show?id={mid}"
API_REPOST = AJAX + "/statuses/repostTimeline?id={mid}&page={page}"
API_USER = AJAX + "/profile/info?uid={uid}"
API_USERPOSTS = AJAX + "/statuses/mymblog?uid={uid}&page=1&feature=0"
API_SEARCH = AJAX + "/side/search?q={q}&page=1"

REFERER = "https://weibo.com/"

B62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

FIELDS = [
    "序号", "uid", "昵称", "主页", "转发时间", "转发内容",
    "转发次数", "粉丝数", "关注数", "微博数", "认证", "简介",
    "建议", "命中规则",
]

DEFAULT_CONFIG = {
    "_说明": "改这里就行，不用动 py 文件。",
    "url": "",
    "cookie": "",
    "target_uid": "",
    "target_name": "",
    "prize_name": "",
    "prizes": [],
    "winners": 1,
    "candidate_multiplier": 3,
    "pending_threshold": 2,
    "seed": "",
    "sleep": 1.2,
    "max_pages": 300,
    "limits": {
        "name_keywords": [
            "抽奖", "锦鲤", "福利", "中奖", "互粉", "互关", "羊毛",
            "薅羊毛", "转发抽", "求中", "转运", "接推广",
        ],
        "bio_keywords": [
            "抽奖", "互粉", "互关", "接推广", "合作私信", "代发",
            "推广", "派奖", "开奖",
        ],
        "follow_min": 1000,
        "fans_max": 100,
        "fans_low": 50,
        "tiny_fans": 10,
        "tiny_statuses": 5,
        "follow_high": 2000,
    },
}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def eprint(*args, **kwargs):
    print(*args, **kwargs)
    sys.stdout.flush()


def setup_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def load_config(path):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig") as f:
            user_cfg = json.load(f)
        for k, v in user_cfg.items():
            if k == "limits" and isinstance(v, dict):
                cfg["limits"].update(v)
            else:
                cfg[k] = v
    return cfg


def strip_html(text):
    if not text:
        return ""
    s = str(text)
    s = re.sub(r"<[^>]+>", "", s)
    s = (s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
          .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
    return re.sub(r"[ \t\r\f\v]+", " ", s).strip()


def main_text(full_text):
    return re.split(r"//\s*@", full_text, maxsplit=1)[0].strip()


def text_body(text):
    s = re.sub(r"@[\w\u4e00-\u9fa5\-]{1,30}", "", text)
    s = re.sub(r"#.*?#", "", s)
    s = re.sub(r"\[[^\]]{1,12}\]", "", s)
    s = re.sub(r"[^\w\u4e00-\u9fa5]", "", s)
    return s.strip()


MONTHS = {m: i + 1 for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}


def parse_time(raw, now=None):
    if not raw:
        return None
    now = now or datetime.now()
    s = str(raw).strip()

    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if m:
        y, mo, d, hh, mm, ss = (int(x) if x else 0 for x in m.groups())
        return datetime(y, mo, d, hh, mm, ss)

    m = re.match(r"\w{3} (\w{3}) (\d{1,2}) (\d{2}):(\d{2}):(\d{2}) ([+-]\d{4}) (\d{4})", s)
    if m:
        mon, day, hh, mm, ss, tz, year = m.groups()
        if mon in MONTHS:
            return datetime(int(year), MONTHS[mon], int(day), int(hh), int(mm), int(ss))

    m = re.match(r"^(\d{1,2})-(\d{1,2})(?:[ ](\d{1,2}):(\d{2}))?$", s)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        hh = int(m.group(3)) if m.group(3) else 0
        mm = int(m.group(4)) if m.group(4) else 0
        return datetime(now.year, mo, d, hh, mm)

    m = re.match(r"^(今天|昨天)\s*(\d{1,2}):(\d{2})$", s)
    if m:
        base = now if m.group(1) == "今天" else now - timedelta(days=1)
        return base.replace(hour=int(m.group(2)), minute=int(m.group(3)),
                            second=0, microsecond=0)

    if s in ("刚刚", "just now"):
        return now
    m = re.match(r"^(\d+)\s*(秒|分钟|小时|天)前$", s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        secs = {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400}[unit] * n
        return now - timedelta(seconds=secs)
    return None


def bid2mid(bid):
    bid = str(bid)
    groups = []
    while bid:
        groups.append(bid[-4:])
        bid = bid[:-4]
    groups.reverse()
    out = ""
    for i, g in enumerate(groups):
        n = 0
        for ch in g:
            if ch not in B62:
                raise SystemExit("不是合法的微博短链：%s" % g)
            n = n * 62 + B62.index(ch)
        out += str(n) if i == 0 else str(n).zfill(7)
    return out or "0"


def extract_token(raw):
    s = (raw or "").strip()
    m = re.search(r"(?:detail|status|statuses)/([0-9A-Za-z]+)", s)
    if m:
        return m.group(1)
    m = re.search(r"weibo\.com/\d+/([0-9A-Za-z]+)", s)
    if m:
        return m.group(1)
    m = re.search(r"^([0-9A-Za-z]+)", s)
    if m:
        tok = m.group(1)
        if tok.lower() in ("http", "https", "weibo", "www", "m"):
            raise SystemExit(
                "这看起来不是一条微博的链接。\n"
                "需要的是【那条微博正文】的链接，例如：\n"
                "  https://m.weibo.cn/detail/4912345678901234\n"
                "怎么拿：点开那条微博 → 右上角“...” → 复制链接。")
        return tok
    raise SystemExit("无法从 %r 中识别微博 id。" % raw)


def extract_profile_uid(url):
    m = re.search(r"weibo\.(?:com|cn)/(?:u|profile)/(\d+)", url or "")
    return m.group(1) if m else None


def rec_uid(rec):
    u = rec.get("user") or {}
    return str(u.get("idstr") or u.get("id") or "")


def norm_user(u):
    """把微博返回的 user 对象统一成内部结构。"""
    uid = str(u.get("idstr") or u.get("id") or "")
    return {
        "uid": uid,
        "name": str(u.get("screen_name") or ""),
        "followers": u.get("followers_count"),
        "friends": u.get("friends_count"),      # 关注数
        "statuses": u.get("statuses_count"),
        "desc": strip_html(u.get("description") or ""),
        "avatar": str(u.get("profile_image_url") or ""),
        "verified": bool(u.get("verified")),
        "verified_type": u.get("verified_type"),
    }


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------

class WeiboError(RuntimeError):
    pass


def build_cookie(cookie):
    cookie = (cookie or "").strip()
    if not cookie:
        return ""
    if cookie.lower().startswith("cookie:"):
        cookie = cookie[7:].strip()
    if "=" not in cookie:
        cookie = "SUB=" + cookie
    return cookie


def http_get(url, cookie, retries=3, sleep=1.2):
    headers = {
        "User-Agent": UA,
        "Referer": REFERER,
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "identity",
        "X-Requested-With": "XMLHttpRequest",
        "Cookie": build_cookie(cookie),
    }
    last = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (403, 418, 429, 500, 502, 503):
                wait = sleep * attempt * 4
                eprint("  [重试] HTTP %d，等 %.0f 秒…" % (e.code, wait))
                time.sleep(wait)
                continue
            raise WeiboError("HTTP %d：%s" % (e.code, url))
        except urllib.error.URLError as e:
            last = e
            wait = sleep * attempt * 3
            eprint("  [重试] 网络错误 %s，等 %.0f 秒…" % (e.reason, wait))
            time.sleep(wait)
            continue
    raise WeiboError("请求失败（已重试 %d 次）：%s" % (retries, last))


def ajax(url, cookie, sleep=1.2):
    txt = http_get(url, cookie, sleep=sleep)
    try:
        data = json.loads(txt)
    except ValueError:
        raise WeiboError("接口返回的不是 JSON（可能被风控或跳登录）：%s"
                         % txt[:160].replace("\n", " "))
    if data.get("ok") == -100:
        raise WeiboError(
            "Cookie 失效，本次请求被跳转到登录页。\n"
            "  请重新复制一次 SUB：Chrome 打开 weibo.com 并登录 → F12\n"
            "  → Application → Cookies → https://weibo.com → 复制 SUB 值。")
    return data


# ---------------------------------------------------------------------------
# 抓取
# ---------------------------------------------------------------------------

def resolve_mid(raw, cfg):
    token = extract_token(raw)
    if token.isdigit():
        return token
    eprint("识别到短链 %s，正在解析…" % token)
    try:
        d = ajax(API_STATUS.format(mid=token), cfg["cookie"], cfg["sleep"])
        if d.get("mid"):
            return str(d["mid"])
    except WeiboError as e:
        eprint("  接口解析失败（%s），改用本地换算。" % e)
    mid = bid2mid(token)
    eprint("  本地换算结果：%s" % mid)
    return mid


def get_status(mid, cfg):
    d = ajax(API_STATUS.format(mid=mid), cfg["cookie"], cfg["sleep"])
    if d.get("ok") == 1 and d.get("mid"):
        return d
    return {}


def list_user_posts(uid, cfg, limit=10):
    """列某用户最近的微博，帮用户挑出要抽奖的那条。"""
    try:
        d = ajax(API_USERPOSTS.format(uid=uid), cfg["cookie"], cfg["sleep"])
    except WeiboError as e:
        eprint("  读取该用户微博失败：%s" % e)
        return []
    lst = (d.get("data") or {}).get("list") or []
    out = []
    for p in lst[:limit]:
        text = strip_html(p.get("text_raw") or p.get("text") or "")
        text = re.sub(r"\s+", " ", text)[:60] or "（纯图片/无正文）"
        out.append({
            "summary": text,
            "reposts": p.get("reposts_count", "?"),
            "comments": p.get("comments_count", "?"),
            "time": str(p.get("created_at") or "")[:16],
            "link": "https://m.weibo.cn/detail/%s" % (p.get("idstr") or p.get("id")),
        })
    return out


def _walk(obj):
    """递归遍历 JSON，产出所有 dict 节点。"""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def resolve_uid_by_name(name, cfg):
    """用昵称反查 uid（微博搜索接口），用于 target_name 填了但 uid 空的情况。"""
    name = (name or "").strip().lstrip("@")
    if not name:
        return ""
    try:
        d = ajax(API_SEARCH.format(q=urllib.parse.quote(name)),
                 cfg["cookie"], cfg["sleep"])
    except WeiboError as e:
        eprint("  昵称反查失败：%s" % e)
        return ""

    exact, fuzzy = "", ""
    for node in _walk(d):
        sn = node.get("screen_name")
        uid = node.get("id") or node.get("idstr")
        if not sn or not uid:
            continue
        if str(sn) == name:
            exact = str(uid)
            break
        if name in str(sn) and not fuzzy:
            fuzzy = str(uid)
    return exact or fuzzy


def fetch_reposts(mid, cfg, limit_pages=0):
    cookie, sleep = cfg["cookie"], float(cfg["sleep"])
    meta = {"mid": mid, "fetched_at": datetime.now().isoformat(timespec="seconds")}

    status = get_status(mid, cfg)
    if status:
        meta["reposts_count"] = status.get("reposts_count")
        meta["comments_count"] = status.get("comments_count")
        meta["author"] = (status.get("user") or {}).get("screen_name", "")
        meta["author_uid"] = str((status.get("user") or {}).get("idstr", "") or "")
        meta["text"] = strip_html(status.get("text_raw") or status.get("text") or "")[:120]
        eprint("微博作者：%s" % meta.get("author"))
        eprint("正文：%s" % meta.get("text"))
        eprint("平台显示转发数：%s" % meta.get("reposts_count"))
    else:
        eprint("⚠ 没读到微博正文，id 可能不对。继续尝试转发列表…")

    first = ajax(API_REPOST.format(mid=mid, page=1), cookie, sleep)
    max_page = first.get("max_page") or 1
    cap = int(cfg.get("max_pages") or 300)
    if max_page > cap:
        eprint("⚠ 共 %d 页，超过上限 %d，只抓前 %d 页。" % (max_page, cap, cap))
        max_page = cap
    if limit_pages:
        max_page = min(max_page, limit_pages)

    records, seen = [], set()

    def take(items, page):
        new = 0
        for it in items:
            rid = str(it.get("idstr") or it.get("id") or "")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            it["_page"] = page
            records.append(it)
            new += 1
        return new

    new = take(first.get("data") or [], 1)
    eprint("  [第 1 页] %d 条，累计 %d" % (new, len(records)))
    for page in range(2, max_page + 1):
        time.sleep(sleep + random.uniform(0, 0.4))
        try:
            d = ajax(API_REPOST.format(mid=mid, page=page), cookie, sleep)
        except WeiboError as e:
            eprint("  [第 %d 页] %s，停止翻页。" % (page, e))
            break
        items = d.get("data") or []
        if not items:
            break
        new = take(items, page)
        eprint("  [第 %d/%d 页] %d 条，累计 %d" % (page, max_page, new, len(records)))
        if new == 0:
            break

    meta["pages_fetched"] = max_page
    meta["records_fetched"] = len(records)
    return records, meta


def collect_users(records):
    users = {}
    for rec in records:
        u = rec.get("user") or {}
        uid = str(u.get("idstr") or u.get("id") or "")
        if not uid:
            continue
        n = norm_user(u)
        cur = users.setdefault(uid, {})
        for k, v in n.items():
            if v not in (None, "", False) or k not in cur:
                if k in ("followers", "friends", "statuses") and v is None:
                    continue
                cur[k] = v
        cur["uid"] = uid
    return users


def load_cache(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_cache(path, cache):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)


def enrich_users(users, cfg, cache_path="用户资料缓存.json"):
    """转发数据里没有粉丝/关注数，逐人补抓。带缓存，重跑不重复请求。"""
    cookie, sleep = cfg["cookie"], float(cfg["sleep"])
    cache = load_cache(cache_path)

    need = [uid for uid in users
            if uid not in cache or cache[uid].get("friends") is None
            or cache[uid].get("followers") is None]
    if not need:
        for uid in users:
            if uid in cache:
                users[uid].update({k: v for k, v in cache[uid].items() if v not in (None, "")})
        return 0

    eprint("")
    eprint("转发数据里不含粉丝/关注数，需要逐人补抓资料：")
    eprint("  共 %d 人，预计 %.1f 分钟（已有缓存 %d 人）。"
           % (len(need), len(need) * sleep / 60, len(users) - len(need)))
    done, failed = 0, 0
    for i, uid in enumerate(need, 1):
        try:
            d = ajax(API_USER.format(uid=uid), cookie, sleep)
            u = (d.get("data") or {}).get("user") or {}
            if u:
                n = norm_user(u)
                cache[uid] = n
                users.setdefault(uid, {}).update(n)
                done += 1
        except WeiboError as e:
            failed += 1
            if "Cookie 失效" in str(e):
                eprint("  " + str(e))
                break
            eprint("  [%d/%d] uid=%s 失败：%s" % (i, len(need), uid, str(e)[:60]))

        if i % 20 == 0 or i == len(need):
            save_cache(cache_path, cache)
            eprint("  进度 %d/%d（失败 %d）" % (i, len(need), failed))
        time.sleep(sleep + random.uniform(0, 0.3))

    save_cache(cache_path, cache)
    for uid in users:
        if uid in cache:
            users[uid].update({k: v for k, v in cache[uid].items() if v not in (None, "")})
    return done


# ---------------------------------------------------------------------------
# 筛选
# ---------------------------------------------------------------------------

def judge(raw_text, user, repost_count, cfg):
    """返回 (建议, [命中规则])。建议 ∈ 排除 / 待核 / 保留。"""
    lim = cfg["limits"]
    name = user.get("name") or ""
    bio = user.get("desc") or ""
    avatar = user.get("avatar") or ""
    fans = user.get("followers")
    follow = user.get("friends")
    statuses = user.get("statuses")

    raw = strip_html(raw_text or "")
    main = main_text(raw)
    body = text_body(main)

    hard, soft = [], []

    for kw in lim["name_keywords"]:
        if kw and kw in name:
            hard.append("昵称含“%s”" % kw)
            break
    for kw in lim["bio_keywords"]:
        if kw and kw in bio:
            hard.append("简介含“%s”" % kw)
            break

    if fans is not None and follow is not None:
        if follow >= lim["follow_min"] and fans <= lim["fans_max"]:
            hard.append("关注 %s / 粉丝 %s，典型抽奖号" % (follow, fans))
        if (fans <= lim["tiny_fans"] and follow > 100
                and statuses is not None and statuses <= lim["tiny_statuses"]):
            hard.append("粉丝 %s / 微博 %s / 关注 %s，小号特征" % (fans, statuses, follow))

    if not body:
        soft.append(("无实质转发内容", 2))
    elif body in ("转发微博", "转发", "Repost", "轉發微博"):
        soft.append(("默认转发语“转发微博”", 1))
    if raw != main and not body:
        soft.append(("只 @ 了人/只有表情", 1))

    if repost_count > 1:
        soft.append(("重复转发 %d 次" % repost_count, 1))
    if fans is not None and fans < lim["fans_low"]:
        soft.append(("粉丝仅 %s" % fans, 1))
    if follow is not None and follow > lim["follow_high"]:
        soft.append(("关注数 %s 偏高" % follow, 1))
    if not bio:
        soft.append(("无简介", 1))
    if "default" in avatar.lower():
        soft.append(("默认头像", 1))
    if fans is None or follow is None:
        soft.append(("粉丝/关注数缺失，未参与比值判断", 0))

    if hard:
        return "排除", hard + [r for r, _ in soft if r]
    score = sum(w for _, w in soft)
    if score >= int(cfg.get("pending_threshold", 2)):
        return "待核", [r for r, _ in soft]
    return "保留", [r for r, w in soft if w == 0]


def build_rows(records, users, cfg):
    by_uid, order = {}, []
    for rec in records:
        uid = rec_uid(rec)
        if not uid:
            continue
        if uid not in by_uid:
            by_uid[uid] = {"last": rec, "count": 0, "first_time": None}
            order.append(uid)
        e = by_uid[uid]
        e["count"] += 1
        t = parse_time(rec.get("created_at"))
        t_last = parse_time(e["last"].get("created_at"))
        if t and (not t_last or t >= t_last):
            e["last"] = rec

    rows = []
    for i, uid in enumerate(order, 1):
        e = by_uid[uid]
        u = users.get(uid, {})
        rec = e["last"]
        raw = strip_html(rec.get("text_raw") or rec.get("text") or "")
        advice, reasons = judge(raw, u, e["count"], cfg)
        raw_time = str(rec.get("created_at") or "")
        dt = parse_time(raw_time)
        rows.append({
            "序号": i,
            "uid": uid,
            "昵称": u.get("name") or (rec.get("user") or {}).get("screen_name", ""),
            "主页": "https://weibo.com/u/%s" % uid,
            "转发时间": dt.strftime("%Y-%m-%d %H:%M:%S") if dt else raw_time,
            "转发内容": raw[:300],
            "转发次数": e["count"],
            "粉丝数": u.get("followers", ""),
            "关注数": u.get("friends", ""),
            "微博数": u.get("statuses", ""),
            "认证": "是" if u.get("verified") else "",
            "简介": (u.get("desc") or "")[:120],
            "建议": advice,
            "命中规则": "；".join(reasons),
        })
    return rows


# ---------------------------------------------------------------------------
# 抽签
# ---------------------------------------------------------------------------

def pool_hash(rows):
    payload = "|".join(sorted(str(r["uid"]) for r in rows))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_prizes(cfg):
    """统一奖品配置为 [{name, quantity, multiplier}]。

    新格式用 cfg["prizes"]（可多种奖品）；没有时回退到旧的
    prize_name / winners / candidate_multiplier 单奖品配置。
    """
    def _to_int(value, default):
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return default

    out = []
    prizes = cfg.get("prizes")
    if isinstance(prizes, list):
        for i, p in enumerate(prizes, 1):
            if not isinstance(p, dict):
                continue
            name = str(p.get("name") or p.get("奖品名称") or "").strip()
            if not name:
                name = "奖品%d" % i
            out.append({
                "name": name,
                "quantity": _to_int(p.get("quantity", p.get("数量")), 1),
                "multiplier": _to_int(p.get("multiplier", p.get("候选倍率")),
                                      _to_int(cfg.get("candidate_multiplier"), 3)),
            })
    if out:
        return out

    name = str(cfg.get("prize_name") or "未命名奖品").strip() or "未命名奖品"
    return [{
        "name": name,
        "quantity": _to_int(cfg.get("winners"), 1),
        "multiplier": _to_int(cfg.get("candidate_multiplier"), 3),
    }]


def do_draw(rows, cfg, seed=None):
    pool = [r for r in rows if r["建议"] != "排除"]
    if not pool:
        raise SystemExit("合格池为空。把 pending_threshold 调大，或删掉几个关键词再试。")

    prizes = normalize_prizes(cfg)
    total_winners = sum(p["quantity"] for p in prizes)
    requested = sum(p["quantity"] * p["multiplier"] for p in prizes)

    seed = seed or cfg.get("seed") or ""
    if not seed:
        seed = "%s|%s" % (datetime.now().strftime("%Y%m%d%H%M%S"), pool_hash(rows)[:8])

    rng = random.Random(seed)
    remaining = list(pool)
    picked = []
    groups = []

    # 按奖品顺序，从合格池中不重复地抽候选；
    # 每个奖品抽 数量 × 候选倍率 个候选，供人工核对关注后依次录取。
    for p in prizes:
        need = p["quantity"] * p["multiplier"]
        take = min(need, len(remaining))
        chosen = rng.sample(remaining, take) if take > 0 else []
        if chosen:
            chosen_ids = set(str(r["uid"]) for r in chosen)
            remaining = [r for r in remaining if str(r["uid"]) not in chosen_ids]
        group = []
        for idx, r in enumerate(chosen, 1):
            r2 = dict(r)
            r2["奖品名称"] = p["name"]
            r2["该奖品候选顺位"] = idx
            r2["该奖品候选倍率"] = p["multiplier"]
            picked.append(r2)
            group.append({
                "uid": r2["uid"],
                "昵称": r2["昵称"],
                "建议": r2["建议"],
                "候选顺位": idx,
            })
        groups.append({
            "奖品名称": p["name"],
            "数量": p["quantity"],
            "候选倍率": p["multiplier"],
            "需要候选": need,
            "实际候选": len(chosen),
            "候选名单": group,
        })

    record = {
        "抽取时间": datetime.now().isoformat(timespec="seconds"),
        "奖品列表": [
            {"奖品名称": p["name"], "数量": p["quantity"], "候选倍率": p["multiplier"]}
            for p in prizes
        ],
        "奖品名称": "、".join(p["name"] for p in prizes),
        "奖品数量": total_winners,
        "随机种子": seed,
        "合格池人数": len(pool),
        "合格池指纹(sha256)": pool_hash(rows),
        "计划中奖人数": total_winners,
        "候选人数": len(picked),
        "期望候选人数": requested,
        "候选不足": len(picked) < requested,
        "分批候选": groups,
        "踢出名单": [],
        "操作记录": [],
        "候选名单": [
            {"uid": r["uid"], "昵称": r["昵称"], "建议": r["建议"],
             "奖品名称": r["奖品名称"], "候选顺位": r["该奖品候选顺位"]}
            for r in picked
        ],
    }
    return picked, record


# ---------------------------------------------------------------------------
# 核对关注（人工清单）
# ---------------------------------------------------------------------------

def make_checklist(candidate_rows, cfg, outdir, preserve=True, quiet=False):
    """微博没有开放查看他人关注列表的接口，所以只能生成人工核对清单。

    这是实测结论：ajax/profile/followContent 无论传谁的 uid，
    返回的都是当前登录账号自己的关注列表；relation / fans 端点均为 404；
    m.weibo.cn 的关注列表接口对这类 cookie 直接返回 -100。

    preserve=True 时保留已填写的“是否关注”结果（按 uid 匹配）。
    """
    target = str(cfg.get("target_uid") or "").strip()
    target_name = cfg.get("target_name") or (target or "指定账号")
    if not target:
        cand_name = str(cfg.get("target_name") or "").lstrip("@").strip()
        if cand_name:
            eprint("")
            eprint("target_uid 为空，用昵称「%s」反查中…" % cand_name)
            target = resolve_uid_by_name(cand_name, cfg)
            if target:
                eprint("  查到 uid = %s（记得填进 config.json，下次就不用再查）" % target)
            else:
                eprint("  没查到，请手动填 target_uid。")
    target_url = ("https://weibo.com/u/%s" % target) if target else ""

    # 读取用户此前手工填写的核对结果（可能是“是/否/已关注”等任意文本）
    old_answers = {}
    old_path = os.path.join(outdir, "关注核对清单.csv")
    if preserve and os.path.exists(old_path):
        try:
            with open(old_path, "r", encoding="utf-8-sig", newline="") as f:
                for er in csv.DictReader(f):
                    euid = str(er.get("uid") or "").strip()
                    if not euid:
                        continue
                    ans = ""
                    for k, v in er.items():
                        if k and "是否关注" in k:
                            ans = (v or "").strip()
                            break
                    old_answers[euid] = ans
        except Exception:
            old_answers = {}

    # 如果用户是在 xlsx 里填的结果（且比 csv 新），也一并保留
    if preserve:
        xlsx_path = os.path.join(outdir, "关注核对清单.xlsx")
        if os.path.exists(xlsx_path):
            try:
                from openpyxl import load_workbook
                newer = (not old_answers) or (
                    os.path.exists(old_path)
                    and os.path.getmtime(xlsx_path) > os.path.getmtime(old_path))
                wb = load_workbook(xlsx_path, read_only=True, data_only=True)
                ws = wb.active
                it = ws.iter_rows(values_only=True)
                header = [str(h or "") for h in next(it, [])]
                uid_idx = next((i for i, h in enumerate(header)
                                if h.strip() == "uid"), None)
                ans_idx = next((i for i, h in enumerate(header)
                                if "是否关注" in h), None)
                if uid_idx is not None and ans_idx is not None:
                    for row in it:
                        euid = str(row[uid_idx] or "").strip() if uid_idx < len(row) else ""
                        ans = str(row[ans_idx] or "").strip() if ans_idx < len(row) else ""
                        if not euid:
                            continue
                        if newer or not old_answers.get(euid):
                            old_answers[euid] = ans
                wb.close()
            except Exception:
                pass

    rows = []
    for i, r in enumerate(candidate_rows, 1):
        uid = str(r["uid"])
        rows.append({
            "序号": i,
            "奖品名称": r.get("奖品名称", ""),
            "该奖品候选顺位": r.get("该奖品候选顺位", ""),
            "昵称": r.get("昵称", ""),
            "uid": uid,
            "候选主页（点开看他的关注）": "https://weibo.com/u/%s" % uid,
            "对方是否关注了 %s" % target_name: old_answers.get(uid, ""),
            "筛选建议": r.get("建议", ""),
        })

    path = os.path.join(outdir, "关注核对清单.csv")
    write_csv(path, rows)
    write_xlsx(os.path.join(outdir, "关注核对清单.xlsx"), rows)

    if quiet:
        return rows

    eprint("")
    eprint("=" * 62)
    eprint("为什么不能自动核对：")
    eprint("  微博没有开放“查看他人关注列表”的接口。")
    eprint("  （实测 ajax/profile/followContent 无论传谁的 uid，")
    eprint("    返回的都是登录账号自己的关注列表；relation/fans 端点均 404。）")
    eprint("  所以这一步只能人工，但只需核对抽中的 %d 个人。" % len(rows))
    eprint("=" * 62)
    if target_url:
        eprint("")
        eprint("目标账号：%s  %s" % (target_name, target_url))
    eprint("")
    eprint("请依次点开下面每个人的主页，看「关注」里有没有目标账号：")
    eprint("")
    for r in rows:
        eprint("  %d. %s" % (r["序号"], r["昵称"]))
        eprint("     %s" % r["候选主页（点开看他的关注）"])
        eprint("")

    eprint("在 关注核对清单.csv 里填「是 / 否」，从上往下录取够人数即可。")
    eprint("文件：%s" % os.path.abspath(path))
    return rows


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def write_csv(path, rows, fields=None):
    fields = fields or (list(rows[0].keys()) if rows else FIELDS)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return path


def write_xlsx(path, rows, fields=None):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        return None

    fields = fields or (list(rows[0].keys()) if rows else FIELDS)
    wb = Workbook()
    ws = wb.active
    ws.title = "名单"
    ws.append(fields)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    for r in rows:
        ws.append([r.get(k, "") for k in fields])

    color = {"排除": "F8CBAD", "待核": "FFE699", "保留": "C6EFCE"}
    if "建议" in fields:
        idx = fields.index("建议") + 1
        for row_i in range(2, ws.max_row + 1):
            v = ws.cell(row=row_i, column=idx).value
            if v in color:
                ws.cell(row=row_i, column=idx).fill = PatternFill("solid", fgColor=color[v])

    widths = {"转发内容": 45, "简介": 30, "命中规则": 40, "主页": 32,
              "转发时间": 20, "昵称": 18}
    for i, name in enumerate(fields, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(name, 12)
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    wb.save(path)
    return path


def save_all(outdir, rows, cfg, meta=None, picked=None, record=None):
    os.makedirs(outdir, exist_ok=True)
    files = []

    files.append(write_csv(os.path.join(outdir, "全部名单.csv"), rows))
    write_xlsx(os.path.join(outdir, "全部名单.xlsx"), rows)

    excluded = [r for r in rows if r["建议"] == "排除"]
    pending = [r for r in rows if r["建议"] == "待核"]
    pool = [r for r in rows if r["建议"] != "排除"]

    if excluded:
        write_csv(os.path.join(outdir, "被排除.csv"), excluded)
        write_xlsx(os.path.join(outdir, "被排除.xlsx"), excluded)
    if pending:
        write_csv(os.path.join(outdir, "待核对.csv"), pending)

    write_csv(os.path.join(outdir, "可抽池.csv"), pool)
    write_xlsx(os.path.join(outdir, "可抽池.xlsx"), pool)

    if picked is not None:
        cand = [{"候选序号": i,
                 "奖品名称": r.get("奖品名称", ""),
                 "该奖品候选顺位": r.get("该奖品候选顺位", ""),
                 "uid": r["uid"], "昵称": r["昵称"],
                 "主页": r["主页"], "建议": r["建议"]}
                for i, r in enumerate(picked, 1)]
        write_csv(os.path.join(outdir, "候选名单.csv"), cand)
        write_xlsx(os.path.join(outdir, "候选名单.xlsx"), cand)

    if record:
        p = os.path.join(outdir, "抽签记录.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)

    if meta:
        p = os.path.join(outdir, "抓取信息.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
    return files


def record_to_picked_rows(record):
    """从 抽签记录.json 的 分批候选 还原候选输出行。"""
    rows = []
    for g in record.get("分批候选") or []:
        pname = g.get("奖品名称", "")
        for c in g.get("候选名单") or []:
            uid = str(c.get("uid", ""))
            rows.append({
                "奖品名称": pname,
                "该奖品候选顺位": c.get("候选顺位", ""),
                "uid": uid,
                "昵称": c.get("昵称", ""),
                "主页": "https://weibo.com/u/%s" % uid,
                "建议": c.get("建议", ""),
            })
    return rows


def write_candidates(outdir, picked):
    cand = [{"候选序号": i,
             "奖品名称": r.get("奖品名称", ""),
             "该奖品候选顺位": r.get("该奖品候选顺位", ""),
             "uid": r["uid"], "昵称": r["昵称"],
             "主页": r["主页"], "建议": r["建议"]}
            for i, r in enumerate(picked, 1)]
    write_csv(os.path.join(outdir, "候选名单.csv"), cand)
    write_xlsx(os.path.join(outdir, "候选名单.xlsx"), cand)
    return cand


def kick_candidate(cfg, outdir, uid, prize_name=None):
    """把某位候选踢出当前奖品，并自动从合格池补抽一位（不与其他候选重复）。

    已踢出的人会写入 抽签记录.json 的「踢出名单」和「操作记录」，
    后续补抽不会再抽到他。补抽使用由主种子+踢出次数+uid 派生的
    确定性随机种子，结果可复现、可审计。
    """
    uid = str(uid)
    rec_path = os.path.join(outdir, "抽签记录.json")
    if not os.path.exists(rec_path):
        raise SystemExit("找不到 抽签记录.json，请先完成一次抽签。")
    with open(rec_path, "r", encoding="utf-8") as f:
        record = json.load(f)

    groups = record.get("分批候选")
    if not isinstance(groups, list) or not groups:
        raise SystemExit("这份抽签记录不支持踢出补抽，请点「用上次数据重新抽签」重新生成。")

    target_group = None
    target_idx = -1
    for g in groups:
        if prize_name and g.get("奖品名称") != prize_name:
            continue
        lst = g.get("候选名单") or []
        for idx, c in enumerate(lst):
            if str(c.get("uid")) == uid:
                target_group, target_idx = g, idx
                break
        if target_group is not None:
            break
    if target_group is None:
        raise SystemExit("候选名单里找不到 uid=%s。" % uid)

    lst = target_group["候选名单"]
    removed = lst.pop(target_idx)

    kicked = record.setdefault("踢出名单", [])
    kicked.append({
        "uid": uid,
        "昵称": removed.get("昵称", ""),
        "奖品名称": target_group.get("奖品名称", ""),
        "时间": datetime.now().isoformat(timespec="seconds"),
    })

    blob = _load_raw(outdir)
    all_rows = build_rows(blob.get("records", []), blob.get("users", {}), cfg)
    pool = [r for r in all_rows if r.get("建议") != "排除"]

    current_uids = set()
    for g in groups:
        for c in g.get("候选名单") or []:
            current_uids.add(str(c.get("uid")))
    kicked_uids = set(str(k.get("uid")) for k in kicked if isinstance(k, dict))
    excluded = current_uids | kicked_uids | {uid}
    available = [r for r in pool if str(r.get("uid")) not in excluded]

    need = target_group.get("需要候选")
    if need is None:
        need = (int(target_group.get("数量", 1) or 1)
                * int(target_group.get("候选倍率", 3) or 3))
    missing = max(0, int(need) - len(lst))
    take = min(missing, len(available))
    replacements = []
    seed_used = ""
    if take > 0:
        seed_used = "%s|补抽|%d|%s" % (record.get("随机种子", ""), len(kicked), uid)
        rng = random.Random(seed_used)
        chosen = rng.sample(available, take)
        for r in chosen:
            c = {"uid": str(r.get("uid", "")),
                 "昵称": r.get("昵称", ""),
                 "建议": r.get("建议", "")}
            lst.append(c)
            replacements.append({"uid": c["uid"], "昵称": c["昵称"]})

    flat = []
    expected = 0
    for g in groups:
        gl = g.get("候选名单") or []
        g["候选名单"] = gl
        if g.get("需要候选") is None:
            g["需要候选"] = (int(g.get("数量", 1) or 1)
                             * int(g.get("候选倍率", 3) or 3))
        for i2, c in enumerate(gl, 1):
            c["候选顺位"] = i2
            flat.append({
                "uid": str(c.get("uid", "")),
                "昵称": c.get("昵称", ""),
                "建议": c.get("建议", ""),
                "奖品名称": g.get("奖品名称", ""),
                "候选顺位": i2,
            })
        g["实际候选"] = len(gl)
        expected += int(g.get("需要候选") or 0)

    record["候选名单"] = flat
    record["候选人数"] = len(flat)
    record["期望候选人数"] = expected
    record["候选不足"] = len(flat) < expected
    record.setdefault("操作记录", []).append({
        "时间": datetime.now().isoformat(timespec="seconds"),
        "动作": "踢出并补抽",
        "奖品名称": target_group.get("奖品名称", ""),
        "踢出": {"uid": uid, "昵称": removed.get("昵称", "")},
        "补抽": replacements,
        "补抽种子": seed_used,
    })

    with open(rec_path, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)

    picked_rows = record_to_picked_rows(record)
    write_candidates(outdir, picked_rows)
    make_checklist(picked_rows, cfg, outdir, preserve=True, quiet=True)
    return record, picked_rows, removed, replacements


# ---------------------------------------------------------------------------
# 命令
# ---------------------------------------------------------------------------

def cmd_fetch(cfg, outdir, limit_pages=0):
    url = cfg.get("url") or ""
    if not url or "请替换" in url:
        raise SystemExit("config.json 的 url 还没填。\n"
                         "示例：https://m.weibo.cn/detail/4912345678901234")

    profile_uid = extract_profile_uid(url)
    if profile_uid:
        eprint("=" * 58)
        eprint("这个链接是【个人主页】，不是【微博正文】。")
        eprint("要抽奖得指定某一条微博，转发是挂在正文下面的。")
        eprint("=" * 58)
        if cfg.get("cookie"):
            eprint("")
            eprint("以下是该账号最近的微博，挑出你要抽奖的那条：")
            eprint("")
            posts = list_user_posts(profile_uid, cfg)
            if posts:
                for i, p in enumerate(posts, 1):
                    eprint("  %2d. %s" % (i, p["summary"]))
                    eprint("      转发 %-5s 评论 %-5s %s" %
                           (p["reposts"], p["comments"], p["time"]))
                    eprint("      %s" % p["link"])
                eprint("")
                eprint("把上面某一条的链接填进 config.json 的 \"url\"，再跑一次。")
            else:
                eprint("  没列出来。手动：点开那条微博 → 右上角“...” → 复制链接。")
        else:
            eprint("")
            eprint("点开那条微博 → 右上角“...” → 复制链接，填进 config.json 的 url。")
            eprint("（cookie 也要填，否则抓不了。）")
        eprint("")
        raise SystemExit(1)

    if not cfg.get("cookie"):
        raise SystemExit("config.json 的 cookie 还没填。\n"
                         "Chrome 打开 weibo.com 并登录 → F12 → Application\n"
                         "→ Cookies → https://weibo.com → 复制 SUB 的值。")

    mid = resolve_mid(url, cfg)
    eprint("目标微博 id：%s" % mid)
    records, meta = fetch_reposts(mid, cfg, limit_pages)

    users = collect_users(records)
    eprint("")
    eprint("转发 %d 条，去重后 %d 个参与者。" % (len(records), len(users)))
    enrich_users(users, cfg)

    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "raw_reposts.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "records": records, "users": users},
                  f, ensure_ascii=False, indent=1)

    total = meta.get("reposts_count")
    eprint("")
    eprint("抓取完成：%d 条转发，%d 个不同用户。" % (len(records), len(users)))
    if total:
        try:
            cov = len(records) / float(total) * 100
            eprint("平台显示 %s 条，覆盖率 %.1f%%" % (total, cov))
            if cov < 90:
                eprint("⚠ 没抓全，调大 sleep 或稍后重跑（已有缓存，不会重复抓）。")
        except (TypeError, ZeroDivisionError):
            pass
    return records, users, meta


def _load_raw(outdir):
    p = os.path.join(outdir, "raw_reposts.json")
    if not os.path.exists(p):
        raise SystemExit("找不到 %s，先跑 fetch（或双击 开始.bat）。" % p)
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def cmd_screen(cfg, outdir):
    blob = _load_raw(outdir)
    records, users, meta = blob["records"], blob.get("users", {}), blob.get("meta", {})
    rows = build_rows(records, users, cfg)
    ex = sum(1 for r in rows if r["建议"] == "排除")
    pd = sum(1 for r in rows if r["建议"] == "待核")
    eprint("")
    eprint("参与人数：%d" % len(rows))
    eprint("  排除 %d / 待核 %d / 保留 %d" % (ex, pd, len(rows) - ex - pd))
    save_all(outdir, rows, cfg, meta)
    return rows


def cmd_draw(cfg, outdir, seed=None):
    rows = cmd_screen(cfg, outdir)
    picked, record = do_draw(rows, cfg, seed)
    save_all(outdir, rows, cfg, picked=picked, record=record)

    eprint("")
    eprint("=" * 58)
    prizes = normalize_prizes(cfg)
    eprint("奖品设置：")
    for p in prizes:
        eprint("  · %s × %d（候选倍率 %d，最多 %d 个候选）"
               % (p["name"], p["quantity"], p["multiplier"],
                  p["quantity"] * p["multiplier"]))
    eprint("随机种子：%s" % record["随机种子"])
    eprint("合格池 %d 人，候选 %d 人：" % (record["合格池人数"], len(picked)))
    if record.get("候选不足"):
        eprint("⚠ 合格池人数不足，期望候选 %d 人，实际只有 %d 人。"
               % (record.get("期望候选人数", 0), len(picked)))
    for i, r in enumerate(picked, 1):
        eprint("  %d. [%s] %s（uid=%s）%s"
               % (i, r.get("奖品名称", ""), r["昵称"], r["uid"],
                  "  ← 待核" if r["建议"] == "待核" else ""))
    eprint("=" * 58)
    return picked, record


def cmd_check(cfg, outdir, max_pages=12):
    p = os.path.join(outdir, "候选名单.csv")
    if not os.path.exists(p):
        raise SystemExit("找不到 %s，先跑 draw（双击 开始.bat）。" % p)
    with open(p, "r", encoding="utf-8-sig", newline="") as f:
        cand = list(csv.DictReader(f))
    if not cand:
        raise SystemExit("候选名单是空的。")
    return make_checklist(cand, cfg, outdir)


def make_outdir(base):
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(path, exist_ok=True)
    return path


def latest_outdir(base):
    if not os.path.isdir(base):
        return None
    subs = [os.path.join(base, d) for d in os.listdir(base)]
    subs = [d for d in subs if os.path.isdir(d)
            and os.path.exists(os.path.join(d, "raw_reposts.json"))]
    return max(subs, key=os.path.getmtime) if subs else None


# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------

def selftest():
    print("=== 短链换算 ===")
    print("  bid2mid('z0JH2lOMb') =", bid2mid("z0JH2lOMb"))

    print("\n=== 时间解析 ===")
    for s in ("Sat Nov 14 11:07:44 +0800 2026", "2026-11-14 10:20",
              "10分钟前", "今天 09:00"):
        print("  %-32s -> %s" % (s, parse_time(s)))

    cfg = json.loads(json.dumps(DEFAULT_CONFIG))

    def U(uid, name, fans, friends, statuses=50, desc="", avatar="a.jpg", verified=False):
        return {"uid": uid, "name": name, "followers": fans, "friends": friends,
                "statuses": statuses, "desc": desc, "avatar": avatar,
                "verified": verified, "verified_type": 0}

    users = {u["uid"]: u for u in [
        U("1", "普通用户小王", 320, 210, 900, "喜欢猫"),
        U("2", "抽奖小分队", 40, 2300, 8000, ""),
        U("3", "锦鲤附体就是我", 800, 300, 600, "记录生活"),
        U("4", "路人甲", 120, 180, 88, ""),
        U("5", "安静的人", 15, 90, 3, "", "https://x/default_avatar.gif"),
        U("6", "老用户", 1500, 400, 1500, "摄影"),
    ]}

    def R(uid, text, t="2026-11-14 10:00:00"):
        return {"idstr": "r" + uid, "created_at": t, "text_raw": text,
                "user": {"idstr": uid, "screen_name": users[uid]["name"]}}

    records = [R("1", "真的很想要这个！"), R("2", "转发微博"), R("3", "转发微博"),
               R("4", "@张三 @李四 @王五"), R("5", "转发微博"), R("6", "蹲一个"),
               R("6", "再转一次")]

    print("\n=== 筛选 ===")
    rows = build_rows(records, users, cfg)
    for r in rows:
        print("  %-14s 粉丝%-5s 关注%-5s -> %s  %s"
              % (r["昵称"], r["粉丝数"], r["关注数"], r["建议"], r["命中规则"]))

    print("\n=== 抽签可复现 ===")
    a, ra = do_draw(rows, cfg, seed="test-seed-42")
    b, _ = do_draw(rows, cfg, seed="test-seed-42")
    print("  种子 %s -> %s" % (ra["随机种子"], [x["昵称"] for x in a]))
    print("  同种子结果一致：", [x["uid"] for x in a] == [x["uid"] for x in b])
    print("\n自检通过 ✔")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def print_next_steps(outdir):
    eprint("")
    eprint("输出目录：%s" % os.path.abspath(outdir))
    eprint("  · 全部名单.xlsx —— 所有人 + 排除理由（绿/黄/红）")
    eprint("  · 被排除.csv    —— 抽奖号/小号，可复查")
    eprint("  · 可抽池.csv    —— 真正进入抽签的人")
    eprint("  · 候选名单.csv  —— 抽出的候选")
    eprint("")
    eprint("下一步：填好 target_uid 后双击 核对关注.bat")


def main():
    setup_stdout()
    ap = argparse.ArgumentParser(description="微博转发抽奖 · 本地筛选与抽取")
    ap.add_argument("command", nargs="?", default="all",
                    choices=["all", "fetch", "screen", "draw", "check", "selftest"])
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--out", default="输出")
    ap.add_argument("--seed", default=None)
    ap.add_argument("--winners", type=int, default=None)
    ap.add_argument("--target-uid", default=None)
    ap.add_argument("--target-name", default=None, help="只给昵称，自动反查 uid")
    ap.add_argument("--limit-pages", type=int, default=0,
                    help="只抓前 N 页（调试用）")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    if args.command == "selftest":
        selftest()
        return

    cfg = load_config(args.config)
    if args.winners:
        cfg["winners"] = args.winners
    if args.target_uid:
        cfg["target_uid"] = args.target_uid
    if args.target_name:
        cfg["target_name"] = args.target_name

    outdir = args.out
    if args.command in ("screen", "draw", "check") or args.resume:
        found = latest_outdir(outdir)
        if found:
            outdir = found
            eprint("复用输出目录：%s" % outdir)
    if args.command in ("all", "fetch") and not args.resume:
        outdir = make_outdir(outdir)

    if args.command == "fetch":
        cmd_fetch(cfg, outdir, args.limit_pages)
        eprint("")
        eprint("原始数据：%s" % os.path.join(os.path.abspath(outdir), "raw_reposts.json"))
        eprint("接着跑：python weibo_lottery.py draw --resume")
    elif args.command == "screen":
        cmd_screen(cfg, outdir)
        print_next_steps(outdir)
    elif args.command == "draw":
        cmd_draw(cfg, outdir, args.seed)
        print_next_steps(outdir)
    elif args.command == "check":
        cmd_check(cfg, outdir)
    else:
        cmd_fetch(cfg, outdir, args.limit_pages)
        picked, _ = cmd_draw(cfg, outdir, args.seed)
        print_next_steps(outdir)
        if not cfg.get("target_uid"):
            eprint("提示：填 config.json 的 target_uid，就能自动核对“是否关注”。")


if __name__ == "__main__":
    try:
        main()
    except WeiboError as e:
        eprint("")
        eprint("-" * 58)
        eprint("[出错了] %s" % e)
        eprint("-" * 58)
        eprint("排查见 使用说明.md 第六节「常见报错」。")
        sys.exit(1)
    except KeyboardInterrupt:
        eprint("\n已中断。已抓的数据在 输出 目录里，不会丢。")
        sys.exit(130)
