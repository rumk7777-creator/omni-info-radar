from .base import CollectionBatch, RawFetch, SourceAdapter, SourceCollector, SourceResult
from .github_search import GitHubSearchAdapter
from .hn import HackerNewsCommentsAdapter
from .linuxdo import LinuxDoAdapter
from .rss import RssAtomAdapter
from .v2ex import V2exPublicAdapter
from .x_verify import XVerifyResult, extract_x_status_urls, parse_x_status_url, verify_x_post


def default_adapters() -> dict[str, SourceAdapter]:
    rss = RssAtomAdapter()
    github = GitHubSearchAdapter()
    hn = HackerNewsCommentsAdapter()
    v2ex = V2exPublicAdapter()
    linuxdo = LinuxDoAdapter()
    return {
        "rss": rss,
        "atom": rss,
        "github": github,
        "hackernews": hn,
        "hn": hn,
        "v2ex": v2ex,
        "linuxdo": linuxdo,
    }


__all__ = [
    "CollectionBatch",
    "GitHubSearchAdapter",
    "HackerNewsCommentsAdapter",
    "LinuxDoAdapter",
    "RawFetch",
    "RssAtomAdapter",
    "SourceAdapter",
    "SourceCollector",
    "SourceResult",
    "V2exPublicAdapter",
    "XVerifyResult",
    "default_adapters",
    "extract_x_status_urls",
    "parse_x_status_url",
    "verify_x_post",
]
