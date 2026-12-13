# Examples

Each script runs on its own. Pass the URLs to fetch on the command line.

| Script | Shows |
|---|---|
| [polite_crawler.py](polite_crawler.py) | An httpx crawler that slows down on challenges, honours `Retry-After`, and skips pages it was refused |
| [scrapy_spider.py](scrapy_spider.py) | The Scrapy middleware: verdicts in `response.meta`, retries with Scrapy's budget, dropped refusals |
| [rag_filter.py](rag_filter.py) | Keeping block pages out of a RAG pipeline, with no framework |
| [langchain_loader.py](langchain_loader.py) | A LangChain document loader that skips block pages and reports them |

```
uv run python examples/polite_crawler.py https://example.com/a https://example.com/b
uv run scrapy runspider examples/scrapy_spider.py -a urls=https://example.com/a,https://example.com/b
uv run python examples/rag_filter.py https://example.com/a https://example.com/b
uv run --with langchain-core python examples/langchain_loader.py https://example.com/a
```

`gotblocked` only reports what a response is. The policy (how long to wait, what to
retry, what to drop) belongs to your crawler, and these scripts show one reasonable
choice for each.
