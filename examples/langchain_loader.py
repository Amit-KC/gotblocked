"""A LangChain document loader that never loads a block page.

    uv run --with langchain-core python examples/langchain_loader.py https://example.com/a

Pages that weren't the real page are left out and listed in `loader.dropped` with
their verdict, so you can fetch them again later. `load()` works anywhere;
`aload()` fetches concurrently.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Iterator

import httpx
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document

from gotblocked import inspect_response
from rag_filter import Dropped, fetch_pages


class GotBlockedWebLoader(BaseLoader):
    def __init__(self, urls: list[str], *, concurrency: int = 4) -> None:
        self.urls = urls
        self.concurrency = concurrency
        self.dropped: list[Dropped] = []

    def lazy_load(self) -> Iterator[Document]:
        self.dropped = []
        with httpx.Client(follow_redirects=True, timeout=30) as client:
            for url in self.urls:
                resp = client.get(url)
                verdict = inspect_response(resp)
                if verdict.ok:
                    yield Document(page_content=resp.text, metadata={"source": str(resp.url)})
                else:
                    self.dropped.append(Dropped(url, verdict))

    async def alazy_load(self) -> AsyncIterator[Document]:
        async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
            pages, self.dropped = await fetch_pages(self.urls, client, concurrency=self.concurrency)
        for page in pages:
            yield Document(page_content=page.html, metadata={"source": page.url})


def main(urls: list[str]) -> int:
    if not urls:
        print(__doc__)
        return 2
    loader = GotBlockedWebLoader(urls)
    docs = loader.load()
    print(f"{len(docs)} documents loaded")
    for item in loader.dropped:
        print(f"dropped {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
