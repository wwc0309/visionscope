"""获取并整理可引用的公开网页证据。

接收获准的查询词、来源条件和预算，返回网页片段及获取状态。
保留URL、时间和摘要或正文标识，不自行扩大搜索轮次或写入文档索引。"""

from datetime import datetime, timezone
import hashlib
from urllib.parse import urlsplit

from visionscope.domain.evidence import WebSourceRef
from visionscope.domain.web import WebEvidence, WebResult
from visionscope.domain.querying import QueryFault
from visionscope.infrastructure.http import public_url


class WebSearchTool:
    """有限搜索及正文提取；网络故障保留来源和可用摘要，不生成答案。"""

    def __init__(self, provider, fetcher):
        """注入搜索供应商与具备地址约束的正文抓取器。"""
        self._provider, self._fetcher = provider, fetcher

    def search(self, queries: tuple[str, ...], *, source_mode: str, control) -> WebResult:
        """输入明确公开的查询词，输出去重网页证据、实际外发词和警告。

        local_only不允许调用。默认每次词最多200字符和Top3；整个请求
        继续受共享search/fetch额度限制，资料正文不会被用来生成外发词。
        """
        if source_mode != 'web_allowed':
            raise PermissionError('Network search is disabled')
        if (not isinstance(queries, tuple) or any(not isinstance(q, str) or not 1 <= len(q.strip()) <= 200 for q in queries)):
            raise ValueError('Invalid public search queries')
        evidence, used, warnings, seen = [], [], [], set()
        for query in dict.fromkeys(q.strip() for q in queries):
            if not control.can_call('search'):
                warnings.append('WEB_SEARCH_BUDGET')
                break
            used.append(query)
            try:
                hits = control.call('search', 'web.search', lambda: self._provider.search(
                    query, limit=3, timeout=min(15., control.remaining())))
            except QueryFault as error:
                if error.code in {'QUERY_CANCELLED', 'QUERY_TIMEOUT'}:
                    raise
                warnings.append(error.code)
                continue
            for hit in hits[:3]:
                try:
                    url = public_url(hit.url)
                except QueryFault:
                    warnings.append('WEB_URL_BLOCKED')
                    continue
                if url in seen:
                    continue
                seen.add(url)
                text, title, kind, status = hit.snippet[:6000], hit.title, 'snippet', 'search_snippet'
                if control.can_call('fetch'):
                    try:
                        url, title_override, text = self._fetcher.fetch(url, control=control)
                        title, kind, status = title_override or title, 'fulltext', 'extracted'
                    except QueryFault as error:
                        if error.code in {'QUERY_CANCELLED', 'QUERY_TIMEOUT'}:
                            raise
                        warnings.append(error.code)
                        status = 'snippet_after_fetch_failure'
                else:
                    status = 'snippet_fetch_budget'
                if not text.strip():
                    continue
                digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
                web_id = 'web_' + hashlib.sha256((url + '\n' + digest).encode()).hexdigest()[:24]
                source = WebSourceRef(web_id, url, title or urlsplit(url).hostname or '',
                    datetime.now(timezone.utc).isoformat(), kind, digest, hit.published_at)
                evidence.append(WebEvidence(source, text, status))
        # 重定向到相同页面的结果仍按最终URL去重，保留第一次实际取得的材料。
        unique = {}
        for item in evidence:
            unique.setdefault(item.source.url, item)
        return WebResult(tuple(unique.values()), tuple(used), tuple(dict.fromkeys(warnings)))
