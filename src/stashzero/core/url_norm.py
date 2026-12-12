"""Cross-platform URL normalization and entity extraction utilities."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAM_PREFIXES = ("utm_", "spm", "h5_", "share_")
TRACKING_PARAMS = {
    "vd_source",
    "fbclid",
    "gclid",
    "dclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "ref_url",
    "s",
    "t",
    "si",
    "feature",
    "from",
    "isappinstalled",
    "source",
    "xsec_token",
    "xsec_source",
    "apptime",
    "share_id",
    "share_from",
    "share_medium",
    "share_plat",
    "share_session_id",
    "share_tag",
    "bbid",
    "ts",
    "buvid",
    "from_spmid",
    "mid",
    "p",
}

BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
AVID_RE = re.compile(r"/video/av(\d+)", re.IGNORECASE)
X_STATUS_RE = re.compile(r"^/([^/]+)/status(?:es)?/(\d+)", re.IGNORECASE)
GITHUB_REPO_RE = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/.*)?$")
XHS_NOTE_RE = re.compile(r"/(?:explore|discovery/item|user/profile/[^/]+)/([0-9a-fA-F]{16,32})")
DOUYIN_VIDEO_RE = re.compile(r"/(?:video|note)/(\d+)")
ZHIHU_ANSWER_RE = re.compile(r"^/question/(\d+)/answer/(\d+)")
ZHIHU_ARTICLE_RE = re.compile(r"^/p/(\d+)")
YT_SHORTS_RE = re.compile(r"^/(?:shorts|embed|live)/([A-Za-z0-9_-]{6,})")


def extract_github_repo(url: str) -> tuple[str, str] | None:
    """Return (owner, repo) if URL points to a GitHub repository, else None."""
    if not url:
        return None
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host != "github.com":
        return None
    m = GITHUB_REPO_RE.match(parts.path)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    reserved = {
        "features",
        "topics",
        "trending",
        "explore",
        "settings",
        "notifications",
        "marketplace",
        "sponsors",
        "orgs",
        "stars",
        "search",
        "issues",
        "pulls",
        "login",
        "join",
    }
    if owner.lower() in reserved:
        return None
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not repo:
        return None
    return owner, repo


def normalize_url(url: str) -> str:
    """Normalize a URL across platforms and strip tracking query parameters."""
    raw = (url or "").strip()
    if not raw:
        return ""
    if raw.startswith(("local://", "file://", "screenshot://")):
        return raw

    parts = urlsplit(raw)
    if not parts.scheme and parts.path:
        parts = urlsplit("https://" + raw)

    scheme = (parts.scheme or "https").lower()
    host = parts.netloc.lower()
    if host.endswith(":80") and scheme == "http":
        host = host[:-3]
    elif host.endswith(":443") and scheme == "https":
        host = host[:-4]

    path = parts.path or "/"
    query_pairs = parse_qsl(parts.query, keep_blank_values=False)

    # Platform-specific canonicalization
    bare_host = host[4:] if host.startswith("www.") else host

    # Bilibili
    if bare_host in {"bilibili.com", "m.bilibili.com"}:
        bvid = BVID_RE.search(path)
        if bvid:
            return f"https://www.bilibili.com/video/{bvid.group(1)}"
        avid = AVID_RE.search(path)
        if avid:
            return f"https://www.bilibili.com/video/av{avid.group(1)}"

    # YouTube
    if bare_host in {"youtube.com", "m.youtube.com", "music.youtube.com"}:
        qdict = dict(query_pairs)
        if path.rstrip("/") == "/watch" and "v" in qdict:
            return f"https://www.youtube.com/watch?v={qdict['v']}"
        m = YT_SHORTS_RE.match(path)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
    elif bare_host == "youtu.be":
        vid = path.strip("/").split("/")[0]
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"

    # X / Twitter
    if bare_host in {
        "x.com",
        "twitter.com",
        "mobile.twitter.com",
        "mobile.x.com",
        "fxtwitter.com",
        "vxtwitter.com",
    }:
        m = X_STATUS_RE.match(path)
        if m:
            return f"https://x.com/{m.group(1)}/status/{m.group(2)}"

    # GitHub
    if bare_host == "github.com":
        repo_info = extract_github_repo(raw)
        if repo_info:
            owner, repo = repo_info
            # Preserve subpaths like /issues/123 or /blob/main/README.md only if present
            segments = [s for s in path.strip("/").split("/") if s]
            if len(segments) <= 2:
                return f"https://github.com/{owner.lower()}/{repo.lower()}"
            rest = "/".join(segments[2:])
            return f"https://github.com/{owner.lower()}/{repo.lower()}/{rest}"

    # Xiaohongshu
    if bare_host in {"xiaohongshu.com", "xhslink.com"}:
        m = XHS_NOTE_RE.search(path)
        if m:
            return f"https://www.xiaohongshu.com/explore/{m.group(1)}"

    # Douyin
    if bare_host in {"douyin.com", "iesdouyin.com"}:
        m = DOUYIN_VIDEO_RE.search(path)
        if m:
            return f"https://www.douyin.com/video/{m.group(1)}"

    # Zhihu
    if bare_host == "zhihu.com":
        m = ZHIHU_ANSWER_RE.match(path)
        if m:
            return f"https://www.zhihu.com/question/{m.group(1)}/answer/{m.group(2)}"
    elif bare_host == "zhuanlan.zhihu.com":
        m = ZHIHU_ARTICLE_RE.match(path)
        if m:
            return f"https://zhuanlan.zhihu.com/p/{m.group(1)}"

    # Generic cleanup: strip tracking parameters and trailing slashes
    cleaned_params: list[tuple[str, str]] = []
    for k, v in query_pairs:
        kl = k.lower()
        if kl in TRACKING_PARAMS or any(kl.startswith(pref) for pref in TRACKING_PARAM_PREFIXES):
            continue
        cleaned_params.append((k, v))
    cleaned_params.sort(key=lambda kv: kv[0])

    norm_path = re.sub(r"/{2,}", "/", path)
    if norm_path != "/" and norm_path.endswith("/"):
        norm_path = norm_path[:-1]

    query_str = urlencode(cleaned_params, doseq=True)
    return urlunsplit((scheme, host, norm_path, query_str, ""))


def extract_urls_from_text(text: str) -> list[str]:
    """Find http/https URLs in free text, preserving order and removing duplicates."""
    if not text:
        return []
    found = re.findall(r"https?://[^\s<>()\[\]\"'`,;]+", text)
    seen: set[str] = set()
    result: list[str] = []
    for u in found:
        cleaned = u.rstrip(".)]}>,;:!?\"'")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result
