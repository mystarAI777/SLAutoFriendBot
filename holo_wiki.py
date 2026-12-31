"""ホロライブ非公式wikiを会話時に検索する。DBには保存せず、短時間だけメモリに置く。

許可された /d/ のメンバーページだけを読む (robots.txt で禁止の検索URLは使わない)。
"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta
import html
import random
import re
import threading
import time
from urllib.parse import quote

import holo_quality as hq

BASE = "https://seesaawiki.jp/hololivetv/d/"
PAGES = (("語録", "【語録】"), ("関連語", "【関連語】"), ("人物", ""))
TTL = 6 * 3600        # 取得できたページを使い回す時間
RETRY = 15 * 60       # 取得に失敗したページを再試行するまでの時間
MAX_PAGES = 18        # メモリに置くページ数 (約6人分)
MAX_BYTES = 2 * 1024 * 1024
WAIT = 4              # 会話を待たせる上限(秒)。間に合わない分は次の会話で使う
HEADING = re.compile(r'<h([345]) id="content_[\d_]+">(.*?)</h\1>', re.S)
ROW = re.compile(r"<tr[^>]*>\s*<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>\s*</tr>", re.S)
SKIP = ("コメント", "語録集", "個別ページ", "X(Twitter)", "メニュー", "宣材", "キービジュアル")
# 話題と無関係に選ぶ時は、性的・攻撃的な項目を避ける
UNSAFE = re.compile(r"エロ|えち|エッチ|下ネタ|性的|セクハラ|アダルト|FAQ|F\*?ck|Fワード|おしり|お尻|胸|パンツ|死ね|殺|ケツ|う[〇○◯ん]こ|ちん[ちこ]|さきっちょ|禁止ワード|バッドマナー", re.I)
FILLER = re.compile(r"今日|昨日|明日|最近|配信|見た|観た|話して|ホロライブ|ホロメン|教えて|知ってる|知ってた|どんな|どういう|について|ありますか|ある|なんだっけ|だっけ|って|とは|"
                    r"なに|何|意味|好き|面白い|ください|かな|よね|だよ|です|ます|ちゃん|さん|[\s？?！!。、「」『』]")
KINDS = {"語録": ("語録", "口癖", "名言", "迷言", "セリフ", "言葉"),
         "関連語": ("エピソード", "ネタ", "用語", "伝説", "昔", "思い出", "元ネタ")}

_cache = OrderedDict()
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="holo-wiki")


def page_url(member, suffix):
    return BASE + quote(member + suffix, encoding="euc-jp", errors="strict")


def plain(fragment):
    s = re.sub(r"<(script|style)\b.*?</\1>|<rt>.*?</rt>", "", fragment, flags=re.S)
    s = re.sub(r"<a href=\"#footer-footnote[^>]*>.*?</a>", "", s, flags=re.S)
    s = re.sub(r"<br\s*/?>|</(?:p|li|div|tr|blockquote)>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s)).replace("\ufffd", "")
    lines = (re.sub(r"\s+", " ", x).strip() for x in s.split("\n"))
    return "\n".join(x for x in lines if x)


def parse(source):
    """見出しごとの (題名, 本文) に分ける。長い本文は約350字ごとに区切る"""
    source = source.split('id="page-footer"', 1)[0]
    entries = []
    marks = list(HEADING.finditer(source))
    head = source[:marks[0].start()] if marks else source
    for th, td in ROW.findall(head):
        title, body = plain(th).replace("\n", " "), plain(td).replace("\n", " ")
        if title and body and len(title) <= 20:
            entries.append((title, body[:350]))
    for i, m in enumerate(marks):
        title = plain(m[2]).replace("\n", " ")
        if title.startswith("このページへのコメント"):
            break
        end = marks[i + 1].start() if i + 1 < len(marks) else len(source)
        body = source[m.end():end]
        for th, td in ROW.findall(body):
            name, value = plain(th).replace("\n", " "), plain(td).replace("\n", " ")
            if name and value and len(name) <= 20:
                entries.append((name, value[:350]))
        if any(x in title for x in SKIP):
            continue
        chunk = ""
        for line in plain(ROW.sub("", body)).split("\n"):
            if chunk and len(chunk) + len(line) > 350:
                entries.append((title, chunk))
                chunk = ""
            chunk += (" " if chunk else "") + line[:350]
        if len(chunk) >= 8:
            entries.append((title, chunk))
    return entries


def download(url):
    import requests
    with requests.get(url, timeout=(3, 8), stream=True, allow_redirects=False, headers={
            "User-Agent": "Mozilla/5.0 (compatible; MochikoBot/1.0)", "Accept-Language": "ja"}) as r:
        if r.status_code != 200:
            raise OSError(f"HTTP {r.status_code}")
        data = b""
        for part in r.iter_content(65536):
            data += part
            if len(data) > MAX_BYTES:
                raise OSError("page too large")
    return data.decode("euc-jp", "replace")


def load(member, kind, suffix, fetch, log):
    key = (member, kind)
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            _cache.move_to_end(key)
            return hit[1]
    try:
        entries, keep = parse(fetch(page_url(member, suffix))), TTL
    except Exception as e:
        entries, keep = [], RETRY
        if log:
            log(f"wiki取得失敗 {member}{suffix}: {type(e).__name__}: {str(e)[:80]}")
    with _lock:
        _cache[key] = (time.time() + keep, entries)
        _cache.move_to_end(key)
        while len(_cache) > MAX_PAGES:
            _cache.popitem(last=False)
    return entries


def pages(member, fetch=download, log=None, seconds=WAIT):
    jobs = {_pool.submit(load, member, kind, suffix, fetch, log): kind for kind, suffix in PAGES}
    done, _ = wait(jobs, timeout=seconds)
    result = {jobs[j]: j.result() for j in done}
    return {kind: result.get(kind, []) for kind, _ in PAGES}


def topic_of(message, aliases):
    topic = hq.norm(message)
    for a in sorted({hq.norm(a) for a in aliases}, key=len, reverse=True):
        topic = topic.replace(a, " ")
    return FILLER.sub(" ", topic).strip(" のはがをにでと")


def rank(topic, found, message=""):
    """質問に合う項目を (点数, 種類, 題名, 本文) で返す"""
    scored = []
    for words in KINDS.values():
        for w in words:
            topic = topic.replace(w, " ")
    flat = re.sub(r"[\s\W]", "", topic)
    likes = [w for w in ("好きな", "嫌いな", "苦手な") if w in message]
    if len(flat) < 2 and not likes:
        return scored
    words = set(re.findall(r"[一-龥々]{2,}|[ァ-ヶー]{2,}|[a-z0-9]{2,}", topic))
    for kind, entries in found.items():
        for title, body in entries:
            t, b = hq.norm(title), hq.norm(body)
            core = re.sub(r"[\s\W]", "", t)
            score = 3 * hq.relevance(topic, title) + hq.relevance(topic, body) if len(flat) >= 2 else 0
            score += sum(1.5 if w in t else .6 if w in b else 0 for w in words)
            if len(core) >= 3 and core in flat:
                score += 3
            if any(w in t for w in likes):
                score += 1.5
            if score >= 1 and (not UNSAFE.search(title + body) or core and core in flat):
                scored.append((score, kind, title, body))
    scored.sort(key=lambda x: -x[0])
    return [x for x in scored if x[0] >= scored[0][0] * .5]


def has_topic(member, aliases, message, fetch=download, log=None, seconds=WAIT):
    return bool(rank(topic_of(message, aliases), pages(member, fetch, log, seconds), message))


def context(message, member, aliases, fetch=download, log=None, limit=4, budget=1000, seconds=WAIT):
    found = pages(member, fetch, log, seconds)
    picked = [(k, t, b) for _, k, t, b in rank(topic_of(message, aliases), found, message)[:limit]]
    label = "質問に関係する項目"
    if not picked:
        q = hq.norm(message)
        wanted = [k for k, words in KINDS.items() if any(w in q for w in words)] or list(KINDS)
        for kind in wanted:
            safe = [(kind, t, b) for t, b in found.get(kind, []) if len(b) >= 20 and not UNSAFE.search(t + b)]
            picked += random.sample(safe, min(len(safe), 3 if len(wanted) == 1 else 1))
        label = "この人らしさの参考（質問の答えではない）"
    lines, used = [], 0
    for kind, title, body in picked:
        line = f"- [{kind}] {title}: " + hq.article_excerpt(message, body.replace("\n", " "), 260)
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return ""
    day = (datetime.utcnow() + timedelta(hours=9)).strftime("%Y/%m/%d")
    return (f"▼{member}（{label}）\n" + "\n".join(lines)
            + f"\n  出典:ホロライブ非公式wiki「{member}」関連ページ {day}時点 {page_url(member, '')}")
