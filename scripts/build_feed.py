#!/usr/bin/env python3
"""Gom tin nổi bật 7 ngày gần nhất từ các nguồn miễn phí, ghi ra site/feed.json.

Chỉ dùng thư viện chuẩn của Python. Mỗi nguồn lỗi thì bỏ qua, không làm hỏng cả lần chạy.
"""
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

DAYS = 7
NOW = datetime.now(timezone.utc)
SINCE = NOW - timedelta(days=DAYS)
OUT = os.path.join(os.path.dirname(__file__), "..", "site", "feed.json")
UA = "newsfeed-pages/1.0 (+https://github.com)"
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
PER_TAB = 30

# Từ khoá để phân loại tin vào tab
BRANDS = r"gpt|o\d|claude|opus|sonnet|haiku|fable|gemini|gemma|llama|qwen|deepseek|mistral|mixtral|magistral|kimi|grok|phi|nemotron|glm|minimax|olmo|command[- ]?r|granite|muse|ergo"
RE = lambda p: re.compile(p, re.I)
MODEL_STRONG = RE(rf"\b({BRANDS})[- ]?v?\d|\bopen[- ]?weights?\b|\b(language|foundation|frontier|reasoning|embedding|vision|speech|video|image|diffusion|world) models?\b|\bllms?\b|\bbenchmarks?\b|\b\d+(\.\d+)?b (params|parameters)\b|\btext-to-(image|video|speech)\b|\bnew model\b|\bmodel (release|card|weights)\b")
MODEL_WEAK = RE(rf"\b({BRANDS})\b")
MODEL_CTX = RE(r"\b(model|release[sd]?|launch(es|ed)?|introduc(es|ing)|weights|benchmark|parameters|context window|tokens?)\b")
ECO_STRONG = RE(r"\bmcp\b|model context protocol|\bagent ?skills?\b|\bclaude skills?\b|\bskills?\.md\b|\bagents\.md\b|\ba2a\b|\bclaude code (plugin|hook|skill)s?\b|\bsubagents?\b")
ECO_WEAK = RE(r"\b(plugins?|marketplace|extensions?|hooks?|skills?)\b")
TOOLS = RE(r"\b(copilot|cursor|codex|claude code|gemini cli|windsurf|cline|aider|devin|coding agents?|ai agents?|agentic|vibe[- ]?cod\w*|ai[- ]coding|ai code review|kiro|antigravity|opencode|replit|lovable|bolt\.new|v0|jules|amp code|zed)\b")
AI_RE = RE(r"\b(ai|llms?|gpt|claude|gemini|openai|anthropic|agents?|copilot|ml|neural|mcp|inference|prompt\w*|chatgpt|rag)\b")


AI_DOMAINS = RE(r"(^|\.)(openai\.com|anthropic\.com|claude\.(ai|com)|deepmind\.(google|com)|ai\.google(\.dev)?|blog\.google|huggingface\.co|mistral\.ai|x\.ai|cohere\.com|perplexity\.ai|ai\.meta\.com|llama\.com|qwenlm\.github\.io|deepseek\.com|moonshot\.ai|thinkingmachines\.ai)$")


def classify(text, default=None, url=""):
    """Trả về tab phù hợp nhất theo từ khoá (và tên miền của link nếu có)."""
    host = urllib.parse.urlparse(url).hostname or "" if url else ""
    ai = bool(AI_RE.search(text)) or bool(AI_DOMAINS.search(host.removeprefix("www.")))
    if ai and not AI_RE.search(text):
        # Tiêu đề quá ngắn nhưng link là của hãng AI: coi như tin AI
        if MODEL_STRONG.search(text) or MODEL_CTX.search(text):
            return "models"
        return default or "tools"
    if ECO_STRONG.search(text) or (ai and ECO_WEAK.search(text)):
        return "eco"
    if MODEL_STRONG.search(text) or (MODEL_WEAK.search(text) and MODEL_CTX.search(text)):
        return "models"
    if TOOLS.search(text) or (ai and re.search(r"\b(sdk|api|cli|ide|editor|terminal|developers?)\b", text, re.I)):
        return "tools"
    if default:
        return default
    return "tools" if ai or MODEL_WEAK.search(text) else "tech"


def log(*a):
    print(*a, file=sys.stderr)


def get(url, headers=None, timeout=25):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, headers=None):
    return json.loads(get(url, headers).decode("utf-8", "replace"))


def clean(text, n=600):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M %z"):
        try:
            d = datetime.strptime(s, fmt)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def item(title, url, date, source, summary="", score=0, tab=None, kind="news", **meta):
    """meta: pts, cmt, hn (link thảo luận), stars, lang, likes, dl, task, tags"""
    it = {"t": clean(title, 200), "u": url, "d": date.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
          "src": source, "s": clean(summary), "score": score, "tab": tab, "kind": kind}
    it.update({k: v for k, v in meta.items() if v not in (None, "", 0, [])})
    return it


