from .base import CollectionBatch, RawFetch, SourceAdapter, SourceCollector, SourceResult
from .github_search import GitHubSearchAdapter
from .hn import HackerNewsCommentsAdapter
from .rss import RssAtomAdapter


def default_adapters() -> dict[str, SourceAdapter]:
    rss = RssAtomAdapter()
    github = GitHubSearchAdapter()
    hn = HackerNewsCommentsAdapter()
    return {
        "rss": rss,
        "atom": rss,
        "github": github,
        "hackernews": hn,
        "hn": hn,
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
    "default_adapters",
]
