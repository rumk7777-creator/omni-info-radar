from .base import CollectionBatch, RawFetch, SourceAdapter, SourceCollector, SourceResult
from .github_search import GitHubSearchAdapter
from .hn import HackerNewsCommentsAdapter
from .rss import RssAtomAdapter
from .v2ex import V2exPublicAdapter


def default_adapters() -> dict[str, SourceAdapter]:
    rss = RssAtomAdapter()
    github = GitHubSearchAdapter()
    hn = HackerNewsCommentsAdapter()
    v2ex = V2exPublicAdapter()
    return {
        "rss": rss,
        "atom": rss,
        "github": github,
        "hackernews": hn,
        "hn": hn,
        "v2ex": v2ex,
    }


__all__ = [
    "CollectionBatch",
    "GitHubSearchAdapter",
    "HackerNewsCommentsAdapter",
    "RawFetch",
    "RssAtomAdapter",
    "SourceAdapter",
    "SourceCollector",
    "SourceResult",
    "V2exPublicAdapter",
    "default_adapters",
]