# ---------- Nguồn ----------

def hn_text(h, n=600):
    """Chữ người đăng viết trên HN. Bài có link thì chỉ dùng cho Show HN; câu kiểu "Related: <link>" thì bỏ."""
    t = clean(h.get("story_text") or "", n)
    if h.get("url") and not (h.get("title") or "").startswith("Show HN"):
        return ""
    rest = re.sub(r"https?://\S+", "", t).strip()
    if len(rest) < 60 or re.match(r"(?i)(related|see also|previously|via|discussion)\b", rest):
        return ""
    return t


def hacker_news():
    out = []
    since = int(SINCE.timestamp())
    for page in range(3):
        q = urllib.parse.urlencode({"tags": "story", "numericFilters": f"created_at_i>{since},points>80",
                                    "hitsPerPage": 100, "page": page})
        data = get_json(f"https://hn.algolia.com/api/v1/search?{q}")
        for h in data.get("hits", []):
            title = h.get("title") or ""
            url = h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}"
            d = datetime.fromtimestamp(h["created_at_i"], timezone.utc)
            pts, com = h.get("points", 0), h.get("num_comments", 0)
            out.append(item(title, url, d, "Hacker News", hn_text(h), _raw=hn_text(h, 1500), score=pts, tab=classify(title, url=url),
                            pts=pts, cmt=com, hn=f"https://news.ycombinator.com/item?id={h['objectID']}"))
        if page + 1 >= data.get("nbPages", 0):
            break
    return out


def lobsters():
    out = []
    for path in ("hottest.json", "page/2.json"):
        for s in get_json(f"https://lobste.rs/{path}"):
            d = parse_date(s.get("created_at"))
            if not d or d < SINCE:
                continue
            title, tags = s.get("title", ""), " ".join(s.get("tags", []))
            out.append(item(title, s.get("url") or s.get("short_id_url"), d, "Lobsters",
                            s.get("description_plain") or s.get("description") or "",
                            _raw=clean(s.get("description_plain") or s.get("description") or "", 1500),
                            score=s.get("score", 0) * 3, tab=classify(title + " " + tags, url=s.get("url") or ""),
                            pts=s.get("score", 0), cmt=s.get("comment_count", 0), hn=s.get("short_id_url"),
                            tags=s.get("tags", [])[:4]))
    return out


def huggingface_models():
    out = []
    data = get_json("https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit=60&full=false")
    for m in data:
        d = parse_date(m.get("createdAt"))
        if not d or d < NOW - timedelta(days=21):  # model mới (3 tuần) đang trending trong tuần
            continue
        mid = m.get("id") or m.get("modelId")
        if re.search(r"gguf|awq|gptq|mlx|exl2|bnb|\b\d-?bit|uncensored|abliterated|quant|fp8|nvfp4", mid, re.I):
            continue  # bỏ bản lượng tử hoá / bản sao, giữ model gốc
        task = m.get("pipeline_tag") or "model"
        lora = re.search(r"lora|adapter", mid, re.I) or any("lora" in str(t).lower() for t in m.get("tags", []))
        out.append(item(f"{mid}", f"https://huggingface.co/{mid}", d, "Hugging Face", "",
                        score=m.get("likes", 0), tab="eco" if lora else "models", kind="model",
                        likes=m.get("likes", 0), dl=m.get("downloads", 0), task=task))
    return out


def github_repos():
    out = []
    since = SINCE.strftime("%Y-%m-%d")
    headers = {"Accept": "application/vnd.github+json"}
    if GH_TOKEN:
        headers["Authorization"] = f"Bearer {GH_TOKEN}"
    queries = {
        "eco": ["topic:mcp", "topic:mcp-server", "topic:claude-code", "topic:agent-skills", "topic:claude-skills",
                "mcp server in:name,description", "topic:prompts", "topic:system-prompts", "topic:prompt-engineering",
                "topic:lora"],
        "tools": ["topic:ai-coding", "topic:coding-agent", "topic:llm-tools"],
        "models": ["topic:llm topic:inference"],
    }
    seen = set()
    for tab, qs in queries.items():
        for q in qs:
            url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
                {"q": f"{q} created:>={since}", "sort": "stars", "order": "desc", "per_page": 15})
            try:
                data = get_json(url, headers)
            except Exception as e:  # rate limit hoặc lỗi tạm thời
                log("github", q, e)
                continue
            for r in data.get("items", []):
                if r["full_name"] in seen or r.get("stargazers_count", 0) < 15:
                    continue
                seen.add(r["full_name"])
                d = parse_date(r.get("created_at"))
                out.append(item(r["full_name"], r["html_url"], d, "GitHub", r.get("description") or "",
                                score=r["stargazers_count"], tab=tab, kind="repo",
                                stars=r["stargazers_count"], lang=r.get("language"), forks=r.get("forks_count", 0),
                                tags=(r.get("topics") or [])[:4]))
            time.sleep(2)
    return out


