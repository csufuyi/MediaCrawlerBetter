# -*- coding: utf-8 -*-
"""采集优化开关与公共工具（2026-12-11）：
- MC_FAIL_ON_LOGIN_EXPIRED=1 : 掉登录立即退出（exit code 3），不卡在等扫码（#19）
- MC_SEARCH_ONLY=1           : 只翻搜索页，不拉详情和评论（#14）
- MC_SKIP_SEEN=1             : 已采帖子跳过详情；评论只在评论数增长 >= MC_COMMENT_DELTA(默认10) 时补抓（#15-A）
- 重复帖标记                 : 关键词重采或别的词搜到采过的帖子 → 写 data/<平台>/jsonl/dup_hits_<日期>.jsonl（始终开启）
- MC_JITTER=1                : 请求间隔加随机抖动（默认 0.7x–1.35x，#15-G）
- ReqCounter                 : 按接口统计本次运行真实请求数（#15）
"""
from __future__ import annotations

import asyncio
import collections
import glob
import json
import os
import random
import re
from typing import Dict, List, Optional, Tuple


def _env_on(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def fail_on_login_expired() -> bool:
    return _env_on("MC_FAIL_ON_LOGIN_EXPIRED", False)


def search_only() -> bool:
    return _env_on("MC_SEARCH_ONLY", False)


def skip_seen_enabled() -> bool:
    return _env_on("MC_SKIP_SEEN", False)


def comment_delta() -> int:
    try:
        return max(0, int(os.environ.get("MC_COMMENT_DELTA", "10")))
    except ValueError:
        return 10


def min_comments() -> int:
    """新帖评论数低于此值时不发评论请求（0=不限制，建议设为 5 省请求）。"""
    try:
        return max(0, int(os.environ.get("MC_MIN_COMMENTS", "0")))
    except ValueError:
        return 0


def jitter_enabled() -> bool:
    return _env_on("MC_JITTER", True)


def jitter_seconds(base_sec: float) -> float:
    if base_sec <= 0:
        return 0.0
    if not jitter_enabled():
        return float(base_sec)
    return round(random.uniform(base_sec * 0.7, base_sec * 1.35), 2)


async def smart_sleep(base_sec: float) -> float:
    s = jitter_seconds(base_sec)
    if s > 0:
        await asyncio.sleep(s)
    return s


def parse_count(v) -> int:
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().replace(",", "").replace("+", "")
    m = re.match(r"^([\d.]+)\s*([万wW千kK])?$", s)
    if not m:
        digits = re.findall(r"\d+", s)
        return int(digits[0]) if digits else 0
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit in ("万", "w"):
        return int(num * 10000)
    if unit in ("千", "k"):
        return int(num * 1000)
    return int(num)


def _jsonl_root(platform: str, base_dir: Optional[str] = None) -> str:
    sub = "douyin" if platform in ("dy", "douyin") else platform
    return base_dir or os.path.join(os.getcwd(), "data", sub, "jsonl")


def load_history(platform: str, base_dir: Optional[str] = None) -> Tuple[Dict[str, int], Dict[str, List[str]]]:
    """扫描本地 search_contents_*.jsonl → ({content_id: 历史最大评论数}, {content_id: [命中过的关键词, 按首次出现排序]})。
    重复帖标记（dup_hits）靠第二张表判断「同词重采 / 他词命中」。"""
    sub = "douyin" if platform in ("dy", "douyin") else platform
    id_key = "aweme_id" if sub == "douyin" else "note_id"
    root = _jsonl_root(platform, base_dir)
    seen: Dict[str, int] = {}
    kws: Dict[str, List[str]] = {}
    if not os.path.isdir(root):
        return seen, kws
    for path in sorted(glob.glob(os.path.join(root, "search_contents_*.jsonl"))):
        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    cid = str(d.get(id_key) or "").strip()
                    if not cid:
                        continue
                    c = parse_count(d.get("comment_count"))
                    if cid not in seen or c > seen[cid]:
                        seen[cid] = c
                    kw = str(d.get("source_keyword") or "").strip()
                    lst = kws.setdefault(cid, [])
                    if kw and kw not in lst:
                        lst.append(kw)
        except OSError:
            continue
    # 补上重复账本里记过的命中词（小红书重复帖不再写 search_contents，词只记在 dup_hits 里）
    for path in sorted(glob.glob(os.path.join(root, "dup_hits_*.jsonl"))):
        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    cid, kw = str(d.get("content_id") or ""), str(d.get("keyword") or "")
                    if cid and kw:
                        lst = kws.setdefault(cid, [])
                        if kw not in lst:
                            lst.append(kw)
        except OSError:
            continue
    return seen, kws


def load_seen(platform: str, base_dir: Optional[str] = None) -> Dict[str, int]:
    """扫描本地 jsonl，返回 {content_id: max_comment_count}。"""
    return load_history(platform, base_dir)[0]


def dup_type(prev_kws: List[str], keyword: str) -> str:
    """同词重采：以前只被这个词采到过；他词命中：以前是别的词采到的；两者都有：同词重采+他词命中。"""
    same = keyword in prev_kws
    other = any(k != keyword for k in prev_kws)
    if same and other:
        return "同词重采+他词命中"
    return "同词重采" if same else "他词命中"


def record_dup(platform: str, content_id: str, keyword: str, prev_kws: List[str],
               prev_cmt: Optional[int], cur_cmt: Optional[int], title: str = "", url: str = "",
               action: str = "", base_dir: Optional[str] = None) -> dict:
    """重复命中帖打标记：追加一行到 data/<平台>/jsonl/dup_hits_<日期>.jsonl，并打 [DupHit] 日志。
    action：这次怎么处理的（跳过详情 / 补评论 / 照常入库 …），方便回看。"""
    import datetime as _dt
    rec = {
        "platform": "douyin" if platform in ("dy", "douyin") else platform,
        "content_id": content_id,
        "keyword": keyword,
        "dup_type": dup_type(prev_kws, keyword),
        "prev_keywords": list(prev_kws),
        "prev_comment_count": prev_cmt,
        "comment_count": cur_cmt,
        "title": (title or "")[:80],
        "url": url,
        "action": action,
        "ts": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    root = _jsonl_root(platform, base_dir)
    try:
        os.makedirs(root, exist_ok=True)
        with open(os.path.join(root, f"dup_hits_{_dt.date.today().isoformat()}.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass
    try:
        from tools import utils as _u
        _u.logger.info(f"[DupHit] {rec['platform']} {content_id} kw={keyword} {rec['dup_type']} "
                       f"之前命中词={'、'.join(prev_kws) or '-'} 评论 {prev_cmt}→{cur_cmt} {action}")
    except Exception:
        pass
    return rec


def xhs_search_card_to_note(post_item: dict) -> dict:
    """将小红书搜索页单条卡片转为 xhs_store.update_xhs_note 兼容的结构（只搜索模式，不发详情请求）。"""
    card = post_item.get("note_card") or {}
    user = dict(card.get("user") or {})
    if not user.get("nickname") and user.get("nick_name"):
        user["nickname"] = user["nick_name"]
    interact = dict(card.get("interact_info") or {})
    if "share_count" not in interact and "shared_count" in interact:
        interact["share_count"] = interact["shared_count"]
    cover = card.get("cover") or {}
    img_url = cover.get("url_default") or cover.get("url_pre") or cover.get("url") or ""
    pub_text = ""
    for tag in card.get("corner_tag_info") or []:
        if isinstance(tag, dict) and tag.get("type") == "publish_time":
            pub_text = str(tag.get("text") or "")
            break
    return {
        "note_id": post_item.get("id") or card.get("note_id") or "",
        "type": card.get("type") or "",
        "title": card.get("display_title") or card.get("title") or "",
        "desc": "",
        "time": pub_text,
        "last_update_time": 0,
        "user": user,
        "interact_info": interact,
        "image_list": [{"url": img_url, "url_default": img_url}] if img_url else [],
        "tag_list": [],
        "xsec_token": post_item.get("xsec_token") or "",
        "xsec_source": post_item.get("xsec_source") or "pc_search",
        "search_only": True,
    }


class ReqCounter:
    """按接口 path 统计本次运行的实际 HTTP 请求数。"""

    def __init__(self) -> None:
        self.counts: collections.Counter = collections.Counter()

    def inc(self, url_or_uri: str) -> None:
        u = str(url_or_uri or "")
        u = u.split("?", 1)[0]
        if "://" in u:
            parts = u.split("://", 1)[1].split("/", 1)
            u = "/" + parts[1] if len(parts) > 1 else "/"
        self.counts[u] += 1

    def total(self) -> int:
        return sum(self.counts.values())

    def summary(self) -> str:
        parts = ", ".join(f"{k}={v}" for k, v in self.counts.most_common())
        return f"total={self.total()} ({parts})"