def devto():
    out = []
    for tag in ("ai", "mcp", "llm"):
        for a in get_json(f"https://dev.to/api/articles?tag={tag}&top={DAYS}&per_page=20",
                          {"Accept": "application/vnd.forem.api-v1+json", "User-Agent": "Mozilla/5.0 (newsfeed bot)"}):
            d = parse_date(a.get("published_at"))
            if not d or d < SINCE:
                continue
            title = a.get("title", "")
            out.append(item(title, a["url"], d, "DEV", a.get("description", ""),
                            score=a.get("positive_reactions_count", 0), tab=classify(title + " " + " ".join(a.get("tag_list", [])), "tools"),
                            likes=a.get("positive_reactions_count", 0), cmt=a.get("comments_count", 0),
                            rt=a.get("reading_time_minutes", 0), tags=a.get("tag_list", [])[:4]))
    return out


# RSS/Atom: (tên, url, tab mặc định hoặc None để tự phân loại, điểm cơ bản)
FEEDS = [
    ("OpenAI", "https://openai.com/news/rss.xml", "models", 400),
    ("Google AI Blog", "https://blog.google/technology/ai/rss/", "models", 300),
    ("Google DeepMind", "https://deepmind.google/discover/blog/rss.xml", "models", 350),
    ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml", "models", 200),
    ("Simon Willison", "https://simonwillison.net/atom/entries/", None, 150),
    ("GitHub Changelog", "https://github.blog/changelog/feed/", "tools", 150),
    ("GitHub Blog", "https://github.blog/feed/", None, 200),
    ("VS Code", "https://code.visualstudio.com/feed.xml", "tools", 250),
    ("Cloudflare Blog", "https://blog.cloudflare.com/rss/", "tech", 200),
    ("Node.js", "https://nodejs.org/en/feed/blog.xml", "tech", 250),
    ("Go Blog", "https://go.dev/blog/feed.atom", "tech", 300),
    ("Rust Blog", "https://blog.rust-lang.org/feed.xml", "tech", 300),
    ("Python Insider", "https://pythoninsider.blogspot.com/feeds/posts/default", "tech", 250),
    ("InfoQ", "https://feed.infoq.com/", None, 100),
    ("The Register DevOps", "https://www.theregister.com/software/devops/headlines.atom", "tech", 100),
    ("MCP Blog", "https://blog.modelcontextprotocol.io/index.xml", "eco", 400),
]
NS = {"a": "http://www.w3.org/2005/Atom"}


def rss(name, url, tab, base):
    out = []
    root = ET.fromstring(get(url))
    entries = root.findall(".//item") or root.findall(".//a:entry", NS)
    for e in entries[:60]:
        def t(*tags):
            for tg in tags:
                x = e.find(tg, NS)
                if x is not None and (x.text or "").strip():
                    return x.text.strip()
            return ""
        title = t("title", "a:title")
        link = t("link")
        if not link:
            le = e.find("a:link[@rel='alternate']", NS) or e.find("a:link", NS)
            link = le.get("href") if le is not None else ""
        d = parse_date(t("pubDate", "a:published", "a:updated", "{http://purl.org/dc/elements/1.1/}date"))
        if not title or not link.startswith("http") or not d or d < SINCE or d > NOW + timedelta(days=1):
            continue
        summary = t("description", "a:summary", "a:content")
        full = t("{http://purl.org/rss/1.0/modules/content/}encoded", "a:content") or summary
        words = len(clean(full, 10**7).split())
        cats = [c.text or c.get("term") or "" for c in e.findall("category") + e.findall("a:category", NS)]
        cats = [c.strip() for c in cats if c and c.strip() and len(c.strip()) <= 24][:4]
        out.append(item(title, link, d, name, summary, score=base, tab=tab or classify(title + " " + summary[:300]),
                        rt=round(words / 220) if words >= 330 else 0, tags=cats))
    return out


# ---------- Dịch tóm tắt sang tiếng Việt ----------
CACHE = os.path.join(os.path.dirname(__file__), "..", ".cache", "vi.json")
# Sửa vài cách dịch máy khó hiểu của thuật ngữ kỹ thuật (thứ tự quan trọng)
FIXES = [
    ("kỹ năng tác nhân", "agent skill"), ("tác nhân mã hóa AI", "AI coding agent"), ("tác nhân mã hóa", "coding agent"),
    ("tác nhân lập trình", "coding agent"), ("tác nhân AI", "AI agent"), ("các tác nhân", "các agent"), ("tác nhân", "agent"),
    ("mô hình ngôn ngữ lớn", "LLM"), ("yêu cầu kéo", "pull request"), ("kéo yêu cầu", "pull request"),
    ("kho lưu trữ", "repo"), ("mã hóa AI", "AI coding"), ("lời nhắc", "prompt"), ("điểm chuẩn", "benchmark"),
]


def _gtx(text):
    data = urllib.parse.urlencode({"q": text}).encode()
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=vi&dt=t"
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0",
                                                          "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.loads(r.read().decode("utf-8"))
    return "".join(seg[0] for seg in res[0] if seg and seg[0])


def fix_vi(t):
    for a, b in FIXES:
        t = t.replace(a, b).replace(a.capitalize(), b[0].upper() + b[1:])
    return t


def _google_batch(texts):
    out = _gtx("\n".join(t.replace("\n", " ") for t in texts)).split("\n")
    if len(out) != len(texts):
        out = [_gtx(t) for t in texts]
    return out


_llm = None
LLM_SYSTEM = ("Bạn là biên dịch viên cho một bản tin công nghệ. Dịch đoạn tiếng Anh người dùng gửi sang tiếng Việt "
              "tự nhiên, ngắn gọn, đúng nghĩa. Giữ nguyên tên sản phẩm, tên công ty, tên repo, số liệu và các thuật ngữ "
              "lập trình quen thuộc bằng tiếng Anh (agent, AI agent, coding agent, skill, plugin, repo, pull request, SDK, "
              "CLI, API, model, open-source, benchmark, prompt, token). Giữ đúng mọi con số. Viết tiếng Việt có dấu, "
              "không dùng chữ Trung Quốc. Không thêm giải thích. Chỉ trả về bản dịch.")
EX_EN = "Five GitHub employees share how they work, what they automate, and how you can build a skill of your own."
EX_VI = "Năm nhân viên GitHub chia sẻ cách họ làm việc, những gì họ tự động hóa và cách bạn tự xây dựng một skill cho riêng mình."


def get_llm():
    """Model AI mở (Qwen2.5 7B) chạy ngay trên máy GitHub Actions bằng llama.cpp."""
    global _llm
    if _llm is None:
        from llama_cpp import Llama  # cài trong workflow
        _llm = Llama.from_pretrained(repo_id="bartowski/Qwen2.5-7B-Instruct-GGUF", filename="Qwen2.5-7B-Instruct-Q4_K_M.gguf",
                                     n_ctx=3072, n_threads=os.cpu_count() or 4, verbose=False)
    return _llm


def _llm_translate(texts):
    """Dịch bằng model AI mở chạy trên máy GitHub Actions."""
    get_llm()
    out = []
    for t in texts:
        vi = ""
        for temp in (0.1, 0.5):  # thử lại một lần nếu bản dịch không đạt
            r = _llm.create_chat_completion(messages=[{"role": "system", "content": LLM_SYSTEM},
                                                      {"role": "user", "content": EX_EN},
                                                      {"role": "assistant", "content": EX_VI},
                                                      {"role": "user", "content": t}],
                                            temperature=temp, max_tokens=240)
            vi = r["choices"][0]["message"]["content"].strip().strip('"').strip()
            if good_vi(vi, t):
                break
            vi = ""
        out.append(vi or None)  # None: giữ tiếng Anh
    return out


VI_CHARS = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.I)
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def good_vi(vi, src):
    """Loại bản dịch hỏng: lẫn chữ Trung/Nhật/Hàn, thiếu dấu tiếng Việt, hoặc sai số liệu."""
    if not vi or CJK.search(vi) or len(VI_CHARS.findall(vi)) < max(2, len(vi) // 40):
        return False
    nums = set(re.findall(r"\d+(?:[.,]\d+)?", src))
    return all(n in vi for n in nums)


# ---------- Lấy tóm tắt từ chính bài báo (cho tin HN/Lobsters không có mô tả) ----------

DESC_CACHE = os.path.join(os.path.dirname(__file__), "..", ".cache", "desc4.json")
_META = re.compile(r"<meta\s[^>]*>", re.I | re.S)
_ATTR = re.compile(r'([\w:-]+)\s*=\s*("([^"]*)"|\'([^\']*)\')', re.S)
_JUNK = re.compile(r"cookie|subscribe|sign up|sign in|log in|javascript|newsletter|all rights reserved|©|advertis|"
                   r"creative commons|licensed under|shared via|permalink|enable js|your browser|free to copy|copy and share|"
                   r"more details\.?$|terms of (use|service)|privacy policy", re.I)


def _meta_desc(page):
    found = {}
    for tag in _META.findall(page):
        a = {m.group(1).lower(): (m.group(3) if m.group(3) is not None else m.group(4)) for m in _ATTR.finditer(tag)}
        key = (a.get("property") or a.get("name") or "").lower()
        if key in ("og:description", "twitter:description", "description") and a.get("content"):
            found.setdefault(key, clean(a["content"]))
    for k in ("og:description", "description", "twitter:description"):
        if found.get(k):
            return found[k]
    return ""


def _paragraphs(page, n=600):
    body = re.sub(r"(?is)<(script|style|noscript|nav|header|footer|aside|form|figure|svg)\b.*?</\1>", " ", page)
    m = re.search(r"(?is)<(article|main)\b.*?</\1>", body)
    body = m.group(0) if m else body
    out = ""
    for p in re.findall(r"(?is)<p\b[^>]*>(.*?)</p>", body):
        t = clean(p, 2000)
        if len(t) < 80 or _JUNK.search(t):
            continue
        out = (out + " " + t).strip()
        if len(out) >= max(350, n - 200):
            break
    return clean(out, n)


def article_desc(url, title=""):
    """Mô tả của bài (thẻ og:description/description, không có thì vài đoạn văn đầu) và một đoạn dài hơn để tóm tắt."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,*/*;q=0.5",
                                                   "Accept-Language": "en"})
        with urllib.request.urlopen(req, timeout=12) as r:
            if "html" not in (r.headers.get("Content-Type") or "html"):
                return None
            raw = r.read(1_500_000)
            cs = r.headers.get_content_charset()
    except Exception:
        return None
    if not cs:
        m = re.search(rb'charset=["\']?([\w-]+)', raw[:4000])
        cs = m.group(1).decode() if m else "utf-8"
    try:
        page = raw.decode(cs, "replace")
    except LookupError:
        page = raw.decode("utf-8", "replace")
    if "xkcd.com" in url:  # truyện tranh xkcd: dùng dòng chú thích ẩn của tranh
        m = re.search(r'(?is)<div id="comic">.*?<img[^>]*title="([^"]+)"', page)
        if m:
            t = clean(m.group(1))
            return {"s": t, "long": t, "rt": 0} if len(t) >= 40 else None
    meta, para = _meta_desc(page), _paragraphs(page, 1500)
    nwords = len(_paragraphs(page, 10**7).split())
    # Mô tả không chung chữ nào với tiêu đề thường là mô tả chung của cả trang web
    words = lambda x: set(re.findall(r"[a-z0-9]{4,}", x.lower()))
    generic = title and not (words(title) & words(meta))
    if generic or _JUNK.search(meta):  # mô tả chung của trang web / chú thích bản quyền: bỏ, thà không có còn hơn sai
        meta = ""
    short = meta if len(meta) >= 80 else (clean(para) if len(para) >= len(meta) else meta)
    long = clean((meta + " " + para) if meta and meta[:60] not in para else (para or meta), 1500)
    return {"s": short, "long": long, "rt": round(nwords / 220) if 330 <= nwords <= 220 * 60 else 0} if len(short) >= 40 else None


def fill_missing_summaries(items):
    try:
        cache = json.load(open(DESC_CACHE, encoding="utf-8"))
    except Exception:
        cache = {}
    for it in items:  # bài tự đăng trên HN/Lobsters: tóm tắt từ chính nội dung người đăng
        raw = it.pop("_raw", "")
        if raw and it.get("s"):
            it["_sum"] = raw
    need = [it for it in items if not it.get("s") and it["kind"] == "news" and it["u"].startswith("http")]
    todo = list({it["u"]: it["t"] for it in need if it["u"] not in cache}.items())
    with ThreadPoolExecutor(12) as ex:
        for (u, _), d in zip(todo, ex.map(lambda x: article_desc(*x), todo)):
            if d:
                cache[u] = d
    # Câu giống hệt nhau ở nhiều bài thường là mô tả chung của cả trang web, không phải của bài
    for u, d in list(cache.items()):  # bản cache cũ chỉ lưu một chuỗi
        if isinstance(d, str):
            cache[u] = {"s": d, "long": d}
    seen = {}
    for it in need:
        if cache.get(it["u"]):
            seen.setdefault(cache[it["u"]]["s"], set()).add(it["u"])
    got = 0
    for it in need:
        d = cache.get(it["u"])
        if d and len(seen[d["s"]]) == 1 and d["s"].lower() != it["t"].lower():
            it["s"], it["_sum"] = d["s"], d["long"]
            if d.get("rt"):
                it["rt"] = d["rt"]
            got += 1
    log(f"tóm tắt từ bài gốc: {got}/{len(need)} ({len(todo)} tải mới)")
    keep = {it["u"]: cache[it["u"]] for it in need if it["u"] in cache}
    os.makedirs(os.path.dirname(DESC_CACHE), exist_ok=True)
    json.dump(keep, open(DESC_CACHE, "w", encoding="utf-8"), ensure_ascii=False)


# ---------- Viết tóm tắt tiếng Việt (giọng người đưa tin) cho bài lấy từ trang gốc ----------

SUM_CACHE = os.path.join(os.path.dirname(__file__), "..", ".cache", "sum.json")
SUM_SYSTEM = ("Bạn là biên tập viên của một bản tin công nghệ tiếng Việt. Người dùng gửi tiêu đề, trang nguồn và đoạn trích "
              "đầu của một bài viết (có thể là bài blog, thông báo của một nhóm hoặc câu hỏi trên diễn đàn). Viết 1 đến 3 câu "
              "tiếng Việt cho biết bài nói về điều gì, theo giọng người đưa tin, ngôi thứ ba: ví dụ \"Tác giả...\", "
              "\"Nhóm X thông báo...\", \"Một lập trình viên hỏi...\". Không dùng các từ tôi, chúng tôi, chúng ta, bạn. "
              "Nếu bài nói về model AI mới, nêu năng lực hoặc số liệu benchmark nổi bật có trong đoạn trích. "
              "Chỉ dựa vào đoạn trích, không bịa thêm. Giữ nguyên tên riêng, tên sản phẩm, thuật ngữ lập trình tiếng Anh "
              "và số liệu. Viết tiếng Việt có dấu, không dùng chữ Trung Quốc. Tối đa 70 từ. Chỉ trả về đoạn tóm tắt.")
SUM_EX_IN = ("Tiêu đề: We moved our CI from Jenkins to GitHub Actions\nNguồn: example.dev\nĐoạn trích: Last year our team "
             "spent more time fixing Jenkins than shipping. In this post I'll walk through how we migrated 40 pipelines to "
             "GitHub Actions in six weeks, what broke along the way, and what we'd do differently next time.")
SUM_EX_OUT = ("Tác giả kể lại việc nhóm chuyển 40 pipeline CI từ Jenkins sang GitHub Actions trong sáu tuần, "
              "những chỗ bị hỏng trong quá trình chuyển và các bài học rút ra.")
FIRST_PERSON = re.compile(r"(?i)(^|[^\wÀ-ỹ])(tôi|chúng tôi|chúng ta)([^\wÀ-ỹ]|$)")


def good_sum(vi):
    if not vi or len(vi) < 40 or len(vi) > 700 or CJK.search(vi) or FIRST_PERSON.search(vi):
        return False
    return len(VI_CHARS.findall(vi)) >= max(3, len(vi) // 40)


def summarize_all(items, limit_s=25 * 60):
    """Tóm tắt bằng model AI mở. Không đạt thì để bước dịch bình thường lo."""
    try:
        cache = json.load(open(SUM_CACHE, encoding="utf-8"))
    except Exception:
        cache = {}
    key = lambda it: it["t"] + "\n" + it["_sum"]
    todo = [it for it in items if key(it) not in cache]
    started, done = time.time(), 0
    for it in todo:
        if time.time() - started > limit_s:
            log("tóm tắt: hết giờ, làm tiếp lần sau"); break
        try:
            llm = get_llm()
        except Exception as e:
            log("tóm tắt: không tải được model", type(e).__name__, str(e)[:200]); break
        prompt = f"Tiêu đề: {it['t']}\nNguồn: {urllib.parse.urlparse(it['u']).netloc}\nĐoạn trích: {it['_sum']}"
        for temp in (0.2, 0.6):
            r = llm.create_chat_completion(messages=[{"role": "system", "content": SUM_SYSTEM},
                                                     {"role": "user", "content": SUM_EX_IN},
                                                     {"role": "assistant", "content": SUM_EX_OUT},
                                                     {"role": "user", "content": prompt}],
                                           temperature=temp, max_tokens=260)
            vi = fix_vi(r["choices"][0]["message"]["content"].strip().strip('"').strip())
            if good_sum(vi):
                cache[key(it)] = vi
                done += 1
                break
    ok = 0
    for it in items:
        vi = cache.get(key(it))
        if vi:
            it["se"], it["s"] = it["s"], vi
            ok += 1
    log(f"tóm tắt tiếng Việt: {ok}/{len(items)} ({done} mới)")
    keep = {key(it): cache[key(it)] for it in items if key(it) in cache}
    os.makedirs(os.path.dirname(SUM_CACHE), exist_ok=True)
    json.dump(keep, open(SUM_CACHE, "w", encoding="utf-8"), ensure_ascii=False)


# ---------- Lọc tin theo mức liên quan tới công việc (model AI mở chấm từng tin) ----------

REL_CACHE = os.path.join(os.path.dirname(__file__), "..", ".cache", "rel2.json")
REL_SYSTEM = (
    "Bạn lọc tin cho một lập trình viên. Họ chỉ muốn tin ảnh hưởng tới ngành phần mềm/AI hoặc công việc của họ. "
    "Đọc tiêu đề (và mô tả nếu có) rồi trả lời đúng MỘT từ:\n"
    "MODEL: model AI mới hoặc bản cập nhật model (kể cả khi model đó dùng để code), năng lực, benchmark, giá, giới hạn, "
    "cách model hành xử hoặc từ chối, chính sách và an toàn của các hãng AI.\n"
    "TOOL: công cụ AI cho lập trình viên: coding agent, IDE, CLI, SDK, tính năng AI mới trong công cụ dev.\n"
    "ECO: chỉ dành cho plugin, extension, MCP server, agent skills, adapter (LoRA), prompt hoặc bộ prompt nổi bật, "
    "và bảo mật của chính những thứ đó.\n"
    "TECH: công nghệ phần mềm hoặc phần cứng mới cho kỹ sư: ngôn ngữ, framework, thư viện, database, hệ điều hành, "
    "cloud, chip, GPU, hiệu năng, kiến trúc hệ thống, lỗ hổng hay sự cố lớn ảnh hưởng tới dev, bài kỹ thuật chuyên sâu.\n"
    "SKIP: mọi thứ khác: chính trị, luật, quyền riêng tư nói chung, kinh doanh, gọi vốn, drama công ty, chia tay một dịch vụ, "
    "câu chuyện cá nhân, ý kiến chung chung về AI, khoa học hoặc vũ trụ không liên quan phần mềm, truyện tranh, game, "
    "máy tính cổ, văn hoá, lịch sử, tuyển dụng, sự kiện, khuyến mãi.\n"
    "Ví dụ: 'Mistral 5 Nano and Flash' -> MODEL. 'Claude Code now supports voice conversations' -> TOOL. "
    "'4k malicious agent skills on skills.sh deliver a Windows infostealer' -> ECO. 'Postgres 19 Beta 1 released' -> TECH. "
    "'Nvidia unveils Rubin GPU architecture' -> TECH. 'The end of Anna's Archive' -> SKIP. "
    "'Canada just passed privacy-destroying Bill C-22' -> SKIP. 'Starship Caught' -> SKIP. 'Internet Friends' (xkcd) -> SKIP. "
    "'Goodbye, Anthropic' -> SKIP. 'Opus 5.6 and Sonnet 5.6' -> MODEL. "
    "'Claude Opus 5.6 and Claude Sonnet 5.6 in GitHub Copilot' -> TOOL. 'Claude won't finish an XSS audit' -> MODEL. "
    "'The A1200 from a power user's perspective' -> SKIP. 'Introducing Autonomous WAF' -> TECH.")
REL_TAB = {"MODEL": "models", "TOOL": "tools", "ECO": "eco", "TECH": "tech", "SKIP": None}


def relevance_filter(items, limit_s=30 * 60):
    """Tin dạng bài viết: model AI chấm MODEL/TOOL/ECO/TECH/SKIP. Repo và model trên Hugging Face giữ nguyên.
    Không chạy được model thì giữ cách phân loại bằng từ khoá như cũ."""
    try:
        cache = json.load(open(REL_CACHE, encoding="utf-8"))
    except Exception:
        cache = {}
    news = [it for it in items if it["kind"] == "news"]
    # Hacker News có rất nhiều tin: chỉ xét 150 tin điểm cao nhất
    hn = sorted([it for it in news if it["src"] == "Hacker News"], key=lambda x: -x["score"])
    drop = {id(it) for it in hn[150:]}
    news = [it for it in news if id(it) not in drop]
    todo = [it for it in news if it["u"] not in cache]
    started, done, llm = time.time(), 0, None
    for it in todo:
        if time.time() - started > limit_s:
            log("lọc tin: hết giờ, phần còn lại dùng từ khoá"); break
        try:
            llm = llm or get_llm()
        except Exception as e:
            log("lọc tin: không tải được model", type(e).__name__, str(e)[:200]); break
        desc = it.get("s", "")[:240]
        q = f"Tiêu đề: {it['t']}\nNguồn: {it['src']} ({urllib.parse.urlparse(it['u']).netloc})" + (f"\nMô tả: {desc}" if desc else "")
        r = llm.create_chat_completion(messages=[{"role": "system", "content": REL_SYSTEM}, {"role": "user", "content": q}],
                                       temperature=0, max_tokens=4)
        word = re.sub(r"[^A-Z]", "", r["choices"][0]["message"]["content"].upper())[:5]
        if word in REL_TAB:
            cache[it["u"]] = word
            done += 1
    kept, skipped = [], 0
    for it in items:
        if id(it) in drop:
            continue
        v = cache.get(it["u"]) if it["kind"] == "news" else None
        if v == "SKIP":
            skipped += 1
            continue
        if v:
            it["tab"] = REL_TAB[v]
        kept.append(it)
    log(f"lọc tin: bỏ {skipped}, giữ {len(kept)} ({done} chấm mới, {len(news) - len(todo)} từ cache)")
    keep = {it["u"]: cache[it["u"]] for it in news if it["u"] in cache}
    os.makedirs(os.path.dirname(REL_CACHE), exist_ok=True)
    json.dump(keep, open(REL_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    return kept


def translate_all(texts):
    """Dịch danh sách câu sang tiếng Việt, có cache giữa các lần chạy. Lỗi thì giữ nguyên tiếng Anh."""
    try:
        cache = json.load(open(CACHE, encoding="utf-8"))
    except Exception:
        cache = {}
    todo = [t for t in dict.fromkeys(texts) if t and t not in cache]
    providers = [("google", _google_batch), ("llm", _llm_translate)]
    done, used = 0, {}
    started = time.time()
    for k in range(0, len(todo), 20):
        if time.time() - started > 50 * 60:  # giới hạn thời gian, phần còn lại để lần sau
            log("translate: hết giờ, dịch tiếp lần sau"); break
        b = todo[k:k + 20]
        for name, fn in list(providers):
            try:
                out = fn(b)
                for src, vi in zip(b, out):
                    if vi:
                        cache[src] = fix_vi(vi.strip())
                done += sum(1 for v in out if v)
                used[name] = used.get(name, 0) + len(b)
                break
            except Exception as e:
                log("translate", name, type(e).__name__, str(e)[:200])
                providers.remove((name, fn))  # lỗi thì bỏ cách này cho các lô sau
        time.sleep(1)
    log(f"dịch: {done} mới {used}, {len(texts) - len(todo)} từ cache")
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    keep = {t: cache[t] for t in texts if t in cache}  # chỉ giữ những câu còn dùng
    json.dump(keep, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    return cache


def main():
    jobs = [("Hacker News", hacker_news), ("Lobsters", lobsters), ("Hugging Face", huggingface_models),
            ("GitHub", github_repos), ("DEV", devto)]
    jobs += [(n, (lambda n=n, u=u, t=t, b=b: rss(n, u, t, b))) for n, u, t, b in FEEDS]
    items, status = [], {}
    for name, fn in jobs:
        try:
            got = fn()
            items += got
            status[name] = len(got)
            log(f"ok   {name}: {len(got)}")
        except Exception as e:
            status[name] = f"lỗi: {type(e).__name__}"
            log(f"fail {name}: {e}")

    # Bỏ trùng theo URL (giữ bản điểm cao hơn)
    by_url = {}
    for it in items:
        key = re.sub(r"[?#].*$", "", it["u"]).rstrip("/").lower()
        if key not in by_url or it["score"] > by_url[key]["score"]:
            by_url[key] = it
    tabs = {"tech": [], "models": [], "tools": [], "eco": []}
    for it in relevance_filter(list(by_url.values())):
        tabs.setdefault(it.pop("tab") or "tech", []).append(it)
    for k in tabs:
        # Xen kẽ các nguồn để một nguồn (vd. GitHub stars) không lấn át cả tab
        groups = {}
        for it in sorted(tabs[k], key=lambda x: x["score"], reverse=True):
            groups.setdefault(it["src"], []).append(it)
        order = sorted(groups.values(), key=lambda g: -g[0]["score"])
        mixed = []
        while len(mixed) < PER_TAB and any(order):
            for g in order:
                if g and len(mixed) < PER_TAB:
                    mixed.append(g.pop(0))
        tabs[k] = mixed

    all_items = [it for v in tabs.values() for it in v]
    fill_missing_summaries(all_items)
    summarize_all([it for it in all_items if it.get("_sum")])
    for it in all_items:
        it.pop("_sum", None)
        it.pop("_raw", None)
    texts = [it["s"] for it in all_items if it.get("s") and not it.get("se")]
    vi = translate_all(texts)
    for v in tabs.values():
        for it in v:
            if it.get("s") and not it.get("se") and vi.get(it["s"]) and vi[it["s"]] != it["s"]:
                it["se"], it["s"] = it["s"], vi[it["s"]]

    if sum(len(v) for v in tabs.values()) < 10:
        log("Quá ít tin, giữ nguyên feed.json cũ")
        sys.exit(1)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"generatedAt": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "from": SINCE.strftime("%Y-%m-%d"),
                   "to": NOW.strftime("%Y-%m-%d"), "sources": status, "tabs": tabs}, f, ensure_ascii=False)
    log("tổng:", {k: len(v) for k, v in tabs.items()})


if __name__ == "__main__":
    main()
